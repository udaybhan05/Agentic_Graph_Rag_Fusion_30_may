# Research: Observability Platform Hardening

**Branch**: `008-obs-hardening` | **Date**: 2026-04-08

All spec clarifications were resolved before planning. This document records codebase findings that resolve the remaining implementation unknowns.

---

## Findings

### FR-001: Phoenix client wrong constructor kwarg

**Current code** (`observability/scoring.py:59`):
```python
_phoenix_client = Client(endpoint=endpoint)
```
**Fix**: `Client(base_url=endpoint)`. The Phoenix Python SDK `phoenix.client.Client` accepts `base_url`, not `endpoint`.

Confirmed via CLAUDE.md gotcha and project memory: `client = Client(base_url="http://localhost:6006")` is documented as correct.

---

### FR-002: URL normalization — four independent implementations

Locations found:
1. `observability/scoring.py:52-54` — `rsplit("/v1/traces", 1)[0]` (safe)
2. `evaluation/trace_fetcher.py` — in `__init__` via URL stored as `self.phoenix_url` (need to verify if normalization is applied at construction)
3. `evaluation/result_logger.py` — inline strip (need to verify)
4. `evaluation/batch_runner.py` — inline strip (need to verify)

**Shared utility location**: `src/retrieval_agent/observability/url_utils.py`

```python
def strip_otlp_path(url: str) -> str:
    """Remove /v1/traces suffix if present; return URL unchanged otherwise."""
    if url and url.endswith("/v1/traces"):
        return url[: -len("/v1/traces")]
    return url
```

Edge cases:
- `http://phoenix:6006` → `http://phoenix:6006` (no change)
- `http://phoenix:6006/v1/traces` → `http://phoenix:6006`
- `http://phoenix:6006/v1/traces/extra` → no change (doesn't end in `/v1/traces`)
- `""` → `""` (no change)

---

### FR-003: `log_evaluation` parameter rename

Current (`scoring.py:219`):
```python
def log_evaluation(trace_id: str, name: str, score: float, ...) -> bool:
    return add_evaluation(span_id=trace_id, ...)
```
**Fix**: rename parameter `trace_id` → `span_id`; update the `add_evaluation` call accordingly. All callers must be updated.

Callers found by grep: `evaluation/result_logger.py` (primary caller).

---

### FR-005: Dead extractor functions

Three functions in `decorators.py` reference old graph state fields:
- `extract_orchestrator_attrs` (line 471) — references `orchestrator_action`, `enriched_query`, `skip_retrieval`, `orchestrator_response` — none exist in current `RetrievalState`
- `extract_retrieve_attrs` (line 485) — references `execution_data` — not in current state
- `extract_fuse_attrs` (line ~500) — references fused retrieval fields — not in current state

All three are exported from `__init__.py` lines 66-68 (import) and 123-125 (`__all__`).

---

### FR-010: Missing `model_driven_planner_enabled` attribute

`agent_node` already emits (line ~1388 in agent.py):
```python
add_node_attributes("agent", **{
    "model.generation": effective_model,
    "model.temperature": ...,
    "model.max_tokens": ...,
    "feature.reflection_enabled": ...,
    "feature.max_tool_rounds": ...,
})
```
Missing: `"feature.model_driven_planner_enabled": graph_cfg_attrs.model_driven_planner_enabled`.
`graph_cfg` (from `get_graph_config()`) exposes `model_driven_planner_enabled` — confirmed in agent_node body.

---

### FR-011: prompt_hash fix

Current finalize node: `compute_hash("rag_system_prompt")` — hashes the literal 16-char string.

Fix: import `_build_system_prompt` from `agent.py` and call it with minimal args to get the actual rendered prompt. However, `_build_system_prompt` requires `state`, `tools`, `registry` — all available in `finalize_node`.

Simpler alternative: import the base system prompt template string from `generation/prompts.py` (which is the stable part of the prompt). After examining agent.py, `AGENT_SYSTEM_PROMPT` is the base constant. Hashing `AGENT_SYSTEM_PROMPT` (the compiled template, not the dynamic tool guide) gives a stable per-deployment hash that changes when the prompt changes.

**Decision**: hash `AGENT_SYSTEM_PROMPT` from `graph/nodes/agent.py` — this is the invariant part of the prompt that changes with deployments.

---

### FR-014: Health check filter

Current `_should_include_span` (trace_fetcher.py:136-144):
```python
for pattern in config.health_check_patterns:
    if pattern.lower() in input_lower:  # SUBSTRING match
        return False, "health_check"
```
`health_check_patterns` in config is `["ping", "health", "status"]`.

**Fix**: change to exact match after strip/lower:
```python
normalized = input_lower.strip()
if normalized in {p.lower() for p in config.health_check_patterns}:
    return False, "health_check"
```

The set of probe strings becomes: `{"ping", "healthcheck", "health", "status"}` — add `"healthcheck"` per spec.

---

### FR-015: AcceptanceGatesConfig enforcement

`AcceptanceGatesConfig` fields:
```python
golden_pass_ratio_min: float = 1.0
lra_p95_latency_ms_max: int = 15000
confidence_coverage_min: float = 0.8
```

`main()` in golden_query_suite.py currently exits with `sys.exit(1 if failed else 0)` — no gate enforcement.

Gate logic to add after `_render_markdown`:
1. Compute `pass_ratio = passed / total` — check against `golden_pass_ratio_min`
2. Compute p95 of LRA latencies — check against `lra_p95_latency_ms_max`
3. `confidence_coverage_min` — out of scope for this script (confidence requires LLM eval, not available in golden suite HTTP responses); skip or document as N/A

---

### FR-016: `_eval_lra` + direct path

`SuiteCase` has no `expected_tool_path` field. `_eval_lra` always rejects empty sources.

**Fix**:
1. Add `expected_tool_path: str = "domain"` to `SuiteCase` dataclass
2. `_eval_lra` needs access to `expected_tool_path` — change signature to receive a `SuiteCase` or add a closure
3. Simplest: make `_eval_lra` a closure or pass `expected_tool_path` as extra arg via lambda in `SuiteCase.evaluator`

Alternative simplest approach: `SuiteCase.evaluator` is already a callable; for direct cases, use a separate `_eval_lra_direct` evaluator. But spec says single evaluator; prefer closure.

**Decision**: change evaluator for LRA cases to a closure `lambda *a: _eval_lra(*a, expected_tool_path=case.expected_tool_path)` and add `expected_tool_path: str = "domain"` to `SuiteCase`.

---

### FR-017: ModelsConfig broken default

Current: `["vertex_ai/gemini-2.5-flash", "gpt-5.2"]` — `gpt-5.2` does not exist.
**Fix**: `["vertex_ai/gemini-2.5-flash", "vertex_ai/gemini-2.5-pro"]`

---

### FR-018: workflow_state.py live references

Found in:
- `scripts/eval_full.py` (lines 62, 205, 566, 611)
- `tests/unit/test_workflow_state.py` (line 11)
- `src/retrieval_agent/evaluation/__init__.py` (line 38)

**Decision**: Keep. Already in `__init__.py`. Add to CLAUDE.md file map.

---

### FR-019: TraceFetcher._get_client lock order

Current:
```python
def _get_client(self):
    if self._client is None:       # ← check outside lock
        from phoenix.client import Client
        self._client = Client(base_url=self.phoenix_url)
    return self._client
```
**Fix**: Acquire lock before nil check (double-checked locking — lock already exists as `_client_lock`).

---

### FR-021: Factory caching

`run_online_evaluation` currently creates `EvaluatorFactory` and `MetricFactory` inside the function on every request.

**Fix**: Module-level cached instances:
```python
_evaluator_factory: EvaluatorFactory | None = None
_metric_factory: MetricFactory | None = None

def _get_evaluator_factory(model: str) -> EvaluatorFactory:
    global _evaluator_factory
    if _evaluator_factory is None:
        _evaluator_factory = EvaluatorFactory(model=model or None)
    return _evaluator_factory
```

Note: model is fixed per deployment so keying on model string is not needed.

---

### FR-022: Online eval exception handling

`run_online_evaluation` already has a top-level `except Exception` at the outer level. The issue is the inner `suppress_tracing` + `log_results_batch` call is NOT inside `suppress_tracing`. Fix per FR-013 also addresses FR-022 since wrapping in suppress_tracing doesn't change exception propagation (outer try/except already handles it).

The `ResultLogger` constructor call is also inside the function; exceptions from unreachable Phoenix during annotation write will be caught by the outer except.

---

### FR-024: Evaluator config consolidation

`OnlineEvalConfig` fields to remove:
```python
phoenix_evaluators: list[str] = Field(default_factory=lambda: ["hallucination"])
ragas_metrics: list[str] = Field(default_factory=lambda: ["answer_relevancy"])
```

After removal, `run_online_evaluation` reads from `EvalSettings`:
```python
eval_settings = get_eval_settings()
phoenix_evaluators = eval_settings.metrics.phoenix
ragas_metrics = eval_settings.metrics.ragas
```

`MetricsConfig` (evaluation/config.py) has `.phoenix` and `.ragas` fields — confirm their names.

---

### FR-025: tool_error_count

ToolMessages in LangChain have a `status` attribute. When a tool raises, the tool_node sets `status="error"`.

```python
tool_error_count = sum(
    1 for msg in messages
    if isinstance(msg, ToolMessage) and getattr(msg, "status", None) == "error"
)
```

---

### FR-026: llm_timeout_occurred

State field: `llm_timeout_occurred: bool = False`
Agent node sets it on `TimeoutError`:
```python
return {**_make_result(AIMessage(...)), "llm_timeout_occurred": True}
```
Finalize reads `state.get("llm_timeout_occurred", False)` and emits as span attr.
