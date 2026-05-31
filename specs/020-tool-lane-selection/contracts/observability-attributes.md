# Contract: Observability Attributes

**Spec**: [../spec.md](../spec.md) | **Data model**: [../data-model.md](../data-model.md) | **Date**: 2026-04-20

Defines the Phoenix span attributes this feature emits. These are the durable interface for Story 5 (operator / tuning visibility) and the signal surface for the rollout-gate acceptance checks in `plan.md` R-006.

---

## Emission point

All attributes are emitted from [src/retrieval_agent/graph/nodes/finalize.py](../../../../src/retrieval_agent/graph/nodes/finalize.py) onto the finalize-node span, using the existing `add_node_attributes()` helper. The gate node may additionally emit the classifier-input side (reasoning, confidence, evidence) onto its own span for per-node diagnostics; finalize is the turn-level roll-up that downstream dashboards read.

Emission occurs regardless of flag state EXCEPT `disabled`:

| Flag state | Emits these attributes? |
|---|---|
| disabled | No — feature off, nothing emitted |
| shadow | Yes — full set; allows A/B analysis without user-visible effect |
| guided | Yes |
| enforced | Yes |

---

## Attribute catalogue

Attribute names use the existing dotted-prefix convention. All attributes are span-level (per turn), not event-level.

| Name | Type | Emitted when | Semantics |
|---|---|---|---|
| `turn.lane_predicted` | string | `turn_intent is not None` | One of the five lane labels; the classifier's output |
| `turn.lane_observed` | string | always (on substantive turns) | Derived from the union of paradigms called across all tool rounds in this turn, excluding UTILITY (per C-006); value drawn from an extension of `intent_type` logic in [finalize.py:187-218](../../../../src/retrieval_agent/graph/nodes/finalize.py#L187-L218) |
| `turn.lane_verifier_action` | string | any verifier invocation | One of `pass` / `advisory_<reason>` / `short_circuit_<reason>` / `advisory_downgraded_<reason>` |
| `turn.classifier_confidence` | float | `turn_intent is not None` | `turn_intent.lane_confidence` |
| `turn.internal_entity_evidence` | string[] | `turn_intent is not None` | Up to 6 strings; empty list is valid |
| `turn.external_signal_evidence` | string[] | `turn_intent is not None` | Same |
| `turn.hybrid_recovery_failed` | bool | classifier emitted HYBRID AND a short-circuit fired | True when the recovery round still shipped a single-paradigm tool-call batch (rule-4 abandon path) |
| `turn.classifier_evidence_mismatch` | bool | classifier emitted an invariant-violating combination (R-001 on data-model.md) | True means the gate's structured output passed Instructor but failed the evidence invariants |
| `turn.flag_state` | string | always (on substantive turns) | `disabled` / `shadow` / `guided` / `enforced` — records the state under which this turn was processed |
| `turn.vocabulary_token_count` | int | `turn_intent is not None` | Number of tokens in `{akb_vocabulary}` for this turn's classifier call; enables detecting cap truncation pressure |

### Naming conventions

- Dotted prefix `turn.*` distinguishes feature-specific attributes from the broader `execution.*` attributes already emitted.
- All reasons are snake_case matching the enumerations in `contracts/verifier-behaviour.md`. No free-form strings.
- All boolean attributes default to missing when not applicable; presence implies True or explicit False.

---

## Derivation: `turn.lane_observed`

Implemented as a small extension to the existing `_derive_intent` function at [finalize.py:187-218](../../../../src/retrieval_agent/graph/nodes/finalize.py#L187-L218):

```python
def _derive_lane_observed(tool_output_metas: list[dict]) -> str:
    paradigms = {
        meta["paradigm"] for meta in tool_output_metas
        if meta.get("paradigm") and meta["paradigm"] != "UTILITY"
    }
    if paradigms == set():
        return "LLM_ONLY"
    if paradigms == {"INTERNAL_KB"}:
        return "INTERNAL"
    if paradigms == {"WEB"}:
        return "EXTERNAL"
    if paradigms == {"INTERNAL_KB", "WEB"}:
        return "HYBRID"
    return "UNDETERMINED"  # unexpected combination; should not occur given paradigm invariants
```

The UTILITY exclusion matches the verifier's paradigm derivation, so observed and predicted use the same vocabulary.

---

## Dashboard contract

Operators querying Phoenix build dashboards using the following shapes. These are not code; they are the analytical surface the attributes above enable.

### Paradigm coverage by lane

```text
COUNT(*) WHERE turn.lane_predicted = 'HYBRID'
GROUPED BY turn.lane_observed
```

Expected post-feature: ≥85% of HYBRID-predicted turns have `lane_observed = 'HYBRID'` (SC-002).

### Verifier-action distribution

```text
COUNT(*) WHERE turn.flag_state = 'enforced'
GROUPED BY turn.lane_verifier_action
```

Expected steady state: `short_circuit_*` ≤ 10% (SC-005), `advisory_downgraded_*` ≤ 5%, `pass` dominant.

### Drift detector

```text
COUNT(*) WHERE turn.lane_predicted != turn.lane_observed
GROUPED BY (turn.lane_predicted, turn.lane_observed)
```

Any pair with >5% of its predicted-volume is a triage candidate.

### Confidence vs. correctness

```text
AVG(turn.lane_predicted == turn.lane_observed)
GROUPED BY ROUND(turn.classifier_confidence, 1)
```

Feeds the confidence-floor tuning loop. If correctness at confidence 0.7–0.8 is below 80%, raise the `short_circuit_confidence_floor`; if correctness at confidence 0.5–0.6 is already 85%+, consider lowering.

### Per-AKB-instance slicing

The existing instance-metadata keying (see [instance_metadata.py:92-108](../../../../src/retrieval_agent/core/instance_metadata.py#L92-L108)) means spans carry AKB identifiers already; dashboards slice by that existing attribute for per-deployment breakdowns. No new attribute required.

---

## Telemetry budget

All new attributes are cheap — 8 strings, 1 float, 1 int, 2 bools, plus one short-list string-array of ≤6 items × 2 per turn. Estimated per-turn Phoenix payload increase: ~200 bytes. At the current substantive-turn rate this is within the budget documented in `docs/best-practices/phoenix.md`.

Emission is unconditional within non-`disabled` flag states — there is no sampling. The attributes are small enough that sampling would create more confusion (missing data, analyst workarounds) than cost.

---

## Test contract

1. **Unit test in `tests/unit/test_finalize.py`** (extension): construct a finalize invocation with each lane × verifier-action combination; assert the emitted span attributes match the catalogue above.
2. **Integration test**: run a single-turn HYBRID query end-to-end with flag_state=guided; assert the trace includes `turn.lane_predicted`, `turn.lane_observed`, `turn.lane_verifier_action=would_short_circuit_...`, `turn.classifier_confidence`, both evidence lists, and `turn.flag_state=guided`.
3. **Dashboard regression**: a small script in `scripts/phoenix_dashboard_probe.py` (new, optional) pulls the last 100 spans with `turn.flag_state is not null` and asserts the attribute catalogue is fully populated — catches silent attribute-name drift during refactors.
