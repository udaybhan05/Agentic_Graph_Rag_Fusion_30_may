# Feature Specification: Skill plan-trace as canonical artifact + structured iteration

**Feature Branch**: `024-skill-plan-iteration`
**Created**: 2026-04-27
**Status**: Draft
**Input**: User description: skill plan-trace as canonical artifact + structured iteration across all three Thinky skills (powerpoint-deck, html-presentation, html-landing-pages).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Refine a generated artifact in seconds, not minutes (Priority: P1)

A user has just generated a deck (or HTML presentation, or landing page) via a skill call. They want to change a specific element — a slide title, a section's bullet list, an image hint, the order of two slides — and they say so in natural language. The system applies that targeted change and returns an updated artifact in well under the time it took to generate the original. No re-derivation of the rest of the deck.

**Why this priority**: This is the headline value of the whole spec. Iteration is the dominant user pattern after first generation, and today every refinement costs the same as a full regeneration. Cutting iteration latency by an order of magnitude turns the skill from "use sparingly because it's slow" into "use freely as a working tool."

**Independent Test**: Generate a deck, then ask "change slide 2 title to 'Q3 Highlights'." Verify the new artifact arrives in under 10 seconds at p50, has only the title changed, and that all other slides are byte-identical to the prior render.

**Acceptance Scenarios**:

1. **Given** a deck has just been generated and the user references slide 2 by index, **When** they ask to change its title, **Then** the system returns a new deck within 10 seconds with that title change applied and nothing else altered.
2. **Given** an HTML landing page was generated with a Pricing section, **When** the user says "remove the pricing section," **Then** the next render contains all other sections unchanged and the pricing section gone.
3. **Given** a previously iterated artifact (revision v1.2), **When** the user says "go back to v1," **Then** the system re-renders v1's plan and returns the resulting artifact without invoking any LLM.

---

### User Story 2 - See and reference what the system actually decided (Priority: P1)

When a skill produces an artifact, the user can expand the tool details panel and see a structured breakdown of the plan: per slide or per section, the layout/component used, the key text, image hints, and notes. They can refer to specific items by index ("slide 4", "the testimonial section") with confidence that the references resolve.

**Why this priority**: This is what makes Story 1 usable. Without a visible plan, users can't precisely reference the parts they want to change. With it, iteration becomes conversational and grounded in the same structure the system uses.

**Independent Test**: Generate any artifact, expand the tool-details panel, verify the expanded view shows a non-empty plan with one entry per slide/section, each entry showing the layout/component name and at least the title/headline. Verify the indices in that view align with what the user can reference in chat.

**Acceptance Scenarios**:

1. **Given** a successful skill call, **When** the user expands the tool details, **Then** the panel shows a 4-bullet plan summary plus a slide-by-slide / section-by-section list with consistent indices.
2. **Given** the expanded plan view, **When** the user clicks an "edit slide N" affordance, **Then** the chat input is populated with a structured edit prompt referencing that slide.
3. **Given** the expanded plan view, **When** the user reads a slide entry, **Then** they can see at minimum the slide title, the layout/component used, and a short summary of its content.

---

### User Story 3 - Generate any of the three artifact types from the same compositional model (Priority: P1)

The new structured plan applies uniformly across PowerPoint decks, HTML presentations, and HTML landing pages. The HTML skills compose from a typed component library (hero variants, feature grids, testimonials, pricing, FAQ, CTAs, footers, etc.) rather than emitting freeform code. Brand consistency is enforced by the renderer; the user never has to ask for it.

**Why this priority**: Without HTML skill coverage, half of the latency and reliability problems remain. The structural shift only pays off if it covers the full skill surface. This story bundles the HTML extension and component library work that makes Stories 1 and 2 work for HTML artifacts, not just PowerPoint.

**Independent Test**: Generate one of each artifact type from the golden set. Verify all three pass brand validation, all three produce a non-empty plan visible in the tool-details panel, and the same iteration mechanics from Story 1 work for all three.

**Acceptance Scenarios**:

1. **Given** a request for a landing page, **When** the system completes generation, **Then** the artifact passes brand validation without any post-generation fixes.
2. **Given** a generated HTML presentation, **When** the user asks to swap two sections, **Then** the new artifact reflects the swap with all other sections byte-identical.
3. **Given** a request that would require a layout the component library doesn't cover, **When** the system generates, **Then** it either picks the closest matching component or emits a clearly flagged freeform section that operators can later promote to a typed component.

---

### User Story 4 - Plans are forkable, rewindable, and schema-aware (Priority: P2)

A plan carries identifying metadata: a unique identifier, a parent identifier (the revision it was derived from), a schema version, and the brand template version it was rendered against. The user can rewind to any historical revision instantly, fork from any revision to explore alternatives, and the system gracefully handles iteration on plans whose schema has since evolved.

**Why this priority**: Users will increasingly want history affordances ("show me v1 again," "fork from v1.1 and try a different approach") once iteration is fast enough to make exploration cheap. Schema versioning prevents a forced rewrite of all persisted plans every time the model gains a new field.

**Independent Test**: After three sequential iterations, the system should be able to render any of the four resulting revisions (v1, v1.1, v1.2, v1.3) on demand. After a schema evolution, an iteration on a v1-schema plan should either auto-upgrade or refuse cleanly with a regeneration suggestion.

**Acceptance Scenarios**:

1. **Given** a chain of three iterations, **When** the user asks to rewind to the original, **Then** the system returns the original plan's render in under 5 seconds (renderer-only, no LLM call).
2. **Given** a plan tagged with a stale schema version, **When** the user attempts iteration, **Then** the system either auto-upgrades the plan if the new schema is forward-compatible, or refuses with a clear regeneration suggestion otherwise.
3. **Given** the brand template library has changed since the original render, **When** the user iterates, **Then** the system surfaces the version mismatch and lets the user choose between visual continuity (original template) and refresh (current template).

---

### User Story 5 - Operators see where the planner is escaping the structured path (Priority: P2)

For HTML skills, freeform sections (the escape hatch for content the component library doesn't cover) are first-class citizens of telemetry. Operators can see the freeform-usage rate, see which content shapes recur as freeform, and prioritise component library expansion accordingly.

**Why this priority**: Without this signal, the freeform escape hatch silently becomes the dominant path and the spec's expressiveness goal regresses to the current LLM-loop world. With it, the component library improves over time based on actual usage patterns.

**Independent Test**: Run 100 generations across the HTML golden set. Verify the freeform-section rate is below the threshold and that recurring freeform shapes are surfaced via telemetry as candidates for promotion to typed components.

**Acceptance Scenarios**:

1. **Given** a deployed system handling production traffic, **When** an operator queries telemetry, **Then** they can see freeform-section usage as a percentage of total generated plans per skill.
2. **Given** a freeform shape that has appeared three or more times in similar form, **When** the operator reviews telemetry, **Then** the shape is flagged as a candidate for promotion to a typed component.
3. **Given** the freeform-section rate exceeds the configured threshold, **When** an operator reviews dashboards, **Then** an alert is visible naming the skill and the rate.

---

### User Story 6 - Brand and rendering are deterministic (Priority: P2)

Re-rendering the same plan against the same brand template version produces byte-identical output every time. The user can rely on visual continuity across revisions when they only changed text; they get a refresh only when they explicitly opt into a newer template version.

**Why this priority**: Determinism is what makes iteration trustworthy. If "I only changed the title" produces a deck whose other slides also subtly drift, users lose confidence in the system. This story is an internal invariant that backs the user-facing promise of clean iteration.

**Independent Test**: Render the same plan 100 times. Verify the output bytes are identical across all 100 renders.

**Acceptance Scenarios**:

1. **Given** a fixed plan and a fixed template version, **When** the renderer runs 100 times, **Then** the output bytes are identical for all runs.
2. **Given** a plan rendered against template version A and an iteration request after template version B has shipped, **When** the iteration runs, **Then** the user is informed of the version delta and can choose which template to render against.

---

### Edge Cases

- **Vague iteration request**: User says "make it better" or "polish slide 3" with no specific change. System detects low patcher confidence and refuses with a clear suggestion to either be more specific or run a full regeneration. No silent guessing.
- **Stale-schema iteration**: User iterates on a plan whose schema has been superseded. System attempts forward-compatible upgrade if possible; otherwise refuses with a clear regeneration suggestion.
- **Sanitiser rejects freeform HTML**: User's freeform section contains markup that fails the sanitiser allowlist. System returns a structured error pointing at the offending content and the rule that flagged it.
- **Rewind to a missing revision**: User asks to rewind to a revision that no longer exists (purged by retention). System returns a clear "revision not found" error and shows the available revisions.
- **Patch produces an invalid plan**: Patcher emits ops that, when applied, breach a schema constraint (e.g., too many slides, an empty title). System retries the patcher once with the validation error appended; on second failure, refuses cleanly.
- **Concurrent iterations on the same plan**: Two iterations queued against the same prior revision. System serialises and creates two new revisions, each with the same parent. Both are valid; they form a fork.
- **Renderer fails after a successful patch**: Patched plan validated, but renderer throws (asset missing, layout incompatibility). System rolls back, preserves the prior revision, returns a render-error response naming the cause.
- **Patch op references a path that does not exist**: User says "change slide 12 title" on a 10-slide deck. Patcher detects out-of-range, returns an explanation rather than emitting a no-op.
- **Iteration intent is ambiguous**: User in mid-conversation says "make a deck about Y" — could be new generation or iteration. System defaults to new generation unless an explicit prior plan reference is supplied; users can disambiguate by clicking the explicit "Edit" affordance on a prior plan.
- **Plan is too large to ship inline**: A 30-slide deck with full speaker notes exceeds inline payload limits for the tool-result message. System ships a summary inline and a reference URL for the full plan.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST emit a structured plan as the canonical artifact for every successful generation in the powerpoint-deck, html-presentation, and html-landing-pages skills.
- **FR-002**: System MUST persist every plan with both a durable record (long-lived) and a hot record (fast access) keyed by the conversation thread, the skill identifier, and the plan identifier.
- **FR-003**: System MUST validate planner output against schema constraints before invoking the renderer, and MUST surface validation failures to the caller as actionable errors.
- **FR-004**: Renderer MUST produce byte-identical artifacts when given the same plan and the same brand template version across repeated runs.
- **FR-005**: System MUST expose a plan summary, the plan identifier, and a reference to the full plan in every successful skill tool result so the FE can render a structured trace.
- **FR-006**: FE MUST display a 4-bullet plan summary inline in the chat after every successful skill call.
- **FR-007**: FE MUST provide an expanded view that shows the full slide-by-slide or section-by-section breakdown of the plan, with stable indices the user can reference.
- **FR-008**: FE MUST provide affordances on the expanded plan view that let the user trigger an edit on a specific slide or section, populating the chat input with a structured edit prompt.
- **FR-009**: System MUST accept iteration requests that reference a prior plan identifier and a natural-language change description.
- **FR-010**: System MUST convert natural-language change descriptions into a list of structured patch operations against the prior plan.
- **FR-011**: System MUST refuse iteration requests where the change description is too vague to map to specific patch operations, and MUST recommend full regeneration in those cases. The vagueness threshold is operator-tunable.
- **FR-012**: System MUST validate the patched plan against the same schema constraints that gated the original plan, and MUST retry the patcher once with the validation error appended on first failure.
- **FR-013**: System MUST persist every plan revision with a parent pointer so revisions form a tree (not a linear list), supporting forks from any historical revision.
- **FR-014**: System MUST allow users to rewind to any historical plan revision, re-rendering deterministically without invoking any LLM.
- **FR-015**: Every plan MUST carry its schema version. Iteration on a plan whose schema is no longer current MUST either auto-upgrade (if forward-compatible) or refuse with a clear message.
- **FR-016**: Every plan MUST carry the brand template library version used to render it.
- **FR-017**: When the active brand template version differs from the version recorded on the prior plan, the system MUST surface the mismatch on iteration and let the user choose between visual continuity (original version) and refresh (current version).
- **FR-018**: For HTML skills, the planner output MUST consist of a sequence of typed components drawn from a closed library, optionally including sanitised freeform sections as an escape hatch.
- **FR-019**: System MUST sanitise and brand-token-inject any freeform HTML sections before they reach the rendered artifact.
- **FR-020**: System MUST emit telemetry tracking the rate of freeform-section usage per skill, and MUST surface alerts when the rate exceeds the configured threshold.
- **FR-021**: For powerpoint-deck, the planner output MUST consist of slides drawn from the existing closed-world layout enum. No freeform escape hatch applies for powerpoint-deck.
- **FR-022**: All existing non-iteration skill call paths MUST continue to work unchanged. Existing endpoints MUST NOT change shape; only additive fields are permitted.
- **FR-023**: Iteration intent detection MUST be conservative: a request is treated as iteration only when a prior plan identifier is explicitly supplied. Free-text mention of "the prior deck" without an identifier MUST default to new generation.
- **FR-024**: System MUST store plan summaries in cross-session memory (per conversation thread, per skill, per plan revision) so that the agent can reference them on subsequent turns without re-fetching from durable storage.
- **FR-025**: Plan artifacts MUST be servable through the same authorisation pattern as the existing artifact files (no new auth surface).
- **FR-026**: System MUST log per-call timings separately for plan generation, patch application, validation, and rendering, so operators can attribute slowness.
- **FR-027**: Validation errors at any stage (planner, patcher, renderer) MUST be surfaced to the user as actionable messages naming the rule that failed and the offending element.
- **FR-028**: System MUST support a freeform-section promotion workflow: when a freeform shape recurs across multiple plans, telemetry MUST surface it as a candidate for promotion to a typed component, and operators can act on the suggestion.
- **FR-029**: System MUST cap the size of any single plan according to the existing skill caps (max slide / section count, per-field length limits) and reject patches that would breach those caps.

### Key Entities *(include if feature involves data)*

- **SkillPlan**: The canonical structured representation of a generated artifact. Carries a unique identifier, a parent identifier (nullable, points to the prior revision), a schema version, the brand template library version, the skill identifier, the conversation thread identifier, the originating change description (for non-root revisions), an ordered list of slides or sections, and creation metadata. Persisted both as a durable sidecar and a hot per-thread record.
- **SlideOrSection**: A unit within a SkillPlan. For powerpoint-deck, drawn from the existing closed layout enum (TITLE, AGENDA, BREAKER, etc.). For HTML skills, a typed component reference with typed props, OR a sanitised freeform escape variant.
- **Component**: A library element for the HTML skills. Has a name, a typed prop schema, a brand-aware template, and a category (Hero, Feature, Testimonial, Pricing, FAQ, CTA, Footer, etc.). Each component is independently versioned.
- **PlanRevision**: A node in the revision tree. Each revision points to its plan content, its parent revision (nullable), the artifact it produced, and the template version used.
- **PatchOperation**: A single edit unit (operation type, target path, value). A list of these is a Patch. Patches are applied deterministically; the same patch on the same plan produces the same revision.
- **ChangeRequest**: The pair (prior plan identifier, natural-language description) that triggers iteration. The description is converted into a Patch by the patcher stage.
- **BrandTemplateLibrary**: The versioned collection of templates and brand assets the renderer uses. Pinned by version into each plan so re-rendering is deterministic across template evolutions.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Iteration completes in under 10 seconds at p50 and under 20 seconds at p95 on the golden-set fixture, across all three skills.
- **SC-002**: First-call generation completes in under 30 seconds at p50 for powerpoint-deck and under 60 seconds at p50 for HTML skills.
- **SC-003**: 100 % of generated artifacts on the golden set pass brand validation without any post-generation manual fixes.
- **SC-004**: Re-rendering the same plan against the same template version produces byte-identical output across 100 trials per skill.
- **SC-005**: At least 30 % of skill calls within an active conversation thread are iterations on a prior plan within 2 weeks of the FE iteration UX rolling out.
- **SC-006**: At most 15 % of generated HTML plans contain a freeform section. If the rate exceeds this, the component library is treated as incomplete and prioritised for expansion.
- **SC-007**: Zero unhandled validation errors (planner, patcher, renderer) surfaced to users in production over any 100-call window.
- **SC-008**: Average cost per iteration is at least 80 % lower than the cost of a full regeneration of the same artifact.
- **SC-009**: Users can produce an iterated artifact starting from a referenced slide or section in no more than two conversational turns (one to identify the change, one to receive the result).
- **SC-010**: The tool-details collapsible is non-empty and accurately reflects the produced plan for 100 % of successful skill calls.
- **SC-011**: The 95th-percentile rewind operation (re-render any historical plan revision) completes in under 5 seconds.
- **SC-012**: Stale-schema iteration paths are exercised in at least one fixture per skill to confirm the upgrade-or-refuse policy works end to end.

## Assumptions

- Sonnet 4.6 remains the default LLM. Migrating to a different model is out of scope.
- The existing artifact storage and authorisation pattern (used for `.pptx` / `.html` downloads) extends naturally to the plan sidecar with no new auth surface.
- The FE has an existing tool-details collapsible that already accepts arbitrary structured payloads; this spec extends payload, not the underlying protocol.
- Cross-session memory in the agent layer can hold per-thread plan summaries (small JSON, well under 10 KB each) without backend changes.
- Brand validation rules are well-known and can be encoded as schema constraints in the planner data models, allowing most violations to be caught at plan time rather than post-render.
- Users will tend to refine before downloading. If they don't, the iteration UX needs no special accommodation; first-call generation stays the default path.
- The existing spec 022 Track 1 (prompt cache, allowlist fix) and recently-shipped stability fixes (PRs 22070, 22071, 22072) keep the LLM-loop fallback path working for any case the planner+renderer can't yet cover.
- Spec 023 (streaming skill execution) is independent and can ship in parallel without conflict.
- Result caching (Track 3 from spec 022) is independent and can ship later, simplified by the deterministic plan-as-cache-key approach this spec enables.
- The HTML component library can be seeded from existing patterns documented in `references/component-library.md` for each skill, formalising what the LLM is already implicitly using rather than designing new patterns.
- Glass-box-fe team will deliver the FE side based on the structured payload shape documented in this spec's downstream plan; their schedule is independent and will be coordinated separately.
- **Rewind UX is backend-only in v1**: the persistence layer makes any historical revision re-renderable via `load_plan(plan_id)` (covers SC-011's p95 ≤ 5 s on the backend), but the FE affordance to invoke a rewind is deferred to the same later phase that ships the revision-history view. US4's "rewind to v1" acceptance scenario is satisfied at the API surface in v1; user-driven rewind through the UI is v2 scope. Fixing this is a small additive FE task once the history view ships — no backend rework needed.
