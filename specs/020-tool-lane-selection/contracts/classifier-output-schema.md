# Contract: Classifier Output Schema

**Spec**: [../spec.md](../spec.md) | **Data model**: [../data-model.md](../data-model.md) | **Date**: 2026-04-20

Defines the extended `ConversationalGateResult` schema, the Instructor invocation pattern, and the fallback behaviour. Specifies what is contractual (must not change without versioning) and what is implementation detail.

---

## Extended schema

The `ConversationalGateResult` Pydantic model at [src/retrieval_agent/graph/nodes/conversational_gate.py:36](../../../../src/retrieval_agent/graph/nodes/conversational_gate.py#L36) gains the following fields:

```python
class ConversationalGateResult(BaseModel):
    # existing — unchanged contract
    classification: Literal["conversational", "substantive"]
    confidence: float = Field(ge=0.0, le=1.0)

    # new — this feature
    lane: Literal["LLM_ONLY", "INTERNAL", "HYBRID", "EXTERNAL", "UNDETERMINED"]
    lane_confidence: float = Field(ge=0.0, le=1.0)
    reasoning: str = Field(max_length=280)
    internal_entity_evidence: list[str] = Field(default_factory=list, max_length=6)
    external_signal_evidence: list[str] = Field(default_factory=list, max_length=6)
```

Every new field is REQUIRED in the structured output. Instructor's validation is the enforcement point; a classifier response that omits any of them is treated as malformed (see Fallback).

### Field-level contracts

| Field | Contract |
|---|---|
| `lane` | Exactly one of the five literals. No other value is valid; no null. |
| `lane_confidence` | Bounded float. MUST be the classifier's self-reported confidence in the `lane` choice specifically, not the overall classification. |
| `reasoning` | Short human-readable sentence. MUST NOT embed XML tags that could confuse downstream prompt parsing (no `<turn_intent>`, `<tool_call>`, `</...>`). Truncated to 280 chars by schema validation. |
| `internal_entity_evidence` | List of up to 6 concrete tokens/phrases the classifier identified as referring to internal KB content. Empty list is valid (means "no internal evidence"). |
| `external_signal_evidence` | Same shape as above for outside-world signals. |

---

## Invocation pattern

Unchanged from the existing gate — same Instructor call, same `gate_model` slot, same async context. The only delta is the larger response schema.

```python
# Inside src/retrieval_agent/graph/nodes/conversational_gate.py, after prompt build
result = await _get_gate_generator().generate_structured(
    response_model=ConversationalGateResult,
    prompt=prompt,
    system_prompt=GATE_SYSTEM_PROMPT,  # now includes lane definitions + vocabulary
    temperature=0.0,
    max_retries=1,
    model=gate_model,
    **gate_kwargs,
)
```

No new timeout, no new retry policy. Latency budget is the existing gate budget.

---

## System-prompt block additions

The existing `GATE_SYSTEM_PROMPT` at [conversational_gate.py:53](../../../../src/retrieval_agent/graph/nodes/conversational_gate.py#L53) gains two blocks:

### Block 1 — Lane definitions (static, cacheable)

```text
On substantive turns, additionally classify the turn into one of five lanes:

- LLM_ONLY: user is clarifying, rephrasing, or reshaping your own prior answer,
  or asking for pure computation / creative transform whose inputs are already
  in the conversation.
- INTERNAL: user asks for facts native to this deployment's knowledge base —
  entities, rates, documents, people, relationships — with no outside-world
  framing.
- HYBRID: user asks about an internal entity but the question is about
  outside-world facts (news, market reception, press, perceptions, trend,
  recent activity, public sentiment).
- EXTERNAL: user asks about the outside world and no internal entity is
  relevant (weather, public news, market prices, general knowledge).
- UNDETERMINED: signals conflict or are insufficient; prefer this over a
  confident-wrong guess.

Decide semantically, not by keyword matching. Phrasing variations like
"how is X perceived", "what people are saying about X", "X in the press
lately", "market performance", "trend for X" are all external signals
even when the literal words "news" / "latest" are absent.

On conversational turns (greetings, thanks, pure acknowledgements), set
lane to LLM_ONLY and leave evidence lists empty.
```

### Block 2 — Live vocabulary (dynamic, per-tenant)

Inserted in the prompt's dynamic suffix (AFTER the cacheable static block) so the static prefix stays prompt-cache-warm across tenants:

```text
This deployment's internal vocabulary (select items by usage frequency):

{akb_vocabulary}

The vocabulary is context, not a match list. Decide semantically whether
the user's message references any of it directly or indirectly. Typos,
synonyms, partial references, and meta-references like "our consultancy"
should all be recognised.
```

Where `{akb_vocabulary}` is the selected-and-capped token set from the R-004 policy.

### Ordering and cache discipline

The classifier prompt is structured:

```text
[STATIC]  Existing conversational-classification rules
[STATIC]  Block 1 (lane definitions)
[STATIC]  Evidence and reasoning format requirements
[DYNAMIC] Block 2 (AKB vocabulary — varies by tenant base_url)
[DYNAMIC] Last-3-turn history
[DYNAMIC] Current user message
```

The static section is cached by the LiteLLM/Anthropic prompt cache. Only the dynamic section misses cache, and only for the first query per tenant per cache window — which is the same cache-miss pattern the gate already exhibits today.

---

## Fallback behaviour

The existing gate's exception handler at [conversational_gate.py:222-231](../../../../src/retrieval_agent/graph/nodes/conversational_gate.py#L222-L231) is extended to cover the new failure modes:

| Failure | State produced | Downstream effect |
|---|---|---|
| Instructor validation error (malformed output) | `turn_intent = None` | Agent sees no `<turn_intent>` block; prose fallback. `lane_verifier_action` attribute absent. |
| Classifier timeout | `turn_intent = None` | Same as above. Log at warning level. |
| LLM provider error | `turn_intent = None` | Same as above. Already covered by existing gate handler. |
| `lane` value passes Instructor but violates evidence-list invariants (R-001 cases — INTERNAL with empty `internal_entity_evidence`, HYBRID with empty `external_signal_evidence`) | `lane → "UNDETERMINED"` at the state-write boundary; `classifier_evidence_mismatch=True` span attribute | Agent sees UNDETERMINED guidance; no short-circuit. |
| `lane_confidence < short_circuit_confidence_floor` (default 0.7) | `turn_intent` preserved with a `confidence_below_floor=True` marker; the `<turn_intent>` block softens its action line | Verifier does NOT short-circuit on HYBRID mismatch at low confidence; advisory only. |

All failure modes preserve today's behaviour at minimum — a new gate call should never ship a worse answer than one where the gate was skipped.

---

## Backwards compatibility

The schema is additive — existing consumers of `ConversationalGateResult.classification` / `confidence` continue to work unchanged. The only currently reading consumer is the gate node itself ([conversational_gate.py:197](../../../../src/retrieval_agent/graph/nodes/conversational_gate.py#L197)), so compatibility review is local.

A serialised `ConversationalGateResult` passed through any pickle/JSON boundary MUST carry the new fields. No versioned serialisation is introduced — the schema is a per-request value, not a durable record.

---

## Test contract

Unit tests at `tests/unit/test_conversational_gate.py` MUST cover:

1. **Clean-path classification** — at least one positive case per lane label from the `tool_lane.yaml` golden set (sampled), with a mocked Instructor response; assert the correct lane, confidence, evidence lists.
2. **Conversational short-circuit** — classification=conversational case with lane defaulted to LLM_ONLY; assert evidence lists are empty.
3. **Malformed output** — simulated Instructor ValidationError; assert `turn_intent` lands as `None` and the node continues to route to agent (no exception escapes).
4. **Timeout** — simulated asyncio timeout; assert same fallback.
5. **Evidence-mismatch invariant** — simulated valid Instructor response with `lane="INTERNAL"` and empty `internal_entity_evidence`; assert the state-write boundary downgrades to UNDETERMINED.
6. **Low confidence** — simulated response with `lane_confidence=0.5`; assert the state carries the `confidence_below_floor` marker.

The test file MAY mock `instance_metadata.get_entity_vocabulary()` to return a small fixture dictionary; a separate unit test at `tests/unit/test_instance_metadata_vocabulary.py` covers the selection policy in isolation.
