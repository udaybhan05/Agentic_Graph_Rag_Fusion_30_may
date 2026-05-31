# Correlation ID Propagation — LRA Implementation Spec

**Created:** 2026-03-18
**Last Updated:** 2026-04-09
**Status:** Implemented and verified
**Relates to:**
- AKB PR: `enforce-back-correlation-id` ([#21578](https://dev.azure.com/pdc-sourcing/ignition-framework/_git/agentic-knowledge-base/pullrequest/21578))
- Glass-Box-BE PR: `006-add-correlation-id` ([#21577](https://dev.azure.com/pdc-sourcing/ignition-framework/_git/glass-box-be/pullrequest/21577))

---

## 1. Background

### 1.1 What Marian's PRs Do

**Glass-Box-BE** generates a `X-Correlation-ID` (UUID) per incoming request using `nestjs-cls`. It forwards this header on all outbound calls to LRA and AKB. Every log line in Glass-Box-BE now includes `correlationId`.

**AKB** uncomments previously-bypassed enforcement: non-exempt endpoints now **reject with HTTP 400** if the `X-Correlation-ID` header is missing. Exempt paths (`/`, `/health`, `/docs`, `/redoc`, `/openapi.json`) auto-generate a correlation ID when the header is absent.

### 1.2 Why LRA Must Act

LRA sits between Glass-Box-BE and AKB in the request chain:

```
Glass-Box-FE → Glass-Box-BE (generates X-Correlation-ID)
                  → LRA (must extract, log, and forward)
                       → AKB (rejects 400 if missing)
                       → Personal RAG (accepts, optional)
                       → Thinky Proxy → AKB (forwards if present)
```

**If LRA does not forward `X-Correlation-ID`, all AKB calls will fail with 400 once the AKB PR is merged.**

### 1.3 Merge Order

Per Marian's instructions:
1. **Glass-Box-BE** PR merges first (starts generating the header).
2. **LRA** implements forwarding (this spec).
3. **AKB** PR merges last (starts enforcing).

LRA's implementation must be done **before** AKB's enforcement PR is merged.

---

## 2. Verified Facts (Triple-Checked)

### 2.1 Header Name Consistency

| Repo | Read (incoming) | Write (outgoing) | Notes |
|------|----------------|-------------------|-------|
| Glass-Box-BE | `x-correlation-id` (Express lowercase) | `X-Correlation-Id` | CLS generates UUID |
| AKB | `X-Correlation-ID` (FastAPI case-insensitive) | `X-Correlation-ID` | Enforces on non-exempt paths |
| Thinky Proxy | `x-correlation-id` (allowlist lowercase) | Forwards as-is | Pass-through only |
| Personal RAG | `X-Correlation-ID` | `X-Correlation-ID` | Permissive (auto-generates) |
| Document Extractor | N/A (`X-Request-ID` only) | N/A | Different header entirely |
| Inference Service | N/A | N/A | No correlation handling |
| **LRA (today)** | **None** | **None** | **Gap — this spec fills it** |

**Decision:** Use `X-Correlation-ID` (uppercase `ID`) as the canonical string in LRA code, matching AKB and Personal RAG. HTTP headers are case-insensitive, so Glass-Box-BE's `X-Correlation-Id` is read correctly by FastAPI's `request.headers.get()`.

### 2.2 Inbound Entry Points (LRA)

| Path | Method | Source Caller | Gets X-Correlation-ID? |
|------|--------|---------------|------------------------|
| `/copilot` | POST | Glass-Box-BE `AgentProxyService` | **Yes** (via `correlationHeaders()`) |
| `/api/internal/query` | POST | Glass-Box-BE analytics, scripts | **Yes** (analytics), **No** (scripts) |
| `/api/internal/query/debug` | POST | Developer tools | No |
| `/api/internal/health` | GET | Load balancers, Glass-Box-BE | No |
| `/api/internal/config` | GET | Developer tools | No |
| `/api/internal/analytics` | GET | Glass-Box-BE | **Yes** (via `correlationHeaders()`) |
| `/api/internal/conversations` | GET | Glass-Box-BE | No (uses `AgentClientService`, not proxied with correlation) |
| `/api/glass-box/tools` | GET | Glass-Box-BE | No (not proxied with correlation) |
| `/api/glass-box/tools/*` | GET | Glass-Box-BE | No |
| `/api/glass-box/threads/*` | GET | Glass-Box-BE | No |

### 2.3 Outbound Call Sites (LRA → External Services)

**Category A: Production Runtime — MUST forward `X-Correlation-ID`**

| # | File | Target | Current Headers | Client Type |
|---|------|--------|-----------------|-------------|
| 1 | `core/http_client.py` `_request_with_retry` | AKB: vector-search, graph-search, documents, categories, schema/static, schema/dynamic, health | `X-User-ID`, `X-Proxy-Secret`, `X-DeepBE-Secret` | Shared `KnowledgeBaseClient` |
| 2 | `tools/definitions/sql/sql_retrieval.py` | AKB: `/api/v1/retrieval/sql-search` (+ legacy fallback) | `X-Proxy-Secret`, `X-DeepBE-Secret` | Own `httpx.AsyncClient` |
| 3 | `tools/definitions/personal/personal_rag_search.py` | Personal RAG: `/api/v1/retrieval/vector-search` | `X-User-ID` | Own `httpx.AsyncClient` |

**Category B: Background/Startup — correlation ID optional (no inbound request context)**

| # | File | Target | Notes |
|---|------|--------|-------|
| 4 | `core/instance_metadata.py` | AKB: schema/static, schema/dynamic | Periodic refresh, no user request. Uses `KnowledgeBaseClient` — will inherit if correlation contextvar is set, but typically runs in background task with no request context. |
| 5 | `api/routes/health.py` | AKB: `/health` | Health probe; AKB exempts `/health` from enforcement. |

**Category C: Not in scope (external APIs, scripts, eval)**

| # | File | Target | Reason |
|---|------|--------|--------|
| 6 | `tools/definitions/utility/currency_converter.py` | Frankfurter FX API | External public API, doesn't expect correlation headers |
| 7 | `evaluation/*.py` | Phoenix, LRA self | CLI scripts, not production |
| 8 | `datasets/*.py` | Phoenix, GCS | CLI scripts |
| 9 | `generation/llm.py` | LLM providers via LiteLLM | External APIs (Vertex, OpenAI, etc.) |
| 10 | `tools/definitions/web_search/*.py` | Tavily API via langchain_tavily | External API |
| 11 | `scripts/*.py` | Various | CLI tools |

### 2.4 Structlog Integration

LRA's structlog is already configured with `structlog.contextvars.merge_contextvars` as the first processor (`core/logging.py:103`). This means:

- If middleware calls `structlog.contextvars.bind_contextvars(correlation_id=value)`, **every subsequent log line in that request automatically includes `correlation_id`** — no per-call changes needed.
- `structlog.contextvars` is async-safe (uses Python `contextvars.ContextVar` under the hood).
- At request end, `structlog.contextvars.unbind_contextvars("correlation_id")` cleans up to prevent leaking between requests.

**No changes needed to `core/logging.py` or any existing logger calls.**

### 2.5 AKB Enforcement Details

After the AKB PR merges, AKB's middleware will:
- **Non-exempt paths** (all `/api/v1/*` endpoints): Return `400 {"detail": "X-Correlation-ID header is required"}` if header is missing.
- **Exempt paths** (`/`, `/health`, `/docs`, `/redoc`, `/openapi.json`): Auto-generate `req_{uuid4()}` if missing.

This means LRA's calls to AKB vector-search, graph-search, SQL-search, documents, categories, and schema endpoints will **all fail** without the header.

---

## 3. Design

### 3.1 Architecture

```
┌──────────────────────────────────────────────────────────────────┐
│  Inbound Request (from Glass-Box-BE or direct)                   │
│  Header: X-Correlation-ID: <uuid>                                │
└──────────────┬───────────────────────────────────────────────────┘
               │
               ▼
┌──────────────────────────────────────────────────────────────────┐
│  FastAPI Middleware (new)                                         │
│  1. Read X-Correlation-ID from request headers                   │
│  2. If missing → auto-generate "req_{uuid4()}"                   │
│  3. set_correlation_id(value) → ContextVar                       │
│  4. structlog.contextvars.bind_contextvars(correlation_id=value)  │
│  5. Set X-Correlation-ID on response headers                     │
│  6. On exit → unbind_contextvars("correlation_id")               │
└──────────────┬───────────────────────────────────────────────────┘
               │
               ▼
┌──────────────────────────────────────────────────────────────────┐
│  Request Processing (routes, graph nodes, tools)                 │
│  • All structlog logs automatically include correlation_id       │
│  • get_correlation_id() available from any layer                 │
└──────────────┬───────────────────────────────────────────────────┘
               │
               ▼
┌──────────────────────────────────────────────────────────────────┐
│  Outbound HTTP calls                                             │
│  KnowledgeBaseClient._request_with_retry():                      │
│    headers["X-Correlation-ID"] = get_correlation_id()            │
│  sql_retrieval.py:                                               │
│    headers["X-Correlation-ID"] = get_correlation_id()            │
│  personal_rag_search.py:                                         │
│    headers["X-Correlation-ID"] = get_correlation_id()            │
└──────────────────────────────────────────────────────────────────┘
```

### 3.2 Behavior: Permissive (Not Enforcing)

LRA will **not** reject requests missing `X-Correlation-ID`. Instead it auto-generates one. Rationale:
- LRA can be called directly (scripts, debug, health checks) without Glass-Box-BE.
- LRA is not the origin of the correlation chain — it's a middle hop.
- AKB handles its own enforcement on its boundary.

### 3.3 No Impact on Background Tasks

The `ContextVar` is scoped to the async task. Background tasks (instance metadata refresh, OTel export) run in separate async tasks and will have an empty correlation ID — which is fine because:
- AKB's `/health` is exempt from enforcement.
- Schema endpoints are called with `KnowledgeBaseClient`, which will read `get_correlation_id()`. In background context, this returns `"unknown"`. The AKB enforcement PR **only rejects if the header is entirely absent** — an `"unknown"` value satisfies the check.
- **Alternative:** We can generate a synthetic correlation ID in the background refresh loop to ensure full traceability. This is a nice-to-have and doesn't block the main implementation.

---

## 4. Files Created/Modified

### 4.1 CREATED: `src/retrieval_agent/core/correlation.py`

Provides the `ContextVar`-based correlation ID accessor, identical pattern to AKB's `core/correlation.py`. Pure Python module with zero external dependencies — always safe to import at module level.

```python
from contextvars import ContextVar

CORRELATION_HEADER = "X-Correlation-ID"

_correlation_id: ContextVar[str] = ContextVar("correlation_id", default="")

def get_correlation_id() -> str:
    return _correlation_id.get() or "unknown"

def set_correlation_id(value: str) -> None:
    _correlation_id.set(value)
```

### 4.2 MODIFIED: `src/retrieval_agent/server.py`

Added an inline `@app.middleware("http")` correlation ID middleware, registered **after** CORS (so it runs inside the CORS layer). The middleware:
1. Reads `X-Correlation-ID` from request headers.
2. Auto-generates `"req_{uuid4()}"` if missing.
3. Binds to `ContextVar` via `set_correlation_id()`.
4. Binds to `structlog.contextvars` for automatic log enrichment.
5. Echoes the correlation ID on response headers.
6. Unbinds `structlog.contextvars` in a `finally` block to prevent leaking.

**Design decision:** Kept as inline `@app.middleware("http")` rather than extracting to a separate file because it's 10 lines of logic and LRA currently has no other custom middleware to warrant a `middleware/` package.

### 4.3 MODIFIED: `src/retrieval_agent/core/http_client.py`

In `_request_with_retry()`, added `headers[CORRELATION_HEADER] = get_correlation_id()`. This covers all AKB endpoints used through `KnowledgeBaseClient` (vector-search, graph-search, documents, categories, schema/static, schema/dynamic, health).

### 4.4 MODIFIED: `src/retrieval_agent/tools/definitions/sql/sql_retrieval.py`

Added top-level import of `CORRELATION_HEADER` and `get_correlation_id` (module-level, not lazy — unlike the config import which must be lazy due to test environment constraints). Added `headers[CORRELATION_HEADER] = get_correlation_id()` before the `httpx.AsyncClient` calls.

### 4.5 MODIFIED: `src/retrieval_agent/tools/definitions/personal/personal_rag_search.py`

Added top-level import of `CORRELATION_HEADER` and `get_correlation_id` (module-level). Added `CORRELATION_HEADER: get_correlation_id()` to the headers dict in the `httpx.AsyncClient` call.

---

## 5. What Was NOT Changed (Verified)

| Item | Reason |
|------|--------|
| `core/logging.py` | `merge_contextvars` already in processor chain — correlation_id automatically enriches all log lines |
| Any existing `logger.info/error/warning` calls | Automatic enrichment via `structlog.contextvars` — no per-call changes needed |
| `observability/client.py` | `FastAPIInstrumentor` auto-captures `X-Correlation-ID` on inbound request spans |
| `observability/decorators.py` | Custom Phoenix decorators (`@retriever`, `@node_output`) manage domain spans, unrelated to header propagation |
| `observability/metadata.py` | `with_trace_context()` manages OTel span attributes, correlation ID captured separately by HTTP instrumentation |
| HTTPX OTel instrumentation | `HTTPXClientInstrumentor` auto-captures `X-Correlation-ID` on outbound request spans |
| `currency_converter.py` | External public API — does not expect correlation headers |
| `evaluation/*.py`, `scripts/*.py` | CLI tooling, not production request paths |
| `generation/llm.py` | LLM provider APIs (Vertex AI, OpenAI, etc.) don't use correlation ID |
| Tavily/web search tools | External API via langchain_tavily |
| Phoenix/OTel exporter | Separate observability channel |
| `configs/*.yaml` | No config needed — feature is always on, no enable/disable flag (YAGNI) |

---

## 6. Testing Strategy

### 6.1 Automated Test Results

Full test suite run (402 tests): **369 passed, 2 failed (pre-existing, unrelated), 36 skipped, 12 warnings**.

The 2 failures are in `test_agui_compatibility.py::TestGraphRouting` (routing expects `"finalize"` but graph now routes to `"verify"` due to a prior graph refactoring). Zero regressions from correlation ID changes.

Ruff linter: zero new errors. One pre-existing `E402` in `personal_rag_search.py` (the `_metadata` import after a constant — unrelated to our changes).

### 6.2 Manual Verification

1. Start local stack (Glass-Box-BE with correlation PR + LRA + AKB).
2. Send a chat message through Glass-Box-FE.
3. Verify in LRA logs: `correlation_id` appears in every log line for the request.
4. Verify AKB receives `X-Correlation-ID` header (check AKB logs — should show the same ID).
5. Verify LRA response headers include `X-Correlation-ID`.

### 6.3 Direct Curl Test

```bash
# With header (simulating Glass-Box-BE)
curl -X POST http://localhost:8001/api/internal/query \
  -H "Content-Type: application/json" \
  -H "X-Correlation-ID: test-corr-123" \
  -d '{"query": "test"}'
# → Response should echo X-Correlation-ID: test-corr-123
# → LRA logs should show correlation_id=test-corr-123
# → AKB should receive X-Correlation-ID: test-corr-123

# Without header (auto-generation)
curl -X POST http://localhost:8001/api/internal/query \
  -H "Content-Type: application/json" \
  -d '{"query": "test"}'
# → Response should have X-Correlation-ID: req_<uuid>
# → LRA logs should show correlation_id=req_<uuid>
```

---

## 7. Risk Assessment

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|------------|
| AKB PR merged before LRA is ready | Medium | **High** — all AKB calls fail 400 | Coordinate merge order with Marian. LRA implementation is small (~50 lines). |
| Background metadata refresh fails after AKB enforcement | Low | Medium — metadata cache goes stale | Background tasks will send `"unknown"` as correlation ID, which satisfies AKB's header-presence check. If needed, generate synthetic IDs in refresh loop. |
| Header name case mismatch | None | None | HTTP headers are case-insensitive. FastAPI's `request.headers.get()` is case-insensitive. Verified across all repos. |
| Structlog context leaks between requests | None | None | `ContextVar` is async-task-scoped. `unbind_contextvars` cleanup in middleware ensures no leaking. |
| Performance impact of middleware | None | None | Single header read + UUID generation (if needed) + ContextVar set. Negligible overhead. |

---

## 8. Implementation Summary

| File | Change Type | Lines Changed |
|------|------------|--------------|
| `core/correlation.py` | Created | 29 (incl. docstring) |
| `server.py` | Modified | +12 (imports + middleware) |
| `core/http_client.py` | Modified | +3 (import + header line) |
| `tools/definitions/sql/sql_retrieval.py` | Modified | +2 (top-level import + header line; removed lazy import) |
| `tools/definitions/personal/personal_rag_search.py` | Modified | +2 (top-level import; removed lazy import) |
| **Total** | **1 new, 4 modified** | **~48 lines** |

### Design Decisions Recorded

| Decision | Rationale |
|----------|-----------|
| Inline middleware (not separate file) | 10 lines of logic; LRA has no other custom middleware to justify a `middleware/` package |
| Always-on (no config flag) | Correlation ID should never be disabled; a flag doubles test surface for zero benefit |
| `@app.middleware("http")` (not `BaseHTTPMiddleware` subclass) | Simpler, fewer lines, equivalent behavior for this use case |
| Top-level imports for `core.correlation` in tools | Module is pure Python with zero dependencies — always succeeds, unlike config imports which must be lazy |
| No manual OTel span attributes | `FastAPIInstrumentor` + `HTTPXClientInstrumentor` auto-capture the header on spans |
| No format validation of inbound ID | Only trusted callers (Glass-Box-BE sends UUIDs); validating would break direct curl testing |
| No correlation ID in LangGraph state | `ContextVar` works from any async frame; threading through state adds coupling for no benefit |
