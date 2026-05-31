# Contract: Evaluator Category Derivation

**Branch**: `018-dev-triage-fixes` | **User Story**: US-2 (online evaluator gating)
**Status**: Phase 1 design contract; binding once tasks land.

This contract defines how the online-eval orchestrator decides which evaluators to schedule for a given turn. The category split is **derived**, not configured.

---

## Public surface

### On evaluator base classes

```python
# src/retrieval_agent/evaluation/evaluators/base.py
# src/retrieval_agent/evaluation/metrics/base.py

class BasePhoenixEvaluator:
    name: str
    required_fields: set[str]   # already exists

    @classmethod
    def requires_retrieved_contexts(cls) -> bool:
        return "retrieved_contexts" in cls.required_fields

class BaseRagasMetric:
    name: str
    required_fields: set[str]   # already exists

    @classmethod
    def requires_retrieved_contexts(cls) -> bool:
        return "retrieved_contexts" in cls.required_fields
```

### On the orchestrator

```python
# src/retrieval_agent/evaluation/online.py

def _filter_eligible_evaluators(
    evaluators: list[BasePhoenixEvaluator | BaseRagasMetric],
    sample: RAGSample,
    feature_flag_enabled: bool,
) -> tuple[list, list[EvaluatorCoverageStats]]:
    """Return (scheduled, coverage_stats).

    When feature_flag_enabled is False, returns (evaluators, [...all eligible/scheduled])
    matching today's behavior verbatim.
    """
```

## Behavioral contract

| Sample state | Evaluator type | feature_flag_enabled | Outcome |
|---|---|---|---|
| `retrieved_contexts` non-empty | any | any | Scheduled |
| `retrieved_contexts` empty | `requires_retrieved_contexts() == False` | any | Scheduled |
| `retrieved_contexts` empty | `requires_retrieved_contexts() == True` | `True` | **Pre-filtered out**; logged as `online_eval_evaluator_skipped_not_applicable` at INFO; coverage stats record `scheduled=False` |
| `retrieved_contexts` empty | `requires_retrieved_contexts() == True` | `False` | Scheduled (matches today); failed validation produces `online_eval_item_skipped` (matches today) |

## Coverage stats contract

For every call to `run_online_evaluation` that passes the sampling gate, the orchestrator must produce one `EvaluatorCoverageStats` per configured evaluator. These stats are folded into the existing `online_eval_complete` log line as three derived counts:

| Field | Source |
|---|---|
| `eligible_count` | `len(stats)` (all configured evaluators are eligible at present) |
| `scheduled_count` | `sum(1 for s in stats if s.scheduled)` |
| `completed_count` | `sum(1 for s in stats if s.completed)` |

`evaluator_count` (existing field, equal to `len(results)` of `Success` only) remains, so dashboards reading the old field continue to work.

## Test obligations

Unit tests in `tests/unit/test_online_eval.py` must cover:

1. With non-empty contexts and all flags on: every configured evaluator is scheduled (exact count matches today).
2. With empty contexts and `gate_by_required_fields=True`: only `answer_relevancy` is scheduled (given the default config); coverage stats show 4 evaluators with `scheduled=False, not_applicable_reason="no_retrieved_contexts"`.
3. With empty contexts and `gate_by_required_fields=False`: all evaluators are scheduled (matches today's behavior verbatim); skip warnings still appear from the validation step.
4. `online_eval_complete` log line includes `eligible_count`, `scheduled_count`, `completed_count`.
5. Pre-filter does not consult `tool_rounds` (regression guard against the wrong gate).
6. Pre-filter is `O(N_evaluators)` and does not call any LLM.

## Failure-mode contract

- **Pre-filter must never raise.** Any exception while computing `requires_retrieved_contexts()` (e.g. malformed evaluator class) is caught and the evaluator is conservatively scheduled (better to over-schedule than to silently drop).
- **Coverage stats must always be emitted**, even when zero evaluators end up scheduled, so that dashboard zero-coverage cases are distinguishable from "we never ran".

## Backward compatibility

- No change to evaluator class declarations beyond the one new classmethod.
- No change to `RAGSample`, `EvaluationResult`, or `OnlineEvalConfig` schemas.
- `online_eval_item_skipped` log line is preserved in shape and semantics; its frequency drops because pre-filtered evaluators do not reach the validation step. Operators reading "no skips today" should look at the coverage stats instead.
