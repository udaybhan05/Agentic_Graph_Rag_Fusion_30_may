# Contract: Verifier Behaviour

**Spec**: [../spec.md](../spec.md) | **Data model**: [../data-model.md](../data-model.md) | **Date**: 2026-04-20

Defines the deterministic paradigm-verification logic that runs at `tool_node` before each batch of tool calls executes. The verifier has no LLM dependency — it is a pure function of the declared lane, the pending tool-call paradigms, the available (bound) paradigms, and the turn's short-circuit counter.

---

## Entry point

Invoked from inside `tool_node`'s `_tool_node_fn` (see [src/retrieval_agent/graph/nodes/tool_node.py](../../../../src/retrieval_agent/graph/nodes/tool_node.py)) after the agent has produced an `AIMessage` with `tool_calls` but before LangGraph's `ToolNode.ainvoke` executes those calls.

```python
decision = _verify_lane_alignment(
    pending_calls=last_ai_message.tool_calls,
    turn_intent=state.get("turn_intent"),
    available_tools=state.get("tools", []),
    tool_output_metas=state.get("tool_output_metas", []),
    short_circuit_count_this_turn=_count_short_circuits_this_turn(state),
)
```

Returns a `VerifierDecision` (see data-model.md). The caller then branches on `decision.action`.

---

## Paradigm derivation

For each pending tool call, look up the tool's `paradigm` via the registry:

```python
paradigm = get_tool_registry().get(call.name).paradigm  # INTERNAL_KB | WEB | UTILITY
```

Unknown or unmapped tool names raise at startup (FR-014) — the registry fails to load. At runtime the verifier treats a lookup miss as an unrecoverable error and logs loudly; the call is passed through to execution (no enforcement) rather than crashing the turn.

`pending_paradigms = {paradigm(c) for c in pending_calls} - {UTILITY}`

UTILITY is always excluded from the comparison: calling `date_time` on a weather query is legal, and so is `currency_converter` inside a HYBRID turn about exchange-rate news.

`available_paradigms = {paradigm(t) for t in available_tools if t is non-utility}` — derived from the request-time bound tool list (`state["tools"]`).

---

## Decision matrix

The decision table is the single source of truth. Each row is applied in order; the first match wins.

| # | Precondition | `action` | `reason` | Emits SystemMessage? | Executes pending calls? |
|---|---|---|---|---|---|
| 1 | `turn_intent is None` OR `turn_intent.lane == "UNDETERMINED"` | `pass` | `no_classification` | No | Yes |
| 2 | `turn_intent.lane_confidence < short_circuit_confidence_floor` AND `turn_intent.lane == "HYBRID"` AND mismatch would otherwise trigger rule 6 | `advisory` | `advisory_low_confidence_hybrid` | Yes (soft) | Yes |
| 3 | `required_paradigms ⊄ available_paradigms` (some required paradigm not bound) | `advisory_downgraded` | `downgraded_paradigm_not_bound` | Yes (soft, labels gap) | Yes |
| 4 | `short_circuit_count_this_turn >= 1` AND would otherwise trigger rule 6 | `pass` | `hybrid_loop_abandoned` | No (sets `hybrid_recovery_failed=True` span attribute) | Yes |
| 5 | `turn_intent.lane == "LLM_ONLY"` AND `pending_paradigms is non-empty` | `advisory` | `advisory_llm_only_violated` | Yes (soft) | Yes |
| 6 | `turn_intent.lane == "HYBRID"` AND `pending_paradigms is a strict subset of {INTERNAL_KB, WEB}` (exactly one of the two) | `short_circuit` | `short_circuit_hybrid_missing_{internal_kb_or_web}` | Yes (corrective, strong) | **No** |
| 7 | `turn_intent.lane == "INTERNAL"` AND `WEB ∈ pending_paradigms` AND `INTERNAL_KB ∉ pending_paradigms` | `advisory` | `advisory_internal_web_only` | Yes (soft) | Yes |
| 8 | `turn_intent.lane == "EXTERNAL"` AND `INTERNAL_KB ∈ pending_paradigms` | `advisory` | `advisory_external_with_internal` | Yes (soft) | Yes |
| 9 | Any other case | `pass` | `match` | No | Yes |

### Ordering rationale

- Rule 1 guards the no-classification path; never enforce without a lane.
- Rule 2 and 3 are low-confidence / missing-paradigm short-circuits that BOTH must precede rule 6; they override HYBRID short-circuit.
- Rule 4 enforces the FR-010 doom-loop cap before any new short-circuit fires.
- Rule 5 is the LLM_ONLY advisory; ordered before lane-specific rules so LLM_ONLY mismatches are always advisory.
- Rule 6 is the only short-circuit path.
- Rules 7 and 8 are INTERNAL / EXTERNAL advisories.

---

## SystemMessage shapes

Where the matrix column says "Emits SystemMessage", the verifier inserts a `SystemMessage(name="system_verifier", content=...)` into the message stream in the same style as the existing reflect-checkpoint output ([src/retrieval_agent/graph/nodes/reflect.py](../../../../src/retrieval_agent/graph/nodes/reflect.py)).

### Soft advisory (rules 2, 3, 5, 7, 8)

```text
[VERIFIER — advisory]

The turn-intent classifier labelled this turn {lane} (confidence {conf:.2f}).
Your queued tools span paradigms {pending}, which {mismatch-description}.

You may proceed, OR adjust your tool selection if your own reading of the
turn disagrees with the classifier. Include a one-sentence justification
in your final answer if you override.

This is an advisory; it does not block your next action.
```

### Corrective short-circuit (rule 6)

```text
[VERIFIER — correction required before execution]

Declared lane: HYBRID ({conf:.2f}).
You queued: {pending} (paradigm: {present_paradigm}).
Missing: {missing_paradigm}.

HYBRID turns expect evidence from BOTH an internal KB tool AND a web tool
in the same round, because the question names an internal entity and asks
about outside-world facts about it.

You MUST include at least one {missing_paradigm} tool in your next turn
unless you can explicitly justify why the {missing_paradigm} perspective
is unnecessary for this specific query. If you skip, state the justification
in your final answer.

Evidence from the classifier:
- internal entities seen: {internal_entity_evidence}
- external signals seen: {external_signal_evidence}

Your queued tools were NOT executed this round. This is round
{short_circuit_count + 1} of at most 1 correction.
```

### Downgraded advisory (rule 3)

```text
[VERIFIER — downgraded to advisory]

The turn-intent classifier labelled this turn {lane} (confidence {conf:.2f}),
which would normally require evidence from {required_paradigms}. However,
{missing_paradigm} tools are not bound in this request, so the required
fan-out is not possible.

Proceed with the tools you have. If your final answer would benefit from
{missing_paradigm} evidence that you cannot produce, say so explicitly
and label the gap rather than fabricating.
```

The messages deliberately mirror the structure the agent already consumes from reflect checkpoints, so no new prompt guidance is needed on the agent's side.

---

## Non-contracts (implementation detail)

- Exact wording of the SystemMessage templates is not contractual — it may be tuned during Phase 1b guided-mode to improve agent compliance, measured by the `turn.hybrid_recovery_failed` rate.
- The precise count / encoding of `short_circuit_count_this_turn` in state is implementation-internal. It is derived each turn by scanning `messages` for prior `system_verifier` messages with `short_circuit` action; no dedicated state field is introduced.
- Logging format and structured-log field names are not contractual; the Phoenix span attributes (see `observability-attributes.md`) are the durable interface.

---

## Test contract

Unit tests at `tests/unit/test_tool_node_verifier.py` MUST cover:

1. **Full lane × paradigm matrix** — one test per row of the decision table above with a hand-crafted `AIMessage.tool_calls` payload; assert the returned `VerifierDecision.action` and `reason`.
2. **UTILITY exclusion** — a HYBRID turn with pending calls `{INTERNAL_KB, UTILITY}` must short-circuit (UTILITY doesn't satisfy the WEB requirement); a HYBRID turn with `{INTERNAL_KB, WEB, UTILITY}` must pass.
3. **Doom-loop cap** — two consecutive HYBRID mismatches in the same turn; assert the second is `pass` with `reason="hybrid_loop_abandoned"` and `hybrid_recovery_failed` is set on state.
4. **Auto-downgrade** — HYBRID declared but `available_tools` has no WEB tool; assert `action="advisory_downgraded"` regardless of pending paradigms.
5. **Confidence floor** — HYBRID mismatch at `lane_confidence=0.65` (below default 0.7); assert `action="advisory"` not `short_circuit`.
6. **No-classification pass-through** — `turn_intent=None` with arbitrary pending calls; assert `action="pass"`.
7. **SystemMessage shape** — assert the emitted SystemMessage content contains the classifier confidence, the missing paradigm, and the evidence lists; does not contain literal `<turn_intent>` tokens (trust boundary).
8. **Execution semantics** — `action="short_circuit"` MUST cause the caller to skip `ToolNode.ainvoke` for the pending batch; all other actions MUST allow execution.

Integration test under `tests/integration/` (new file `test_hybrid_short_circuit_recovery.py`; the repo has no pre-existing end-to-end retrieval-graph test to extend) MUST cover at least one full-turn HYBRID short-circuit → recovery round → success flow using a mocked LLM response pair for determinism.
