# Phase 1 Data Model: Tool Lane Selection & Verification

**Spec**: [spec.md](spec.md) | **Plan**: [plan.md](plan.md) | **Date**: 2026-04-20

This document defines the entities introduced or extended by this feature and the validation rules that govern them. It is deliberately implementation-light — field names, types, and invariants only; actual Python definitions live in the code once the `/speckit-implement` phase runs.

---

## Entity: TurnLane

The system's explicit commitment about which broad paradigm of evidence a turn's answer should draw on.

### Fields

| Field | Type | Notes |
|---|---|---|
| `lane` | `Literal["LLM_ONLY", "INTERNAL", "HYBRID", "EXTERNAL", "UNDETERMINED"]` | Exactly one value per turn |
| `lane_confidence` | `float` in `[0.0, 1.0]` | Classifier-reported self-assessment |
| `reasoning` | `str`, ≤280 chars | Short human-readable rationale emitted into trace attribute and `<turn_intent>` block |
| `internal_entity_evidence` | `list[str]` | Concrete tokens from the user message or last-3-turn history that triggered an internal match; empty list means "no internal evidence seen" |
| `external_signal_evidence` | `list[str]` | Concrete tokens that triggered an outside-world signal |
| `user_owned_info_missing` | `bool` | Flag used by the existing `request_clarification` path; set by the same classifier |

### Invariants

1. If `lane == "LLM_ONLY"`, `internal_entity_evidence` and `external_signal_evidence` SHOULD both be empty. The classifier may emit non-empty evidence with LLM_ONLY only when the query is a self-referential follow-up that *mentions* entities from prior turns — in that case the evidence list documents what was seen, but the lane commits to direct-answer.
2. If `lane == "INTERNAL"`, `internal_entity_evidence` MUST be non-empty. The classifier SHOULD NOT emit INTERNAL without evidence; if it does, the verifier treats the classification as UNDETERMINED and logs `turn.classifier_evidence_mismatch=True`.
3. If `lane == "HYBRID"`, both evidence lists MUST be non-empty. Same UNDETERMINED-fallback invariant as INTERNAL on violation.
4. If `lane == "EXTERNAL"`, `external_signal_evidence` MUST be non-empty AND `internal_entity_evidence` MUST be empty or only contain weak/generic terms the classifier itself flagged as "not a KB-specific reference." The classifier's prompt is responsible for this discrimination.
5. `lane_confidence` is a classifier self-report, not a calibrated probability. The verifier threshold (C-005 → 0.7 default) is the operational knob; rollout criteria tune this from observed `turn.lane_verifier_action` distributions, not from confidence itself.
6. `reasoning` MUST NOT contain any marker that would alter the agent's behaviour if echoed (e.g. no `<tool_call>` tokens, no `</turn_intent>` closers). Trust-boundary rule.

### Persistence

TurnLane is carried on `RetrievalState.turn_intent` for the duration of a turn. It is not written to the checkpointer's persistent store beyond what the existing `RetrievalState` reducer captures. Phoenix span attributes are the durable record.

---

## Entity: ToolParadigm

A coarse categorisation of registered tools. Every tool has exactly one paradigm.

### Values

- `INTERNAL_KB` — retrieval from deployment-owned sources: vector search, SQL search, graph search, personal RAG, domain-specific retrieval tools
- `WEB` — retrieval from outside-world sources: perplexity family, tavily family, web_research, web_map
- `UTILITY` — non-evidence helpers: mermaid_chart, date_time, currency_converter, summarize, request_clarification, analyze_and_plan, think

### Validation

Every tool registered via `get_tool_registry()` MUST have `paradigm: ToolParadigm` resolvable from its `ToolMetadata`. Startup MUST fail if any enabled tool is missing a paradigm — an unmapped tool would silently break the verifier. A CI test enforces this by iterating the registry post-load and asserting the property.

### Mapping rule

Derive paradigm from the existing `ToolCategory` field in [src/retrieval_agent/tools/registry/models.py](../../src/retrieval_agent/tools/registry/models.py). The enum today has exactly four values, mapping directly onto three paradigms:

| ToolCategory | Paradigm |
|---|---|
| RETRIEVAL | INTERNAL_KB |
| PERSONAL | INTERNAL_KB |
| WEB_SEARCH | WEB |
| UTILITY | UTILITY |

The mapping is declared once as a dict constant; adding a new category requires updating the map AND the CI-enforcing paradigm-registration test (T006). Note that within-category distinctions (vector vs. SQL vs. graph retrieval, all currently living under `RETRIEVAL`) are NOT part of this feature — the lane model is deliberately coarse, and within-paradigm tool selection is Phase 2 territory.

---

## Entity: VerifierDecision

The deterministic outcome of comparing pending tool calls to the declared lane.

### Fields

| Field | Type | Notes |
|---|---|---|
| `action` | `Literal["pass", "advisory", "short_circuit", "advisory_downgraded"]` | See behaviour matrix in `contracts/verifier-behaviour.md` |
| `reason` | `str` | Machine-readable reason suffix, e.g. `"advisory_llm_only_violated"`, `"short_circuit_hybrid_missing_web"`, `"downgraded_paradigm_not_bound"` |
| `pending_paradigms` | `set[ToolParadigm]` | The paradigms present in the pending tool calls |
| `required_paradigms` | `set[ToolParadigm]` | The paradigms the declared lane expects; empty for LLM_ONLY / UNDETERMINED |
| `available_paradigms` | `set[ToolParadigm]` | Paradigms of tools actually bound in this turn (derived from `state["tools"]`) |
| `short_circuit_count_this_turn` | `int` | For FR-010 doom-loop cap; incremented per turn, reset on each new user message |

### Invariants

1. `action == "short_circuit"` only when `lane == "HYBRID"` AND pending paradigms are a strict subset of required AND required is in available AND `short_circuit_count_this_turn == 0`.
2. `action == "advisory_downgraded"` whenever required paradigms are not fully covered by available paradigms — e.g. HYBRID declared but tenant has no WEB tools bound. This overrides any other action.
3. `pending_paradigms` excludes UTILITY when computing mismatches; utilities are legal on any lane (date_time on an EXTERNAL weather query is fine).
4. `short_circuit_count_this_turn` is scoped to the current turn, not the whole conversation.

### Not persisted

VerifierDecision is transient — constructed per verifier invocation. Its effects persist via the reflect `SystemMessage` it may emit and the Phoenix span attributes it records.

---

## Entity: LaneEvalItem

A single labelled entry in the tool-lane evaluation dataset (FR-017, FR-018).

### Fields

| Field | Type | Notes |
|---|---|---|
| `id` | `str`, pattern `lane_NNN` | Stable identifier |
| `query` | `str` | The user-facing text |
| `conversation_history` | `list[Message] \| None` | Optional preceding turns for follow-up-shaped tests |
| `expected_lane` | `Literal[LaneLabel]` | Ground-truth lane |
| `expected_paradigms_any_of` | `list[set[ToolParadigm]]` | At least one of these paradigm sets counts as correct; `[[]]` means "no tools expected" |
| `forbidden_paradigms` | `set[ToolParadigm]` | Paradigms whose presence is a violation |
| `category` | `str` | Slice label: `self_reference`, `pure_computation`, `internal_factual`, `internal_narrative`, `hybrid_recency`, `hybrid_market`, `hybrid_press`, `external_news`, `external_weather`, `ambiguous_entity`, `control_signal` |
| `rationale` | `str` | Why the label is correct |
| `authors` | `list[str]`, length ≥2 | Email or handle of each labeller |
| `source` | `Literal["production_trace", "synthetic"]` | Provenance |
| `trace_id` | `str \| None` | Phoenix trace ID if `source == "production_trace"`; null otherwise |

### Invariants

1. At least 60% of items MUST have `source == "production_trace"` (FR-018).
2. Every item MUST have `len(authors) >= 2`; disagreements before this state MUST be resolved by a third reviewer (recorded in the commit adding the item).
3. `expected_paradigms_any_of` MUST cover all acceptable paradigm sets; if a query could legitimately be answered with either `{INTERNAL_KB}` or `{INTERNAL_KB, UTILITY}`, both appear in the list.
4. If `expected_lane == "LLM_ONLY"`, `expected_paradigms_any_of == [[]]` AND `forbidden_paradigms == {INTERNAL_KB, WEB}`.
5. If `expected_lane == "HYBRID"`, every set in `expected_paradigms_any_of` MUST contain both INTERNAL_KB and WEB.

### Storage

YAML file `tests/golden/datasets/tool_lane.yaml`. Top-level key `cases:` matches the convention used by sibling per-surface datasets (`gate_golden.yaml`, `judge_golden.yaml`, `conversational_grounding.yaml`, `diverse_query_coverage.yaml`) so the existing `_load_dataset` helper in `scripts/run_per_surface_eval.py` parses it without modification.

---

## Entity: OperationalFlag

The feature's four-state rollout flag.

### Values

- `disabled` — today's behaviour; gate does not classify lane, `<turn_intent>` block not injected, verifier does not fire. Default.
- `shadow` — gate classifies lane and emits span attributes; `<turn_intent>` NOT injected; verifier does not fire. Measures classifier accuracy against observed paradigms with no user-visible effect.
- `guided` — `<turn_intent>` block injected into agent prompt; verifier runs in advisory-only for all lanes including HYBRID (logs `would_short_circuit` but does not actually short-circuit).
- `enforced` — full behaviour: `<turn_intent>` injected, HYBRID short-circuit active.

### Config shape

```yaml
# configs/infra.yaml excerpt
graph:
  turn_intent:
    flag_state: disabled  # disabled | shadow | guided | enforced
    vocabulary_token_cap: 80
    short_circuit_confidence_floor: 0.7
```

Env-var overrides follow the existing convention:

- `GRAPH__TURN_INTENT__FLAG_STATE=enforced`
- `GRAPH__TURN_INTENT__VOCABULARY_TOKEN_CAP=120`
- `GRAPH__TURN_INTENT__SHORT_CIRCUIT_CONFIDENCE_FLOOR=0.75`

### Invariants

1. An unknown or malformed value for `flag_state` MUST log a loud warning at startup and fall back to `disabled`. Never fail-open to `enforced`.
2. `vocabulary_token_cap` MUST be ≥ 16 and ≤ 400. Values outside this range fail startup validation.
3. `short_circuit_confidence_floor` MUST be in `[0.0, 1.0]`. Default 0.7 per C-005-style judgment; tuned from live data, not in isolation.

---

## Extensions to existing entities

### RetrievalState

Adds one field:

```python
turn_intent: TurnIntent | None
```

Where `TurnIntent` is the TypedDict mirror of `TurnLane`'s fields. `None` when classifier did not run (flag `disabled`), timed out, or emitted malformed output — the agent then falls through to existing prose.

### ExecutionMeta

Adds:

```python
lane_predicted: str | None
lane_observed: str | None
lane_verifier_action: str | None
classifier_confidence: float | None
hybrid_recovery_failed: bool
```

These mirror the Phoenix span attributes and are returned to clients that inspect `ExecutionMeta` (Glass Box, dashboard analytics).

### ConversationalGateResult

Extended in place (not wrapped). See `contracts/classifier-output-schema.md` for the full field list and Pydantic invariants.

### ToolMetadata

Adds a computed `paradigm` property derived from `category` via the R-005 mapping table.

---

## State transitions

```text
Turn starts
  │
  ▼
conversational_gate runs
  │
  ├── classification=conversational ─► direct_response ─► finalize ─► end
  │
  └── classification=substantive ─► state.turn_intent = {lane, confidence, ...}
        │
        ▼
      agent ─► emits tool_calls ─► tool_node:
                                    verifier runs
                                     │
                                     ├── pass ──► execute ──► reflect ──► agent (next iter or finalize)
                                     │
                                     ├── advisory ──► execute (with SystemMessage) ──► reflect ──► agent
                                     │
                                     ├── short_circuit ──► SKIP execute, emit reflect ──► agent (recovery round)
                                     │                                                      │
                                     │                                                      └── next round: verifier tolerates
                                     │                                                          (short_circuit_count_this_turn=1)
                                     │
                                     └── advisory_downgraded ──► execute (no enforcement) ──► reflect ──► agent
```

The transition diagram matches today's graph for the gate / agent / tool_node / reflect sequence at [retrieval_graph.py:87-202](../../../src/retrieval_agent/graph/retrieval_graph.py#L87-L202). Only the `tool_node` interior changes.
