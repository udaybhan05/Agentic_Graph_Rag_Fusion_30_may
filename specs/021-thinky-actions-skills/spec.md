# Feature Specification: Thinky Actions Skills Integration

**Feature Branch**: `021-thinky-actions-skills`
**Created**: 2026-04-22
**Status**: Draft
**Input**: User description: "LRA integration with Thinky Actions skills service — bind remote skills (HTML presentations, landing pages, PowerPoint decks) as tools, support both free-text invocation via the agent LLM and direct slash-command dispatch inside a conversation."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Free-text skill invocation inside a conversation (Priority: P1)

A user is chatting with the retrieval agent and asks in natural language for something a remote skill can produce — for example, "build me a short deck that explains what we found about Q4 attrition." The agent recognises that a deck-building skill is available, picks it on its own, calls it with the right context (what the user wants, what the agent has retrieved, the conversation so far), and returns a downloadable artifact in the conversation.

**Why this priority**: This is the broader, more valuable case. It does not require users to know any special commands, and it lets the retrieval agent's reasoning and retrieval results flow into skill output automatically. It is also the case that proves the core integration works end-to-end (catalog discovery, tool binding, authenticated call, artifact handoff). Shipping this first delivers the headline capability.

**Independent Test**: With the integration enabled, ask the agent in plain language for an artifact that one of the published skills produces. Verify the agent selects the correct skill, that the skills service is called with the expected context, and that the user sees a working download link for the produced artifact inside the chat.

**Acceptance Scenarios**:

1. **Given** the skills service is reachable and has published at least one artifact-producing skill, **When** a user asks in natural language for that type of artifact, **Then** the agent invokes the matching skill, the user receives a message with a working download link to the resulting artifact, and the agent's response references what was produced.
2. **Given** a user follow-up clarifies or amends an earlier request ("make it shorter", "in euros"), **When** the agent decides to re-run the skill, **Then** a second artifact is produced and linked, and the conversation retains references to both outputs.
3. **Given** the skills service is unreachable at the moment of invocation, **When** the agent attempts the skill, **Then** the user receives a clear in-chat message that the skill is currently unavailable and the conversation continues normally without the agent crashing or looping.

---

### User Story 2 - Direct slash-command invocation inside a conversation (Priority: P1)

Inside an active retrieval-agent conversation, a power user types `/create-deck ...` (or another published slash command) with a short brief on the same line. The agent treats this as an explicit instruction to run that skill directly — no reasoning or tool-picking — and returns the artifact immediately.

**Why this priority**: Co-P1 with Story 1 because it is the fastest path for users who already know what they want and avoids the cost and unpredictability of an extra LLM reasoning step. It is also the path that the frontend's slash-command menu will plug into, and it is a simpler code path to validate (no agent loop, no judge, no grounding checks).

**Independent Test**: With the integration enabled and at least one skill published with a slash command, type that slash command in an active conversation with a short brief. Verify the artifact is produced and linked in chat, the agent LLM was not consulted for skill selection, and the turn completes within the skill's advertised latency budget.

**Acceptance Scenarios**:

1. **Given** a skill is published with a recognised slash command, **When** a user types `/<that-command> <brief>` inside an active conversation, **Then** the skill runs with the brief as its prompt, the artifact is returned to the user in the conversation, and the regular agent reasoning step is skipped.
2. **Given** a user types a slash command that is not in the current catalog, **When** the turn is processed, **Then** the system refreshes its catalog once, and if the command is still unknown, the remainder of the message is passed through regular free-text handling instead so the user still gets a useful response.
3. **Given** a user types a recognised slash command with no brief after it, **When** the turn is processed, **Then** the user receives a friendly prompt asking for the missing brief rather than a silent failure or a generic error.

---

### User Story 3 - Operator-controlled rollout and graceful degradation (Priority: P2)

The retrieval agent must start up and run normally regardless of whether the skills service is reachable, and operators must be able to turn the entire skills integration off without a code change.

**Why this priority**: Operational safety, not user-facing capability. Lower priority because it does not add features, but shipping the P1 stories without this would couple the agent's availability to the skills service and block a clean rollback.

**Independent Test**: (a) Start the agent with the skills integration disabled and verify zero behavioural change versus today. (b) Start it with the integration enabled but the skills service unreachable, and verify the agent boots, serves regular retrieval traffic, and retries catalog discovery in the background without user-visible errors. (c) Enable the integration, let the catalog load, then take the skills service down mid-conversation and verify invocations fail with a user-visible "unavailable" message while the rest of the agent keeps working.

**Acceptance Scenarios**:

1. **Given** the skills integration is disabled by configuration, **When** the agent starts and accepts traffic, **Then** no skills are listed, no slash commands are recognised, and every existing conversational and retrieval behaviour is unchanged.
2. **Given** the integration is enabled but the skills service is unreachable at startup, **When** the agent finishes booting, **Then** the agent is healthy, serves retrieval queries normally, logs a warning about the unreachable service, and continues to retry discovery in the background.
3. **Given** a published skill is removed from the skills catalog while the agent is running, **When** the agent's next catalog refresh completes, **Then** that skill is no longer offered for free-text invocation and its slash command is no longer recognised, without a restart.

---

### User Story 4 - Published artifact delivery to the end user (Priority: P2)

When a skill produces an artifact, the user must be able to open or download it from the chat surface. The retrieval agent must not expose any internal routing or authentication detail of the skills service to the frontend; the link the user sees must be something the frontend proxy is permitted to fetch on the user's behalf.

**Why this priority**: Necessary for the P1 stories to feel complete, but the actual binary streaming is owned by the frontend proxy (out of scope here). The retrieval agent's job is only to present the right link shape, which is a small, well-bounded piece of work.

**Independent Test**: Trigger any skill that produces an artifact and inspect the link that reaches the frontend. Verify the link points at the frontend-proxy path (not the skills service directly), that it carries no secret, and that fetching it through the proxy successfully returns the artifact.

**Acceptance Scenarios**:

1. **Given** a skill call succeeds and returns a file, **When** the retrieval agent surfaces the result to the user, **Then** the artifact link in the user-visible message points at the frontend proxy path and does not include the internal skills-service URL or any shared secret.
2. **Given** a user clicks an artifact link, **When** the proxy fetches and streams the artifact, **Then** the user receives the file with its correct name and content type as advertised by the skill.

---

### Edge Cases

- A user's free-text request matches a published skill, but the skill has never been tested for that phrasing. The agent's normal selection logic is trusted; no special guardrail is added in this feature.
- A user types a slash command mid-sentence (e.g., "I was thinking /create-deck but maybe later"). The feature treats only messages whose trimmed content begins with `/` followed by a recognised command as slash invocations; anything else flows through free-text handling.
- A user invokes two skills back-to-back in the same conversation, producing two artifacts with the same default file name. The second artifact is allowed to supersede the first in any per-conversation storage; the chat transcript still retains both messages (each carrying its own link).
- A skill takes longer than the agent's per-call budget and times out. The user sees a clear "took too long" message; the agent does not retry automatically; the conversation continues.
- A skill returns a structured `needs-more-input` status (reserved in the contract, not emitted today). The integration's internal shape must be able to carry this state for a future release without breaking today's deployments; user-facing behaviour in this release is identical to any other non-success response.
- The skills service changes the schema of an existing skill's parameters between two catalog refreshes. The agent rebuilds its understanding of that skill on refresh rather than holding a stale definition.
- A slash-command invocation triggers a confidence/grounding judgement that would normally run on a generated answer. Because the user received an artifact rather than a generated answer, no confidence/grounding score is produced and none is surfaced.
- A slash-command invocation contains a phrase the agent would normally interpret as a persistent user preference ("in euros", "formal tone"). The feature must not silently persist that phrase as a cross-conversation preference — the user was instructing a one-off skill, not configuring the assistant.
- The skills service is reachable but rejects the call (wrong secret, oversized context, unknown skill id). The user sees a plain-language error in chat; the agent can, if appropriate, offer an alternative skill.

## Requirements *(mandatory)*

### Functional Requirements

#### Discovery & lifecycle

- **FR-001**: When the skills integration is enabled, the system MUST fetch the list of currently published skills from the skills service at startup and make them available for selection and slash-command routing.
- **FR-002**: The system MUST periodically refresh the list of published skills without restarting, so that skills added, removed, or changed on the skills service take effect within a bounded interval.
- **FR-003**: The system MUST boot and serve all existing, non-skill functionality even when the skills service is unreachable at startup; in that case, no skills are offered and discovery is retried in the background.
- **FR-004**: The system MUST expose a single configuration switch that fully disables the skills integration (no discovery, no skill selection, no slash-command routing), for rollback and environments where the skills service is not available.

#### Invocation paths

- **FR-005**: In free-text mode, the agent MUST be able to choose a published skill on its own when the user's request matches what the skill does, and MUST NOT offer or attempt a skill that is not in the current catalog.
- **FR-006**: When a user's message (trimmed of whitespace) begins with `/` followed by a published slash command, the system MUST treat it as a direct invocation of that skill and MUST NOT run the agent's normal reasoning step for that turn.
- **FR-007**: When a user's message begins with `/` followed by an unknown command, the system MUST refresh its catalog once out of cycle and, if the command is still unknown, fall back to treating the message as free text (with the leading slash-token removed) so the user still receives a useful response.
- **FR-008**: When either path invokes a skill, the system MUST send the user's current intent, the relevant recent conversation context, and any agent-gathered retrieval context alongside the call, within size limits that prevent the skills service from being overloaded on a single turn.
- **FR-009**: The system MUST identify the current LangGraph conversation to the skills service using a stable per-conversation identifier, so that repeated invocations in the same conversation can be linked together.

#### Context propagation & limits

- **FR-010**: The system MUST cap the amount of conversation history and retrieval context sent on any single skill invocation; when the natural inputs exceed the cap, the system MUST truncate on its side rather than relying on the skills service to reject the call.
- **FR-011**: The conversation history sent to the skills service MUST be in a format the skills service already understands and MUST preserve the ordering and role of recent turns.

#### Authentication, headers, and audit

- **FR-012**: Every outbound call to the skills service MUST carry the shared secret required for authentication and MUST NOT carry any header intended for server-internal overrides.
- **FR-013**: Every outbound call to the skills service MUST carry the end-user identifier associated with the conversation (or a documented fallback for background invocations) and the correlation identifier already established on the inbound request, so end-to-end tracing works without a new identifier being minted per skill call.
- **FR-014**: Every outbound call MUST be logged with at least: correlation identifier, skill identifier, outcome (success or failure type), observed latency, and any server-assigned run identifier returned in the response.

#### Result surfacing

- **FR-015**: When a skill succeeds, the system MUST present the produced artifact to the user as a link the frontend proxy can fetch on their behalf; the link MUST NOT expose the skills service's internal URL or any shared secret to the frontend or user.
- **FR-016**: When a skill fails (for any reason — unreachable service, authentication problem, skill-level error, timeout, over-budget input), the user MUST receive a clear, plain-language message in the conversation explaining that the skill did not run successfully; the conversation MUST remain usable for further turns.
- **FR-017**: The system MUST NOT automatically retry a failed skill call on the user's behalf, except for a single retry limited to the case where the request demonstrably never reached the skills service.

#### Integration with existing graph behaviours

- **FR-018**: A turn completed via direct slash-command dispatch MUST NOT cause the conversational-intent classifier to misclassify the trailing prompt text, and MUST NOT consume the agent's per-turn tool-iteration budget.
- **FR-019**: A turn whose final output is an artifact (not a generated textual answer) MUST NOT produce confidence/grounding judgements and MUST NOT be fed into the online answer-quality evaluation pipeline.
- **FR-020**: A turn completed via direct slash-command dispatch MUST NOT cause the cross-conversation preference store to absorb any phrasing from the slash command's brief as a durable user preference.
- **FR-021**: The system MUST preserve full tool-result metadata (artifact name, link, size, content type, server-assigned run id) through to the point where the user-visible link is constructed, without silent truncation.

#### Rollout and observability

- **FR-022**: When the integration is enabled, the skills currently available to users MUST be discoverable through the existing tools-listing endpoint the frontend already consults, so frontend menus and agent-selected tools stay in sync from a single source.
- **FR-023**: Outbound calls to the skills service MUST NOT clutter the existing tracing backend with spans that duplicate what is already captured at the retrieval-agent node level; end-to-end debugging MUST remain possible via correlation identifier through structured logs.

### Key Entities

- **Published skill**: An externally-defined capability the skills service advertises (for example, "create a deck"). Has a stable identifier, a human-readable name and short description, an expected typical latency, a declared input shape (what the skill needs to know to run), an indication of whether it is safe to retry, and at most one slash command users can type to invoke it directly.
- **Skill invocation**: One attempt to run a published skill on behalf of a user inside a specific conversation. Carries the user's intent, relevant recent conversation context, any agent-gathered retrieval context, and the conversation identifier. Produces either a success result (with an artifact and a server-assigned run identifier) or a failure with a reason.
- **Artifact**: The file a skill produces — for example, a presentation, landing page, or slide deck. Has a name, a content type, a size, and a server-side location. Users interact with it only through the frontend-proxied link.
- **Skill catalog**: The retrieval agent's cached view of currently published skills, refreshed periodically from the skills service. Source of truth for free-text skill selection, slash-command matching, and the tools-listing endpoint while the integration is enabled.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: In free-text mode, when a user asks in plain language for something a published skill produces, the agent selects the correct skill and delivers a working artifact link in the conversation in at least 90% of such requests across the initial three published skills.
- **SC-002**: In slash-command mode, invocations complete (success or clear failure message) within the skill's advertised expected latency plus 50%, in at least 95% of invocations over a rolling 7-day window.
- **SC-003**: Catalog changes on the skills service propagate to user-visible behaviour (tool availability and slash-command recognition) within one refresh interval, without any retrieval-agent restart, in 100% of refreshes where the skills service is reachable.
- **SC-004**: When the skills service is unreachable at retrieval-agent startup, 100% of retrieval-agent boots still succeed and continue to serve non-skill traffic, with discovery retried in the background.
- **SC-005**: Zero user-visible change occurs in the retrieval agent's conversational and retrieval behaviour when the integration is disabled by configuration, as verified by the existing regression suite.
- **SC-006**: No artifact link ever delivered to an end user contains the skills service's internal URL or any shared-secret material, verified by sampling at least 50 successful invocations in the first 30 days.
- **SC-007**: A slash-command invocation whose brief contains phrasing that would otherwise be interpreted as a durable preference results in zero new entries in the cross-conversation preference store, measured on a labelled test fixture.
- **SC-008**: For every invocation that reaches the skills service, an end-to-end trace can be reconstructed from retrieval-agent logs using only the inbound correlation identifier, in 100% of sampled invocations.
- **SC-009**: The confidence/grounding judgement pipeline and online answer-quality evaluation pipeline fire zero times on turns whose final output is an artifact rather than a generated answer, measured over a one-week observation window.
- **SC-010**: An unknown slash command degrades gracefully to free-text handling without producing a user-visible error page, stack trace, or agent-crash indicator, in 100% of observed unknown-slash invocations.

## Assumptions

- Users of the retrieval agent interact through the existing chat-style surface; the integration does not introduce any new direct API surface for end users.
- The skills service is the source of truth for which skills exist, what they do, what parameters they accept, and which slash command (if any) represents each skill.
- The frontend-proxy team owns the eventual binary streaming of artifact contents from the skills service to the user's browser; the retrieval agent's responsibility ends at constructing the link shape the proxy will consume.
- The frontend's slash-command menu (a separate surface from this feature) is populated from the same catalog the retrieval agent consults, so the set of slash commands the user sees matches what the retrieval agent will accept.
- Model selection for skill execution is decided entirely by the skills service; the retrieval agent never expresses a preference for which model runs a given skill.
- A single conversation corresponds one-to-one with a single skills-service conversation identifier, so artifacts produced in the same conversation can be grouped together server-side.
- The cross-conversation preference store is a known component of the retrieval agent and is the only surface where durable user preferences are persisted.
- Confidence/grounding judgement and online answer-quality evaluation are existing retrieval-agent subsystems whose contract is that they assess generated textual answers, not artifacts.
- The shared-secret value for calling the skills service is provisioned into the retrieval-agent's runtime environment by existing secret-management tooling, in the same way the knowledge-base proxy secret is today.
- The initial published skill set used to validate this feature is the three skills already live on the skills service: an HTML presentation builder, an HTML landing-page builder, and a PowerPoint deck builder.
