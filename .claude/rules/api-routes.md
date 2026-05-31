---
paths:
  - "src/retrieval_agent/api/**/*.py"
---

# API Route Conventions

- Request/response bodies: Pydantic models (defined in `api/models.py`)
- Dependency injection: FastAPI `Depends()` with `Annotated` type hints (e.g., `KBClientDep`)
- Singletons: `_Container` pattern in `dependencies.py` — `get_graph()`, `get_kb_client()`
- Logging: `structlog.get_logger()` — never `print()`. First arg is event name: `logger.info("event_name", key=val)`
- Errors: `HTTPException(status_code=..., detail="...")` with `from e` for chaining
- Response headers: set `X-Trace-ID` from `get_current_span_id()` (captured BEFORE `graph.ainvoke()`)
- Router prefixes: `/api/internal` (backend), `/api/glass-box` (frontend-facing), `/copilot` (AG-UI)
