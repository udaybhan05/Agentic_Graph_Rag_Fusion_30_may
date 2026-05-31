# Contract: Online Evaluation Configuration

**Feature**: 007-observability-eval-platform
**Date**: 2026-04-03

## Configuration Contract

### settings.yaml Section

```yaml
online_eval:
  enabled: false              # Opt-in, disabled by default
  sample_rate: 1.0            # 0.0 = never, 1.0 = always
  phoenix_evaluators:
    - hallucination            # Tier 1 default
  ragas_metrics:
    - answer_relevancy         # Tier 1 default (no contexts needed)
  concurrency: 3              # Max concurrent eval LLM calls per query
  model: ""                   # Empty = inherit from evaluation.yaml / LLM_MODEL
```

### Environment Variable Overrides

| Variable | Type | Example | Description |
|----------|------|---------|-------------|
| `ONLINE_EVAL__ENABLED` | `bool` | `true` | Enable background evaluation |
| `ONLINE_EVAL__SAMPLE_RATE` | `float` | `0.5` | Evaluate 50% of queries |
| `ONLINE_EVAL__PHOENIX_EVALUATORS` | `list` | `["hallucination","qa"]` | Override evaluator list |
| `ONLINE_EVAL__RAGAS_METRICS` | `list` | `["answer_relevancy","faithfulness"]` | Override metrics list |
| `ONLINE_EVAL__CONCURRENCY` | `int` | `5` | Concurrent eval calls per query |
| `ONLINE_EVAL__MODEL` | `str` | `vertex_ai/gemini-2.5-flash` | Override eval model |

---

## Internal API Contract

### `run_online_evaluation()` — Main Entry Point

```python
async def run_online_evaluation(
    sample: RAGSample,
    config: OnlineEvalConfig,
    project_name: str = "retrieval-agent",
) -> None:
```

**Behavior**:
- Runs configured evaluators and metrics against the sample
- Logs results as annotations on `sample.source_span_id` via `ResultLogger`
- All LLM calls run inside `suppress_tracing()` context
- Bounded by `config.concurrency` semaphore
- Never raises — all exceptions are caught and logged as `online_eval_failed`
- Logs `online_eval_complete` structured event on success

**Structured log events**:

```python
# Success
logger.info(
    "online_eval_complete",
    span_id=sample.source_span_id,
    evaluator_count=len(results),
    scores={r.evaluator_type: r.score for r in results},
    latency_ms=elapsed_ms,
)

# Failure
logger.error(
    "online_eval_failed",
    span_id=sample.source_span_id,
    error=str(e),
)
```

---

## Integration Contract

### Query Handler Integration Point

**Location**: `src/retrieval_agent/api/routes/query.py`, after `final_state` is computed and `answer` is extracted.

**Trigger**:
```python
if online_eval_config.enabled:
    sample = _extract_rag_sample(request.query, answer, final_state, span_id)
    asyncio.create_task(
        run_online_evaluation(sample, online_eval_config, project_name)
    )
```

**Data flow**:
1. `request.query` → `RAGSample.question`
2. `answer` (extracted string) → `RAGSample.answer`
3. `final_state["messages"]` → ToolMessages → `RAGSample.retrieved_contexts`
4. `span_id` (from `get_current_span_id()`) → `RAGSample.source_span_id`

---

## Trace Separation Contract

### Eval Script Project Name Convention

```python
# First line of each eval script, before any imports that trigger tracing
import os
os.environ.setdefault("OBSERVABILITY__PROJECT_NAME", "retrieval-agent-eval")
```

**Affected scripts**: `run_batch_evaluation.py`, `eval_full.py`, `run_model_comparison.py`

### Project Name Resolution

| Context | Project Name | Mechanism |
|---------|-------------|-----------|
| Agent process | `retrieval-agent` | Default in `ObservabilityConfig` |
| Eval scripts (local) | `retrieval-agent-eval` | `setdefault` in script |
| Eval scripts (GKE) | Configurable | `OBSERVABILITY__PROJECT_NAME` from ConfigMap |
| Online eval (background) | No traces | `suppress_tracing()` suppresses all |

---

## Golden Dataset Contract

### JSONL Schema

```json
{
  "question": "string (required)",
  "expected_tool_path": "string: sql|graph|lra|direct (required)",
  "reference_answer": "string|null (optional)",
  "tags": ["string"] ,
  "version": "string: gold-v{N}[-category] (required)"
}
```

### File Naming Convention

```text
data/golden/gold-v{version}-{category}.jsonl
```

Examples:
- `gold-v1-e2e.jsonl` — End-to-end smoke tests
- `gold-v1-rates.jsonl` — Rate/salary domain (SQL path)
- `gold-v1-orgchart.jsonl` — Org chart domain (Graph path)

### GCS Path Convention

```text
gs://{bucket}/golden-datasets/gold-v{version}-{category}.jsonl
```

---

## Trace Metadata Attribute Contract

### Attribute Namespace: `retrieval_agent.*`

All custom attributes use the `retrieval_agent.` prefix, set via `add_node_attributes()` or direct `set_span_attributes()` calls.

| Attribute | Type | Example Value | Set By |
|-----------|------|---------------|--------|
| `retrieval_agent.model.generation` | string | `vertex_ai/gemini-2.5-flash` | agent node |
| `retrieval_agent.model.temperature` | float | `0.1` | agent node |
| `retrieval_agent.model.max_tokens` | int | `2048` | agent node |
| `retrieval_agent.feature.reflection_enabled` | bool | `true` | graph compilation |
| `retrieval_agent.feature.max_tool_rounds` | int | `5` | graph compilation |
| `retrieval_agent.config.prompt_hash` | string | `a1b2c3d4` | finalize node |
| `retrieval_agent.config.settings_hash` | string | `e5f6g7h8` | finalize node |
| `retrieval_agent.execution.tool_sequence` | string | `["legal_search","sql_search"]` | finalize node |
| `retrieval_agent.execution.tool_rounds` | int | `2` | finalize node |
| `retrieval_agent.execution.confidence` | string | `high` | finalize node |
| `retrieval_agent.tool.error_reason` | string | `"Connection timeout to KB API"` | tool node (on failure) |
