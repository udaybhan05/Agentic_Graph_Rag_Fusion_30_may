# TECH-DEBT-006: Migrate arize-phoenix-evals to 3.0

**Created:** 2026-04-24
**Severity:** Medium (forward-compat blocker; current 2.x path still works with deprecation warnings)
**Component:** `src/retrieval_agent/evaluation/evaluators/{hallucination,qa,relevance}.py`, `src/retrieval_agent/evaluation/evaluators/base.py`
**Reporter:** Dependency audit, chore/phoenix-14-client-24

## Problem

Pinned at `arize-phoenix-evals>=0.5.0,<3.0` to defer the 3.0 migration. 3.0 removed the `LiteLLMModel` / `HallucinationEvaluator` / `QAEvaluator` / `RelevanceEvaluator` API we depend on. The cap prevents silent resolver upgrades; when we lift it, the code needs a rewrite.

## Current API usage

```python
# evaluators/hallucination.py:22-25
from phoenix.evals import HallucinationEvaluator, LiteLLMModel
llm = LiteLLMModel(model=self.model, temperature=0.0)
return HallucinationEvaluator(model=llm)

# evaluators/base.py:~173 (representative)
label, score, explanation = evaluator.evaluate(eval_input)  # tuple unpack
```

## 3.0 API (target)

```python
from phoenix.evals.llm import LLM
from phoenix.evals.metrics import FaithfulnessEvaluator

llm = LLM(provider="litellm", model="gpt-4o")
scores = FaithfulnessEvaluator(llm=llm).evaluate({"input": ..., "context": ..., "output": ...})
score = scores[0]  # Score object with .score / .label / .explanation
```

Key changes:
- `LiteLLMModel` → `LLM(provider="litellm", ...)` unified wrapper.
- `HallucinationEvaluator` → `FaithfulnessEvaluator` (inverted scoring: 1.0 = faithful/good). Our `_default_label` in `hallucination.py` needs to flip.
- `.evaluate(...)` returns `list[Score]` (not tuple). Tuple-unpack in `base.py` breaks.
- Module path: `phoenix.evals` → `phoenix.evals.metrics` for pre-built metrics; `phoenix.evals.llm` for the LLM wrapper.

## Acceptance

1. Replace `LiteLLMModel` with `LLM(provider="litellm", ...)` across all three evaluator wrappers.
2. Replace `HallucinationEvaluator` with `FaithfulnessEvaluator`; flip score interpretation.
3. Rewrite `base.py` tuple unpack → `Score` object access.
4. Lift cap: `arize-phoenix-evals>=3.0,<4.0`.
5. Contract test: each evaluator returns a `Score` with populated `.score`, `.label`, `.explanation`.
6. No change to persisted Phoenix annotation `name` values (keep `"hallucination"` as the annotation name for continuity on existing dashboards).

## Optional wins enabled by 3.0

- `client.spans.log_span_annotations_dataframe(df)` — replaces the `asyncio.Semaphore(10)` fan-out in `result_logger.log_results_batch` with one batched call. Material latency win on batch eval of 100+ spans.
- `create_classifier` primitive — custom evaluators (e.g. our tool-lane grader) without hand-rolled templates.
- `resume_experiment` — crash-recovery for `eval_full.py`.
- Phoenix-native `FaithfulnessEvaluator` + `ContextRelevanceEvaluator` can replace our RAGAS shim in `evaluation/metrics/` for the grounding axis, consolidating eval-LLM plumbing.

## Effort

L. Three evaluator wrappers + base class rewrite + test updates. ~100 LOC + 2–3 h to validate against golden fixtures. Eval-quality regression possible (score-direction flip on hallucination needs careful dashboard migration).

## Links

- Phoenix v14 breaking changes: https://arize.com/docs/phoenix/release-notes/04-2026/04-07-2026-phoenix-v14-breaking-changes
- phoenix-evals 3.0 quickstart: https://pypi.org/project/arize-phoenix-evals/
- HallucinationEvaluator deprecation: https://arize.com/docs/phoenix/evaluation/pre-built-metrics/hallucination
