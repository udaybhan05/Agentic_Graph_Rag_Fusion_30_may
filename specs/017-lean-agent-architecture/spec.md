# Feature Specification: Lean Agent Architecture

**Feature Branch**: `017-lean-agent-architecture`
**Created**: 2026-03-18
**Status**: Draft
**Input**: User description: "Deeply analyze our agentic flow setup. We have agent, planner, verification, reflection, finalization — different LLM calls for each, causing unnecessary latency. Find a LangGraph-native way to simplify using the agent's own ReAct loop — so reflection and verification happen implicitly without losing quality. Don't overdo or underdo."

## Clarifications

### Session 2026-03-18

- Q: Should the separate `verify` node be replaced with a single-shot self-critique prompt, or removed entirely in favour of iterative refinement? → A: Removed entirely. Academic research on single-shot self-critique (TechRxiv 2026) shows correlated failure modes; iterative refinement (agent sees new tool results, revises plan) is fundamentally different and supported by the ReAct pattern the agent already runs.
- Q: How should the agent handle pure greetings when tools are enabled (no longer gated)? → A: Absorb via `<tool_policy>` prompt guidance. Accept +1-2s latency on greeting path (Sonnet agent vs Haiku gate) because greetings are <10% of traffic and the 50-60% savings on substantive queries dominate.
- Q: How is confidence derived without a separate LLM call? → A: Agent self-declares via a structured `<agent_metadata>` tag appended to its final answer. Finalize node parses the tag deterministically. Tag is stripped from user-visible streaming output.
- Q: How is context-dependent short-message disambiguation preserved (gate's most critical job)? → A: Explicit `<conversational_grounding>` prompt block in the agent system prompt covers "yes"/"ok"/"tell me more" as continuation, greeting+question mix, corrections, and pure greetings.
- Q: Is each phase independently rollback-able? → A: Yes — each of the four removals (planner, verify, gate, finalize LLM) has its own feature flag, so a regression in any one rolls back just that phase.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Fast Substantive Query (Priority: P1)

A user asks a factual or analytical question that requires knowledge-base data (e.g., "What's the NL Java developer rate and how does it compare to DK?"). The agent decides which tools to call, fans out across complementary data paradigms in parallel, iterates if needed, and produces a grounded answer — all within a single LLM-driven loop rather than a chain of planner → agent → verify LLM calls.

**Why this priority**: Substantive queries are the dominant traffic path (>90%). Every second shaved here compounds across all users. This is also where the current architecture burns 4-5 LLM calls to produce one answer.

**Independent Test**: Submit a multi-paradigm query (e.g., rate + org-chart). Verify the agent parallel-calls the complementary tools in one round, synthesizes an answer, and P95 end-to-end latency is at least 40% lower than the current baseline with quality (hallucination rate, QA score) preserved.

**Acceptance Scenarios**:

1. **Given** the agent has SQL, graph, and vector tools enabled, **When** the user submits a query spanning multiple data paradigms, **Then** the agent calls complementary tools in parallel within a single round and produces a grounded answer without invoking a separate planner or verifier LLM.
2. **Given** tool results are incomplete for part of the question, **When** the agent detects the gap in its reflection checkpoint, **Then** it calls additional tools within the same loop rather than emitting a weak final answer.
3. **Given** the agent emits its final answer, **When** finalize runs, **Then** confidence and grounding fields are populated from the agent's self-declared metadata tag without an additional LLM call.

---

### User Story 2 - Creative and Generative Requests (Priority: P1)

A user asks for a creative or generative output with no retrieval need (e.g., "Create a persona for a product manager", "Summarize what we discussed"). The agent recognizes the task requires its own reasoning and writing, not tool use, and responds directly without searching the knowledge base.

**Why this priority**: The current architecture misroutes these to the full agent+tools pipeline, where the "when in doubt, search" bias causes unnecessary retrievals, slower responses, and the known bug where creative tasks get contaminated by KB search results (reported by CTO Christian).

**Independent Test**: Submit "Create a PM persona" and "Summarize our discussion". Verify the agent responds without calling any tools, within a single LLM round, and the response is coherent and focused on the creative task rather than polluted by retrieval context.

**Acceptance Scenarios**:

1. **Given** the user asks for a persona draft with no retrieval markers, **When** the agent evaluates the request, **Then** it responds directly using its own reasoning without invoking retrieval tools.
2. **Given** the user asks the agent to summarize earlier conversation, **When** the agent evaluates the request, **Then** it synthesizes from the conversation history without redundant retrieval.

---

### User Story 3 - Context-Dependent Follow-Ups (Priority: P1)

A user sends a short follow-up message after a substantive exchange — "yes", "tell me more", "sure", "go ahead". The agent interprets the message in the context of the prior turn and continues the topic (calling tools if the prior exchange implied retrieval) rather than treating it as a standalone greeting.

**Why this priority**: Today's `conversational_gate` node uses 3 turns of conversation history to make this distinction. Without the gate, the agent must absorb this responsibility via prompt guidance or the conversation will feel broken ("yes to what?").

**Independent Test**: After the agent asks a clarifying question, the user replies "yes"; verify the agent proceeds with the implied action. After the agent produces a data-grounded answer, the user says "tell me more"; verify the agent fetches deeper or adjacent data rather than paraphrasing.

**Acceptance Scenarios**:

1. **Given** the last AI turn asked the user a question or offered options, **When** the user replies with a short affirmation ("yes", "ok", "go ahead"), **Then** the agent proceeds with the implied action using message history as context.
2. **Given** the last AI turn delivered a substantive tool-grounded answer, **When** the user asks "tell me more" or "what else", **Then** the agent fetches deeper information rather than paraphrasing what it already said.
3. **Given** the user sends a pure greeting with no prior substantive context ("Hi!", "Good morning"), **When** the agent evaluates the message, **Then** it responds warmly without tools.

---

### User Story 4 - Ambiguous Queries Still Trigger Clarification (Priority: P1)

A user sends an ambiguous query with no searchable entities ("help me with the document", "which one should I pick?"). The agent invokes the `request_clarification` tool rather than speculatively searching, preserving the behavior introduced in an earlier fix (PR #21800).

**Why this priority**: Clarification is a known-good pattern that prevents wasted tool rounds and noisy results. The refactor must not regress this; the `request_clarification` tool must remain available to the agent and the prompt guidance for ambiguity handling must carry forward unchanged.

**Independent Test**: Submit "help me with the document" as a first message with no prior context. Verify the agent calls `request_clarification` with specific options rather than searching.

**Acceptance Scenarios**:

1. **Given** a query has no searchable entities, keywords, or prior context, **When** the agent evaluates the request, **Then** it calls `request_clarification` with concrete options rather than a speculative tool fan-out.
2. **Given** the user responds to a clarification question, **When** the agent receives the answer, **Then** it proceeds with the clarified intent using the full message history.

---

### User Story 5 - Ungrounded Answer Gets Caught by Iterative Refinement (Priority: P2)

A user asks a complex multi-step question (e.g., rate rollup for a specific team requiring both org-chart and rate data). The agent's first tool round returns incomplete data. Rather than emitting a weak answer, the agent self-reviews against its evidence and either calls additional tools (if rounds remain) or qualifies the claim explicitly in the final answer.

**Why this priority**: This is the quality-preservation mechanism that replaces the removed `verify` node. It uses iterative refinement — which is supported by research — rather than single-shot self-critique — which is not.

**Independent Test**: Submit a question whose answer requires data from two tools where the first tool alone is insufficient. Verify the agent calls the second tool in a subsequent round within the same loop, and the final answer is fully grounded.

**Acceptance Scenarios**:

1. **Given** the agent has called tools and received partial results, **When** it prepares its final answer, **Then** it reviews each factual claim against the tool evidence and calls additional tools if gaps exist and rounds remain.
2. **Given** the agent has exhausted its tool rounds with incomplete evidence, **When** it produces the final answer, **Then** it explicitly qualifies claims that lack full support ("Based on partial evidence...") rather than stating them confidently.

---

### User Story 6 - Tools-Disabled Mode (Priority: P2)

A user turns off all tools via the frontend toggle. The system routes the query through a fast direct-response path without invoking the full agent pipeline, preserving the existing "chat without retrieval" experience.

**Why this priority**: This is a user-driven mode, not a greeting detection. Keeping the `direct_response` node for this path means Haiku-speed responses (~2-3s) when the user explicitly opts out of retrieval.

**Independent Test**: Send a query with `tools: []` in the request. Verify response comes from the fast direct path (no agent invocation) and latency is under 4 seconds.

**Acceptance Scenarios**:

1. **Given** the user disables all tools in the frontend, **When** a query is submitted, **Then** the system uses the direct-response path and returns a response within 4 seconds.
2. **Given** the direct-response path is taken, **When** finalize runs, **Then** it completes deterministically without an LLM call.

---

### Edge Cases

- What happens when the agent fails to emit the `<agent_metadata>` tag in its final answer? The finalize node records `confidence="unknown"` and `grounding="not_applicable"` honestly; a monitoring metric tracks emission rate and alerts if it drops below 95%.
- What happens when a tool call fails mid-loop? The agent sees the error as a `ToolMessage`, decides whether to retry the same tool, try an alternative, or acknowledge the failure in the final answer — unchanged from current behavior.
- What happens when a user query spans both creative and factual components ("Draft a persona for a PM and include our current rate data")? The agent recognizes the mixed intent, calls retrieval tools for the factual portion, and uses its own generation for the creative portion — guided by `<tool_policy>`.
- What happens when the `<agent_metadata>` tag appears mid-stream and hasn't finished parsing? The SSE filter buffers up to ~500 characters at stream tail to detect partial tag opens; if the tag doesn't complete by stream end, the filter emits literal content (fail-open) and the monitoring metric captures the miss.
- What happens when the agent's consolidated system prompt exceeds the context window? The existing state-distillation mechanism (Spec 015) handles long conversations; the prompt itself is cached (Spec 013) to keep per-call cost low.
- What happens during phase rollout if one phase regresses? Each phase has an independent feature flag; flipping the flag rolls back just that phase without losing wins from earlier phases.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The agent graph MUST remove the dedicated `planner` LLM call. Tool planning MUST be handled by the agent's native reasoning (extended thinking) within the main agent LLM call.
- **FR-002**: The agent graph MUST remove the dedicated `verify` node. Grounding review MUST be handled by (a) iterative refinement within the ReAct loop and (b) an explicit pre-response review prompt block in the agent system prompt.
- **FR-003**: The agent graph MUST remove the dedicated `conversational_gate` node. Intent classification (conversational vs substantive) MUST be handled via the agent's `<tool_policy>` prompt block.
- **FR-004**: The `finalize` node MUST become fully deterministic — no LLM call. Confidence and grounding MUST be derived from the agent's self-declared `<agent_metadata>` tag in the final message, with a fallback of `"unknown"` when the tag is missing.
- **FR-005**: The `direct_response` node MUST be preserved for the "tools disabled" path. It MUST continue to use Haiku and return responses in under 4 seconds.
- **FR-006**: The agent system prompt MUST include a `<conversational_grounding>` block covering: (a) short-message continuation in context, (b) "tell me more" → fetch deeper data, (c) polite acknowledgments after substantive answers, (d) pure greetings, (e) greeting+question mix, (f) short corrections.
- **FR-007**: The agent system prompt MUST include a `<final_answer_review>` block instructing the agent to check each claim against tool evidence before emitting the final answer, with the option to call additional tools or qualify claims when evidence is weak.
- **FR-008**: The agent system prompt MUST include a `<final_answer_format>` block specifying the `<agent_metadata>` XML tag schema that the agent appends to its final answer.
- **FR-009**: The SSE streaming layer (`copilot.py`) MUST strip the `<agent_metadata>` tag from `TEXT_MESSAGE_CONTENT` and `StateSnapshotEvent` events before forwarding to the frontend, so end users never see raw XML metadata.
- **FR-010**: All recent production fixes MUST be preserved verbatim: (a) `request_clarification` tool visibility and unconditional auto-injection (PR #21800), (b) Gemini prefill sanitization for system-injected messages (PR #21800), (c) first-principles parallel-fanout prompt text (PR #21794), (d) document-metadata message filtering.
- **FR-011**: Each phase of the refactor MUST have its own configuration-only feature flag permitting instant rollback without redeployment.
- **FR-012**: Golden test suite MUST cover the query types where regression risk is non-trivial, specifically: context-dependent short messages, creative/generative requests, no-data honest responses, and summarization-of-prior-conversation.
- **FR-013**: The `ExecutionMeta` schema exposed to downstream consumers (glass-box-be, glass-box-fe, retrieval-agent-ui) MUST retain the same field names and types; only the derivation method changes.
- **FR-014**: The graph MUST remain compatible with the existing AG-UI event contract — no hardcoded node names on the frontend, no changes to event types.

### Non-Functional Requirements

- **NFR-001**: Refactor MUST reduce LLM calls per tool-using query from 4-5 to 1 (agent only).
- **NFR-002**: Refactor MUST preserve or improve the Phoenix `hallucination` evaluator rate on the evaluation golden suite.
- **NFR-003**: Refactor MUST preserve or improve the Phoenix `qa` evaluator score on the evaluation golden suite.
- **NFR-004**: Agent metadata tag emission rate MUST reach ≥95% on production traces after rollout.
- **NFR-005**: Downstream repositories (glass-box-be, glass-box-fe, retrieval-agent-ui) MUST require zero code changes beyond optional regenerated client types.

### Key Entities

- **Agent Node**: The single LLM node for tool queries. Hosts intent classification, planning (via extended thinking), tool execution, iterative refinement, and pre-response review via its consolidated system prompt.
- **Direct-Response Node**: Fast Haiku path preserved for the "tools disabled" user mode; bypasses the agent entirely.
- **Tools Node**: Deterministic HTTP tool executor; unchanged.
- **Reflect Node**: Deterministic reflection checkpoint that injects a summary of tool results; unchanged.
- **Finalize Node**: Deterministic post-processing — derives `confidence`, `grounding`, `intent_label`, and `execution_meta` from observable state and the agent's metadata tag; no LLM call.
- **`<agent_metadata>` Tag**: XML-like block appended by the agent to its final message, containing `<confidence>`, `<grounding>`, and `<reasoning>` fields. Stripped from user-visible output; parsed by finalize and emitted to observability.
- **Feature Flags**: `graph.planner_enabled`, `graph.verify_node_enabled`, `graph.gate_node_enabled`, `graph.finalize_llm_confidence` — each independently rolls back one phase.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: P95 end-to-end latency on tool-using queries decreases by at least 40% versus current baseline, measured on the golden suite and 24h of production traces.
- **SC-002**: P50 end-to-end latency on tool-using queries decreases by at least 50% versus current baseline.
- **SC-003**: Phoenix `hallucination` rate is equal to or lower than the current baseline on the evaluation suite.
- **SC-004**: Phoenix `qa` score is equal to or higher than the current baseline on the evaluation suite.
- **SC-005**: Greeting-path latency regression is bounded at +2 seconds maximum (accepted trade-off; greetings <10% of traffic).
- **SC-006**: Agent metadata tag emission rate reaches ≥95% on production traces within two weeks of full rollout.
- **SC-007**: Zero code changes required in glass-box-be, glass-box-fe, retrieval-agent-ui beyond optional regenerated client types.
- **SC-008**: Golden query suite pass rate is 100% after each phase.
- **SC-009**: Each phase's feature flag demonstrably rolls back that phase's behavior without affecting other phases.

## Assumptions

- **Claude Sonnet 4.6 handles planning natively**: Anthropic's release notes (2026) ship "agent planning" as a headline capability of Sonnet 4.6. Extended thinking replaces the dedicated planner LLM call without quality loss.
- **Iterative refinement is not single-shot self-critique**: Research caution ("Limits of Self-Correction in LLMs", TechRxiv 2026) applies to asking the same model "was your answer right?" in the same context. It does not apply to the ReAct loop where the agent sees new tool results before revising its plan.
- **Prompt caching keeps consolidated prompt costs low**: Spec 013's prompt-caching design caches the static prompt prefix. Adding `<conversational_grounding>`, `<final_answer_review>`, and `<final_answer_format>` blocks grows the prompt but not the per-call cost.
- **Greeting latency trade-off is acceptable**: Greetings are <10% of traffic per production logs. The +1-2s regression on this minority path is dominated by 5-15 second savings on the >90% substantive-query path.
- **Observable state suffices for most execution_meta fields**: `tool_rounds`, `source_count`, `errors`, `tokens_used`, `latency_ms`, `intent_label` are all derivable without an LLM call. Only `confidence` and `grounding` benefit from agent self-declaration.
- **Feature flags suffice for rollback**: Each phase's flag reverts just that phase; no code redeployment needed for rollback during the rollout period.

## Gray-Area Query Coverage

The agent must decide "tools or not" even when tools are bound. The spec covers this at four prompt layers (`<tool_policy>`, `<conversational_grounding>`, `<ambiguity_handling>`, `<final_answer_review>`) and enforces it with golden tests. The following shapes are explicitly in scope and must have dedicated golden rows:

- **Clarification-worthy queries**: no searchable entities → agent calls `request_clarification` (preserves PR #21800). Covered by US4.
- **Pure creative/generative**: "Draft a persona", "Write an email" → 0 tool calls. Covered by US2.
- **Pure conversational / follow-up**: "yes", "thanks", "tell me more" in context → handled via `<conversational_grounding>`. Covered by US3.
- **Hybrid creative-plus-retrieval**: "Draft an intro email to our top Java developer in NL" → tools first (fetch developer), then draft. New golden `hybrid_creative_plus_retrieval`.
- **Common-knowledge questions**: "What's a REST API?", "2+2?" → 0 tool calls; answer from model's training knowledge. New golden `common_knowledge_no_tools`.
- **Self-reference queries**: "What did you just tell me?", "Repeat that in Polish" → 0 tool calls; answer from conversation history. New golden `self_reference_no_tools`.
- **Partial-data queries**: agent can answer part of the question from tools but not all → answer the supported part, acknowledge the gap honestly (no fabrication). Enforced by `<final_answer_review>`. New golden `partial_data_honest_gap`.
- **Multi-turn refinement**: user's follow-up narrows a prior query ("just for NL, not EU") → agent re-runs the prior tool with the refined parameter rather than treating it as a fresh query. Covered by US3 + new golden `refinement_reruns_tool`.

These are not new architectural commitments — they are guardrail golden tests that validate the four prompt layers correctly handle the full intent surface the agent faces in production.

## Out of Scope

- Subagent / subgraph patterns for heavy paradigms (NL-to-SQL, NL-to-Cypher) — noted as future work.
- Adaptive reasoning effort (starting at minimal, escalating on demand) — future work.
- Tool-result summarization via a separate Haiku call — future work if context bloat becomes an issue beyond Spec 015.
- Optional `self_critique` tool the agent can invoke when uncertain — future work.
- Speculative tool prefetching — noted but deferred.
- Changes to the cross-session memory layer (Spec 016) — orthogonal and preserved.
- Changes to state distillation (Spec 015) — orthogonal and preserved.
- Frontend or backend code changes beyond optional regenerated client types.
- LLM-based intent classifier as a separate node — rejected; first-principles prompt guidance covers the full intent surface (see `brainstorming.md` §7 Rejected Alternatives and §8 Q7-Q11).
