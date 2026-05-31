# Feature Specification: Tool Lane Selection & Verification

**Feature Branch**: `020-tool-lane-selection`
**Created**: 2026-04-20
**Status**: Draft
**Input**: User description: "Make the agent reliably pick the right tools — use the LLM directly when that's enough, fan out internal KB tools for internal questions, combine internal + web when the question touches both, and use web alone when it's outside-world. The agent's prose already describes these lanes, but decisions are fused with tool selection in one step and mis-commitments are silent and unrecoverable."

## User Scenarios & Testing *(mandatory)*

### User Story 1 — Hybrid questions fan out both internal and web sources (Priority: P1)

A user asks a question that names an entity native to the deployment's knowledge base AND asks for outside-world facts about it — e.g. *"Any news about emagine?"*, *"How is emagine performing in the market?"*, *"What are people saying about our consultancy lately?"*. Today the agent commits to a single paradigm (usually internal, sometimes web) and ships a one-sided answer: either the KB perspective with no market context, or generic web search with no internal grounding. The user expects both perspectives returned in one turn, cited clearly from both, so they can see what the company knows internally AND what the outside world is saying.

**Why this priority**: This is the explicit top complaint from the head of engineering and the most damaging failure mode — on these queries the agent silently ships a factually weaker answer than the evidence could support. Fixing the other three lanes without fixing this one would not change the primary user complaint.

**Independent Test**: Pick 15 representative hybrid queries from production traffic where the question names an internal entity and uses outside-world framing (news, market, press, perception, sentiment, trend). Run each through the agent twice — once with the lane-selection feature disabled, once enabled. Post-feature, at least 13/15 must result in tool calls spanning both internal KB tools and web tools in the same turn. Quality of the final answer is graded by the existing judge and must not regress.

**Acceptance Scenarios**:

1. **Given** a question that names an internal entity (e.g. "emagine") and uses an outside-world framing (news, market, public sentiment), **When** the user submits it, **Then** the agent's first tool round contains at least one internal KB tool AND at least one web tool, called in parallel.
2. **Given** the same question shape but phrased without any literal "news" / "latest" / "recent" keyword (e.g. *"how is X perceived"*, *"what's being said about X"*, *"has X made headlines"*), **When** the user submits it, **Then** the system still classifies the turn correctly and still fans out both paradigms.
3. **Given** a hybrid question where the agent's first round happens to queue only one paradigm, **When** the verification step runs, **Then** the system inserts a correction checkpoint BEFORE executing the tools, allowing the agent one additional round to queue the missing paradigm, and the total turn still finishes within the existing tool-round budget.

---

### User Story 2 — Self-referential and computation-only turns answer directly without wasting tool calls (Priority: P1)

A user asks the agent to rephrase, simplify, or reflect on its own previous response — *"Can you simplify that?"*, *"What did you mean by X?"*, *"Summarise what you just said"* — or to perform a pure computation whose inputs are already in the conversation (*"convert 100 × 1.21"*). Today the agent's prompt says "default to using tools" and the agent sometimes fires a KB or web retrieval on these turns, wasting a round, inflating latency, and occasionally grounding the next answer on irrelevant sources. The user expects a direct, immediate answer built from the existing conversation context.

**Why this priority**: This is the counterpart failure mode to Story 1 — over-retrieval rather than under-retrieval. It is equally user-visible (longer wait, less relevant answer, sometimes "tool called but no results" rendering), and it is the primary cost driver for conversations where the tail of the turn is just clarification. Fixing it reduces latency AND cost together.

**Independent Test**: Pick 20 representative follow-up / clarification queries from production traffic where the user is explicitly referring to something the agent just said, plus 10 queries that are pure inline computation. Run each through the agent. Post-feature, at least 27/30 must be answered with zero non-utility tool calls (`mermaid_chart`, `date_time`, etc. still count as utilities and are allowed). Answer quality as graded by the judge must not drop.

**Acceptance Scenarios**:

1. **Given** a user message that explicitly references the agent's own prior text ("that", "your answer", "above", "rephrase", "simplify"), **When** the turn begins, **Then** the system classifies the turn as LLM-only and the `<turn_intent>` block advises direct answer; the agent proceeds without retrieval.
2. **Given** a user message that is a pure computation or transformation of conversation-visible inputs, **When** the turn begins, **Then** the system classifies the turn as LLM-only and the agent answers without any knowledge-base or web tool call.
3. **Given** a self-referential follow-up that ALSO contains a new factual question (e.g. *"Rephrase that — and also tell me who manages the Denmark team"*), **When** the turn begins, **Then** the system does NOT classify it as LLM-only — the substantive part overrides self-reference, and retrieval happens.

---

### User Story 3 — Internal-only questions fan out complementary KB paradigms without web contamination (Priority: P2)

A user asks a clearly internal question — *"What's the Java-dev rate in NL?"*, *"Who manages the Denmark team?"*, *"What do our contracts say about IP ownership?"* — with no outside-world framing. Today the agent sometimes pulls in web tools "for completeness," which adds latency, adds noise, and occasionally contaminates citations with irrelevant external sources. The user expects the agent to fan out the right combination of internal KB paradigms (vector / SQL / graph per query shape) and leave web alone.

**Why this priority**: This is an over-retrieval failure mode — less damaging than Story 1 (answer is still correct) but measurable in latency and cost. P2 because it is less frequent and less user-visible than Stories 1 & 2.

**Independent Test**: Pick 20 internal-only queries (covering rate, org-structure, narrative-doc, and mixed-paradigm shapes). Post-feature, at least 17/20 must result in zero web tool calls, and the called internal paradigms must match the query shape (rate → SQL, org → graph, narrative → vector, mixed → multiple in parallel).

**Acceptance Scenarios**:

1. **Given** a query that names an internal entity and asks for an internal-owned fact (rate, org, document content), **When** the turn begins, **Then** the `<turn_intent>` block declares INTERNAL and the agent does not queue web tools.
2. **Given** the same query but posed with light ambiguity (e.g. *"What do we say about rates?"* — "we" implies internal but is indirect), **When** the turn begins, **Then** the system still classifies as INTERNAL using semantic understanding of the deployment's vocabulary, not keyword matching.
3. **Given** an internal query and a tenant whose deployment lacks some internal paradigms (e.g. no graph tool bound), **When** the agent plans, **Then** the verification step does not generate impossible-to-satisfy paradigm requirements, and the agent uses the best-available subset without error.

---

### User Story 4 — Outside-world questions use web tools without pulling irrelevant internal results (Priority: P2)

A user asks a clearly outside-world question with no reference to a deployment entity — *"Weather in Oslo"*, *"Latest EU AI Act rulings"*, *"What's the current EUR/USD rate?"*. Today the agent usually routes these to web tools correctly but occasionally fan-outs into internal KB tools too, which return low-relevance results that clutter the synthesis. The user expects web-only execution with no KB noise.

**Why this priority**: Low-frequency over-retrieval failure mode. The answer is typically correct (web tools dominate the synthesis), but the KB calls are wasted work. P2 because Stories 1 and 2 are higher-impact.

**Independent Test**: Pick 20 outside-world queries with no internal-entity reference. Post-feature, at least 17/20 must result in zero internal KB tool calls.

**Acceptance Scenarios**:

1. **Given** a query with no internal-entity reference and an outside-world framing, **When** the turn begins, **Then** the `<turn_intent>` block declares EXTERNAL and the agent's first tool round contains no internal KB tools.
2. **Given** an outside-world query posed with neutral phrasing (no strong recency or outside markers), **When** the turn begins, **Then** the classifier's semantic judgment of "no internal-entity evidence" drives EXTERNAL correctly without relying on keyword triggers.
3. **Given** the deployment has no web tools bound (an internal-only tenant), **When** the classifier says EXTERNAL, **Then** the verification step automatically downgrades enforcement to advisory, the agent is told honestly that external evidence cannot be produced, and the answer is clearly labelled as not grounded in retrieval — never a fabricated answer masked as grounded.

---

### User Story 5 — Observability surfaces lane decisions so operators can tune them (Priority: P2)

An on-call engineer or product owner investigating a low-quality conversation needs to see, for each turn, what lane the system predicted, what paradigms actually fired, whether the verifier short-circuited, and why. Today none of this is visible — the only signal is the final judge confidence, which cannot distinguish "wrong lane" from "right lane but weak synthesis." The operator expects the full decision trace available in existing tracing with no debug flags needed.

**Why this priority**: Required for safe rollout and for Phase 2 tuning. Without it, the feature ships blind — regressions would be invisible until user complaints land. P2 because it is a prerequisite for confidence in Stories 1–4, not a user-facing improvement on its own.

**Independent Test**: Run the golden-suite regression with observability enabled; every turn that invoked tools must have, in its trace, the predicted lane, the observed paradigms, the verifier action, the classifier confidence, and the evidence lists — all without enabling a debug flag.

**Acceptance Scenarios**:

1. **Given** any substantive turn processed post-feature, **When** the trace is inspected in Phoenix, **Then** the span carries `turn.lane_predicted`, `turn.lane_observed`, `turn.lane_verifier_action`, `turn.classifier_confidence`, `turn.internal_entity_evidence`, `turn.external_signal_evidence`.
2. **Given** a turn where the verifier short-circuited, **When** the trace is inspected, **Then** the reason for the short-circuit (which paradigm was missing) is retrievable from the trace without cross-referencing application logs.
3. **Given** a 30-day window of production traffic, **When** the operator builds a dashboard comparing predicted vs observed lane, **Then** drift rates are computable per lane per tenant without any additional instrumentation work.

---

### Edge Cases

- **Tenant without web tools bound.** Classifier says EXTERNAL or HYBRID. Verifier cannot require a WEB tool to be called because no WEB tool exists. Expected: verifier checks `available_paradigms` derived from `state["tools"]` first and auto-downgrades to advisory-only — no short-circuit, no error, no attempt to fabricate external evidence; the answer explicitly labels the external gap.
- **Classifier times out or returns malformed output.** Expected: existing gate failure-handling path fires, `lane` is `None`, the `<turn_intent>` block is not injected, the agent falls through to today's prose guidance — no user-visible regression vs. pre-feature behaviour.
- **Consecutive HYBRID short-circuits on the same turn (doom loop).** Classifier says HYBRID, agent queues only one paradigm deliberately, verifier short-circuits, agent queues the same thing again. Expected: verifier caps consecutive short-circuits at 1 per turn — the second mismatch is logged (`turn.hybrid_loop_abandoned=True`) and execution proceeds; the agent is trusted to disagree with the classifier once it has been told.
- **Lane leakage into the user-facing answer.** Risk: the agent references the `<turn_intent>` block's content in its final reply ("Since this is a hybrid query…"). Expected: the block ends with an explicit instruction forbidding this; if it does leak, the per-surface eval catches it as a style regression.
- **AKB schema change adds a new internal category overnight.** Prompt cache and metadata cache may be stale for minutes or hours. Expected: queries referencing the new category misclassify as EXTERNAL during the stale window, mitigated by (a) the soft-bias prompt line on UNDETERMINED lane, (b) AKB metadata cache TTL documented to ops.
- **Short follow-up after a multi-turn conversation.** User sends "ok", "that one", "continue with X". Expected: the classifier uses the same 3-turn history window the existing conversational gate already uses; ambiguous short messages default to UNDETERMINED and fall through to the existing prose guidance.
- **Tenant with thin or poorly-named AKB vocabulary.** Classifier has no strong signal for "internal-entity evidence." Expected: classifier tends toward UNDETERMINED; the existing prose prompt handles the turn; feature's benefit shrinks for this tenant but there is no regression.
- **Pure greeting turns.** Classifier must not waste reasoning on lane selection — the existing `conversational` classification path short-circuits to `direct_response` as today; `lane` defaults to LLM_ONLY but is not acted on.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The system MUST assign every substantive turn one of five lane labels — LLM_ONLY, INTERNAL, HYBRID, EXTERNAL, or UNDETERMINED — before the agent performs tool selection, using semantic judgment (not keyword matching).
- **FR-002**: The lane label MUST be computed using the current deployment's live internal vocabulary (KB categories, entity types, table names, graph labels) as CONTEXT given to the classifier — not as a hardcoded keyword match list — so that synonyms, typos, partial references, and indirect mentions are handled.
- **FR-003**: The classifier's internal-vocabulary input MUST be bounded in size to prevent prompt overload — selected by a deterministic policy (deduplicate → rank by usage frequency → cluster near-duplicates → truncate to cap) — with the cap configurable without code changes.
- **FR-004**: On conversational (greeting) turns, the existing classification path MUST remain unchanged; the new lane field defaults to LLM_ONLY and is not acted upon.
- **FR-005**: The system MUST inject a structured `<turn_intent>` block into the agent's system prompt in the dynamic-suffix portion (after the cached static prefix that contains `<tool_policy>` / `<conversational_grounding>` / `<ambiguity_handling>`), positioned at the start of the dynamic content so the agent reads it before the per-request tool guide. The block MUST contain the declared lane, lane confidence, brief reasoning, evidence lists, and a guidance line appropriate to the lane, AND MUST end with an explicit instruction that the block's content MUST NOT be referenced in the agent's final user-facing answer.
- **FR-006**: The `<turn_intent>` block MUST explicitly permit the agent to override the classifier's decision when the agent's own reading disagrees, subject to requiring a one-sentence justification in the final answer when it overrides.
- **FR-007**: The system MUST NOT inject a `<turn_intent>` block when the classifier's output is missing, malformed, or timed out — in those cases the existing prose guidance remains the sole source of lane logic.
- **FR-008**: Before executing any pending tool calls, the system MUST compute the paradigm set (INTERNAL_KB, WEB, UTILITY) of those calls and compare it to the declared lane. The comparison logic MUST live in one place and be purely deterministic (no LLM call).
- **FR-009**: On a HYBRID lane with the pending tool calls missing either INTERNAL_KB or WEB, the system MUST short-circuit — insert a correction reflection checkpoint before executing the pending tools, grant the agent one recovery tool round from the existing budget, and log `turn.lane_verifier_action=short_circuit`.
- **FR-010**: Consecutive HYBRID short-circuits within a single turn MUST be capped at 1; on the second mismatch the verifier MUST pass-through, log `turn.hybrid_loop_abandoned=True`, and allow the agent's choice to stand.
- **FR-011**: When the lane calls for a paradigm that is not available in the current turn's bound tool set (`available_paradigms` derived from `state["tools"]`), the verifier MUST auto-downgrade to advisory-only for that turn — never generate a requirement that cannot be satisfied.
- **FR-012**: On LLM_ONLY / INTERNAL / EXTERNAL mismatches, the verifier MUST NOT short-circuit; it MUST emit an advisory reflection message that the agent can act on or override, and log `turn.lane_verifier_action=advisory_<reason>`.
- **FR-013**: When the declared lane is UNDETERMINED, the verifier MUST pass-through silently without advisory — the agent falls back to the existing prose guidance.
- **FR-014**: Every tool registered with the system MUST declare a paradigm — INTERNAL_KB, WEB, or UTILITY — derivable from existing category metadata; the system MUST fail to start rather than ship with an un-categorised tool.
- **FR-015**: The system MUST emit, for every substantive turn, the following observability attributes on the existing trace span, with no additional debug flag required: `turn.lane_predicted`, `turn.lane_observed` (derived from actually-called paradigms), `turn.lane_verifier_action`, `turn.classifier_confidence`, `turn.internal_entity_evidence`, `turn.external_signal_evidence`, `turn.hybrid_recovery_failed` when applicable.
- **FR-016**: The entire feature MUST be controllable by a single operational flag with at least four states: `disabled` (today's behaviour), `shadow` (classify + log, do not inject, do not enforce), `guided` (inject `<turn_intent>` but verifier advisory-only for all lanes including HYBRID), `enforced` (HYBRID short-circuit active). The flag MUST follow the existing configuration convention — YAML default in `configs/infra.yaml` with env-var override via the `__` delimiter pattern; per-AKB-instance differentiation is already provided by the existing instance-metadata keying and does NOT require a new per-tenant config surface.
- **FR-017**: An evaluation harness MUST exist that grades lane correctness per turn against a curated labelled dataset, scored at the paradigm level (not the specific-tool level), slicing by category (self-reference, pure-computation, internal-factual, internal-narrative, hybrid-recency, hybrid-market, external-news, external-weather, ambiguous-entity, control-signal).
- **FR-018**: The curated labelled dataset MUST contain at least 150 items, of which at least 60% MUST be drawn (anonymised) from real production traces, and each item MUST carry at least two independent author labels with a disagreement-resolution path documented.
- **FR-019**: Before the lane extension is activated in any enforcement state, a per-surface eval on the existing `conversational_gate` surface MUST show no regression versus the pre-feature baseline — the feature MUST NOT degrade the gate's existing classification accuracy as a side-effect of the prompt extension.

### Key Entities

- **Turn Lane**: One of LLM_ONLY, INTERNAL, HYBRID, EXTERNAL, UNDETERMINED. The system's explicit commitment, per turn, about which broad paradigm of evidence the answer should draw on. Carries a confidence score and two evidence lists (internal-entity evidence, external-signal evidence) plus a brief human-readable reasoning string.
- **Tool Paradigm**: One of INTERNAL_KB (KB vector, KB SQL, KB graph, personal RAG), WEB (perplexity, tavily, web_research), UTILITY (mermaid, date_time, currency_converter, summarize, request_clarification, analyze_and_plan, and similar non-retrieval helpers). Every registered tool has exactly one paradigm.
- **Verifier Decision**: The deterministic outcome of comparing pending tool calls' paradigms to the declared lane. One of: `pass`, `advisory_<reason>`, `short_circuit`, `advisory_downgraded_no_paradigm_available`.
- **Lane Evaluation Item**: A single labelled entry in the tool-lane eval dataset, consisting of a user query, expected lane, expected paradigm set(s), forbidden paradigms, a category tag, a rationale, and author-attribution metadata.
- **Operational Flag**: A per-tenant setting controlling the feature's activation state (disabled / shadow / guided / enforced). Enables graduated rollout and per-tenant roll-back without a redeploy.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: On the tool-lane eval dataset, classifier accuracy at the lane level is ≥0.9 on LLM_ONLY, INTERNAL, EXTERNAL categories, and ≥0.8 on HYBRID, measured before the feature ships in enforced mode.
- **SC-002**: On hybrid queries in a 48-hour production shadow window, paradigm coverage — the proportion of HYBRID-classified turns whose end-to-end tool calls span both INTERNAL_KB and WEB — rises by at least 30 percentage points relative to the pre-feature baseline.
- **SC-003**: On LLM_ONLY queries in the same shadow window, the proportion of turns invoking a non-utility tool drops by at least 40 percent relative to the baseline.
- **SC-004**: The forbidden-paradigm rate — INTERNAL queries invoking WEB, EXTERNAL queries invoking INTERNAL_KB, LLM_ONLY queries invoking non-utility tools — is ≤5% across all lanes in steady-state enforced mode.
- **SC-005**: The verifier `short_circuit` trigger rate in enforced mode is ≤10% of substantive turns in steady state; trigger rates persistently above that threshold trigger classifier-prompt tuning, not config changes.
- **SC-006**: The `turn.hybrid_recovery_failed=True` rate is ≤3% of HYBRID short-circuits in steady state; above that threshold, the recovery-round message is considered a prompt-tuning failure.
- **SC-007**: UNDETERMINED classification rate on substantive turns is ≤15% after prompt tuning completes; persistently higher triggers a pivot to the Plan-B alternative mechanism before further rollout.
- **SC-008**: End-to-end judge confidence distribution does not drop on any lane post-feature — specifically, the proportion of substantive turns with `execution.confidence=low` must not rise by more than 1 percentage point compared to the pre-feature baseline.
- **SC-009**: p95 turn latency on LLM_ONLY-classified turns drops by ≥20% post-feature (fewer wasted tool calls). p95 latency on all other lanes does not regress by more than 5%.
- **SC-010**: The feature's per-surface eval `conversational_gate` accuracy does not drop by more than 1 percentage point relative to the pre-feature baseline — the extended prompt MUST NOT degrade the gate's existing conversational/substantive split as a side-effect.

## Assumptions

- The AKB instance-metadata store exposes enough semantic signal (categories, graph labels, SQL table names, vector categories) for a small-model classifier to make a useful internal-vs-external judgment. Where the metadata is poorly named or sparse, the feature's benefit shrinks but does not harm the baseline.
- A lightweight structured-output LLM (the existing `gate_model`) is sufficient for semantic lane classification on routine queries; the long-tail Plan-B (agent-side `declare_intent` via the stronger `agent_model`) is reserved for a later phase if classifier accuracy plateaus below targets.
- The existing tool-round budget (`MAX_TOOL_ITERATIONS`, currently 3) is sufficient to absorb one HYBRID recovery round without starving the agent's primary retrieval work. The feature does not request budget changes.
- Every existing registered tool has or can be given a single unambiguous paradigm mapping (INTERNAL_KB, WEB, UTILITY). Tools that genuinely span paradigms must be split or reclassified as part of this feature's implementation, not accommodated with multi-paradigm membership.
- Production Phoenix traces retain sufficient paradigm-observable signal (tool-name ↔ paradigm lookup) to derive `turn.lane_observed` without a separate labelling pass.
- A pre-implementation validation gate precedes this spec: 100 real production traces from the last 30 days with low user satisfaction or low judge confidence are categorised by failure mode, and at least ~40% of those failures are confirmed to be tool-lane-selection failures (as opposed to within-paradigm tool confusion, grounding failures, or upstream data issues). If the gate's distribution shows this feature targets the wrong bottleneck, implementation is deferred in favour of a re-scoped effort.
- Per-tenant flag scoping is available or can be added to the existing settings/config surface without new infrastructure.
- Labelled dataset curation with ≥60% real-trace provenance and at least two independent author labels per item is achievable within the implementation timeline; items lacking that provenance are rejected from the eval set rather than shipped weakly-labelled.
- The existing judge and golden-suite regression pipelines continue to operate unchanged and provide the trustworthy signals used in SC-008 and the regression acceptance gate.

## Clarifications

Decisions recorded during the clarify pass on 2026-04-20. Each entry answers a question that would otherwise be resolved implicitly during planning, so the plan can proceed without backtracking.

### Session 2026-04-20

- **C-001 — Multi-tenant scoping is not part of this service's design.** The codebase is single-process-per-deployment; `configs/infra.yaml` + env-var overrides are the only configuration surface. `InstanceMetadataStore` differentiates by AKB `base_url` (multi-instance, not multi-tenant). The operational flag (FR-016) therefore ships global-only and follows the existing config convention — adding a per-tenant surface is out of scope and would constitute a separate infrastructure feature.

- **C-002 — Vocabulary cap is fixed at 80 tokens in the spec, configurable via env var.** The cap lives at `GRAPH__TURN_INTENT__VOCABULARY_TOKEN_CAP` (default 80, derived from the plan's prompt-length analysis). Deployments with unusually large AKBs can raise it at startup without code change (per FR-003). If a real deployment needs >150, treat that as evidence the selection policy needs improvement before the cap is raised.

- **C-003 — "Two independent authors" means two different human engineers.** Using an LLM judge as the second opinion is circular when the same class of model is expected to have emitted the judged decision in production; it cannot audit itself for this purpose. If author bandwidth is insufficient, reduce dataset size rather than relax the rigour — a smaller dataset with reliable labels outperforms a larger one with self-referential labels.

- **C-004 — Recovery-round message is prompt-tuned, not tool-enumerated.** The short-circuit message uses the approved plan's phrasing — *"You MUST include at least one {missing paradigm} tool unless you can explicitly justify why the perspective is unnecessary"* — and intentionally does NOT name specific tools (e.g. "consider perplexity_search / web_research"). Enumerating tools ties the message to current inventory and breaks when new tools are added or existing ones removed; the paradigm name is stable vocabulary.

- **C-005 — The pre-implementation gate's 40% threshold stands.** 40% of recent low-quality traces being tool-lane-selection failures is a plurality, sufficient to justify implementation. Higher thresholds (50%, 60%) risk either under-counting (category boundaries are fuzzy) or over-demanding. Lower thresholds (20-30%) risk optimising for a non-dominant failure mode. If the real distribution lands between 30-40%, ship Phase 1a (shadow) only and revisit the threshold after shadow data accumulates.

- **C-006 — `turn.lane_observed` is the union of paradigms called across all tool rounds in the turn, excluding UTILITY.** First-round-only loses the paradigm fix after a HYBRID recovery round; last-round-only biases toward the agent's final commitment; union captures cumulative intent and aligns with how the judge sees the evidence. UTILITY is excluded from the observation because utilities (mermaid, date_time, currency_converter) are not evidence sources and their presence should not shift the observed lane.

- **C-007 — Plan-B activation condition is a two-week classifier underperformance on HYBRID specifically.** Plan-B (the `declare_intent` alternative using the stronger agent_model) is triggered when classifier accuracy on the HYBRID category of the tool_lane eval stays at or below 0.80 for two consecutive weeks of shadow-or-guided-mode runs, AND prompt-tuning passes during that window have not closed the gap. HYBRID is chosen because it is both the most damaging failure mode and the hardest to classify — the clean three lanes are expected to exceed 0.85 routinely.
