---
paths:
  - "src/retrieval_agent/observability/**/*.py"
---

# Observability Conventions

- Decorators: `@retriever(name=..., source=..., query_param=...)` for retrieval functions
- Tracing context: `with_trace_context()` + `set_span_attributes()` for user/session metadata
- Suppress eval traces: `suppress_tracing()` must wrap evaluator LLM calls AND `ResultLogger.log_results_batch()`
- Noop fallbacks: `_NoopCtx` dual-protocol context manager when Phoenix unavailable
- Span ID capture: `get_current_span_id()` MUST be called BEFORE `graph.ainvoke()` (LangGraph displaces the OTEL context)
- Phoenix API: use `client.spans.add_span_annotation()` / `client.spans.get_span_annotations()` (not `client.annotations`)
- Annotations return `list[dict]`, not DataFrame — check `len()` not `.empty`
- Auto-instrumented: LangChain/LangGraph, LiteLLM, HTTPX. ASGI lifecycle spans are filtered out.
