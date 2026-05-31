# Data Model: Observability Platform Hardening

**Branch**: `008-obs-hardening` | **Date**: 2026-04-08

---

## New Files

### `src/retrieval_agent/observability/url_utils.py`

```python
def strip_otlp_path(url: str) -> str: ...
```

- Input: any URL string (possibly with `/v1/traces` suffix)
- Output: URL without the OTLP path suffix
- Rules: Only strips exactly `/v1/traces` when it is a suffix; all other URLs returned unchanged

### `src/retrieval_agent/evaluation/context_utils.py`

```python
def extract_contexts(tool_output: str) -> list[str]: ...
```

- Input: serialized tool output (JSON string or raw text)
- Output: `list[str]` of clean prose strings, one per retrieved document
- Empty retrieval returns `[]`
- Handles formats:
  - `{"results": [{"content": "..."}, ...]}`
  - `[{"content": "...", "score": ...}, ...]`
  - `{"content": "{\"results\": [...]}"}`
- Logic extracted from `TraceFetcher._extract_contents_from_tool_output()`

---

## Modified Entities

### `RetrievalState` (graph/state.py)

| Field | Type | Change |
|-------|------|--------|
| `llm_timeout_occurred` | `bool` | NEW — default `False`; set to `True` by agent_node on `TimeoutError` |

Reducer: last-write-wins (standard bool annotation).

---

### `EvalSettings` (evaluation/config.py)

| Field | Type | Change |
|-------|------|--------|
| `eval_project_name` | `str` | NEW — default `"retrieval-agent-eval"` |

Used by: `scripts/run_batch_evaluation.py`, `scripts/golden_query_suite.py`, `evaluation/online.py` (project name passed to ResultLogger).

---

### `OnlineEvalConfig` (core/config.py)

| Field | Change |
|-------|--------|
| `phoenix_evaluators` | REMOVED (FR-024) |
| `ragas_metrics` | REMOVED (FR-024) |

Both are now sourced exclusively from `EvalSettings.metrics` (`evaluation.yaml`).

---

### `ModelsConfig` (evaluation/config.py)

| Field | Old Default | New Default |
|-------|-------------|-------------|
| `generation` | `["vertex_ai/gemini-2.5-flash", "gpt-5.2"]` | `["vertex_ai/gemini-2.5-flash", "vertex_ai/gemini-2.5-pro"]` |

---

### `SuiteCase` (scripts/golden_query_suite.py)

| Field | Type | Change |
|-------|------|--------|
| `expected_tool_path` | `str` | NEW — default `"domain"` |

Values: `"domain"`, `"sql"`, `"graph"`, `"direct"`. Determines whether `_eval_lra` accepts empty sources.

---

## Span Attribute Changes

### Finalize Node — New Attributes

| Phoenix Attribute | Type | Source |
|---|---|---|
| `retrieval_agent.execution.total_latency_ms` | int | `total_ms` (computed in finalize) |
| `retrieval_agent.execution.retrieval_latency_ms` | int | `state["_tool_latency_ms"]` |
| `retrieval_agent.execution.generation_latency_ms` | int | `total_ms - retrieval_ms` |
| `retrieval_agent.execution.input_tokens` | int | Sum of usage_metadata from AIMessages |
| `retrieval_agent.execution.output_tokens` | int | Sum of usage_metadata from AIMessages |
| `retrieval_agent.execution.confidence_score` | float | `_compute_llm_confidence()` result |
| `retrieval_agent.execution.tool_error_count` | int | Count of ToolMessages with `status="error"` |
| `retrieval_agent.execution.llm_timeout_occurred` | bool | `state["llm_timeout_occurred"]` |

### Finalize Node — Fixed Attributes

| Attribute | Old Behavior | New Behavior |
|---|---|---|
| `retrieval_agent.config.prompt_hash` | `compute_hash("rag_system_prompt")` | `compute_hash(AGENT_SYSTEM_PROMPT)` |
| `retrieval_agent.config.settings_hash` | always uses `gen_cfg.model` | uses `model_override` when active |
| model in `ExecutionMeta.model_id` | always `gen_cfg.model` | uses `model_override` when active |

### Finalize Node — Removed

| Removed | Reason |
|---|---|
| `adispatch_custom_event("execution_meta", ...)` for latency fields | Replaced by span attributes (FR-006/007) |

### Agent Node — New Attributes

| Attribute | Type | Source |
|---|---|---|
| `retrieval_agent.feature.model_driven_planner_enabled` | bool | `graph_cfg.model_driven_planner_enabled` |

---

## `evaluation.yaml` Config Changes

Add `eval_project_name` field:

```yaml
eval_project_name: retrieval-agent-eval
```

Add `healthcheck` to `health_check_patterns`:

```yaml
pipeline:
  health_check_patterns:
    - ping
    - health
    - healthcheck
    - status
```
