# Fix: Trace Pollution in Phoenix `retrieval-agent` Project

**Date:** 2026-04-20
**Status:** Implemented

> **Implementation note (2026-04-20):** Fix 4 correction — `/api/glass-box/tools` was already in the HTTPX exclusion list; only `/api/glass-box/threads` was added. All four fixes implemented and verified with 60 unit tests (`tests/unit/test_span_filtering.py`).

## Context

The Phoenix instance on dev (port 16007, forwarded from `svc/phoenix` in `ignition-internal`) has **1,648,481 spans** in the `retrieval-agent` project. A 500-span sample shows **74% are noise** — only 26% are legitimate agent spans.

### Noise breakdown (500-span sample)

| Category | Count | % | Root cause |
|---|---|---|---|
| **HTTPX client spans** | ~220 | 44% | Bare `GET`/`POST`/`PUT` spans from outbound calls to `thinky-proxy`. Filter expects `"get http..."` prefix but HTTPX instrumentor names them just `"GET"` |
| **CORS preflights** | ~97 | 19% | `OPTIONS` spans — not excluded by FastAPI `excluded_urls` |
| **Eval spans leaking** | ~44 | 9% | `ragas_metric`, `phoenix_evaluator`, `log_results_batch` — `create_span()` ignores `suppress_tracing()` |
| **Polling route spans** | ~9 | 2% | `GET /api/glass-box/tools`, `GET /api/glass-box/threads/*/state` — GBBE polling |
| **Legitimate** | **~130** | **26%** | `acompletion`, `agent`, `finalize`, `tools`, `weaviate-hybrid-search`, etc. |

### What's on the Phoenix instance

| Project | Spans | Expected? |
|---|---|---|
| `retrieval-agent` | 1,648,481 | Should be clean agent traces only |
| `evaluators` | 4,165 | OK (batch eval traces) |
| `glass-box-backend` | 3 | OK (GBBE traces) |
| `default` | 0 | Empty |

---

## Fixes

### Fix 1: Make `create_span()` respect `suppress_tracing()` — eval span leak

**File:** `src/retrieval_agent/observability/spans.py`

**Problem:** `suppress_tracing()` from openinference sets `_SUPPRESS_INSTRUMENTATION_KEY` in the OTEL context. Auto-instrumentors check this key and skip span creation. But `create_span()` uses raw `tracer.start_as_current_span()` which does **not** check it. All `create_span()` callers are evaluation code (confirmed by grep — no non-eval callers exist), so this only leaks eval spans.

**Change:** Add suppression check after the existing `_check_otel()` guard:
```python
try:
    from opentelemetry.context import get_value
    from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY as _SUPPRESS_KEY
    if get_value(_SUPPRESS_KEY):
        yield _NoOpSpan()
        return
except ImportError:
    pass
```

Import pattern has precedent: `evaluators/base.py:43` and `metrics/base.py:192` already use it.

**Risk:** Minimal. Only affects code within `suppress_tracing()` blocks. Falls back safely on ImportError.

---

### Fix 2: Filter bare HTTP method spans + OPTIONS/PROPFIND — HTTPX & CORS noise

**File:** `src/retrieval_agent/observability/client.py`

**Problem:** HTTPX instrumentor's `_get_default_span_name()` returns just the HTTP method (`GET`, `POST`). The existing `_FILTERED_SPAN_HTTP_PREFIXES` checks for `"get http"` patterns that never match.

**Changes:**

1. Add new frozensets (after line 57):
```python
# Bare HTTP method spans from HTTPX client instrumentor.
# _get_default_span_name() returns only the method (e.g. "GET").
# FastAPI server spans always include the route (e.g. "POST /copilot")
# so bare methods are safe to filter unconditionally.
_FILTERED_SPAN_BARE_HTTP_METHODS = frozenset(
    {"get", "post", "put", "patch", "delete", "head"}
)

# HTTP methods that are always noise regardless of context.
# OPTIONS = CORS preflight, PROPFIND = WebDAV probe.
_FILTERED_SPAN_NOISE_METHODS = frozenset({"options", "propfind"})
```

2. Update `_should_filter_span` — **keep existing `str` signature** (no refactoring needed):
```python
def _should_filter_span(span_name: str) -> bool:
    name = span_name.lower()
    if name in _FILTERED_SPAN_EXACT:
        return True
    if any(name.endswith(s) for s in _FILTERED_SPAN_SUFFIXES):
        return True
    if any(name.startswith(p) for p in _FILTERED_SPAN_HTTP_PREFIXES):
        return True
    # Bare HTTP methods from HTTPX client instrumentor
    if name in _FILTERED_SPAN_BARE_HTTP_METHODS:
        return True
    # OPTIONS/PROPFIND: filter both bare ("options") and route-prefixed ("OPTIONS /path")
    name_method = name.split(" ", 1)[0]
    if name_method in _FILTERED_SPAN_NOISE_METHODS:
        return True
    return False
```

**Why unconditional filtering is safe for bare methods:**
- HTTPX client spans: always bare method name (`GET`, `POST`) — these are the noise
- FastAPI server spans: always include route path (`POST /copilot`, `GET /api/internal/query`) — never bare
- Agent/LLM/Tool spans: named after their function (`agent`, `acompletion`, `finalize`) — never an HTTP method

**Why OPTIONS/PROPFIND filter needs `split()`:**
- Bare `OPTIONS` -> caught directly
- `OPTIONS /api/glass-box/tools` -> `name.split()[0]` = `"options"` -> caught
- `POST /copilot` -> `name.split()[0]` = `"post"` -> NOT in `_FILTERED_SPAN_NOISE_METHODS` -> passes through

---

### Fix 3: Expand FastAPI `excluded_urls` — glass-box polling

**File:** `src/retrieval_agent/server.py`

**Change** at line 221:
```python
excluded_urls=(
    "health,"
    "/api/internal/health,"
    "/copilot/health,"
    "/api/glass-box/tools,"
    "/api/glass-box/threads"
),
```

This prevents FastAPI from even creating spans for glass-box polling endpoints. The `excluded_urls` patterns use regex substring matching, so `/api/glass-box/threads` matches `/api/glass-box/threads/{uuid}/state`.

**Note:** `POST /copilot` and `POST /api/internal/query` are NOT affected — they don't match any excluded pattern.

---

### Fix 4: Expand HTTPX URL exclusions — defense-in-depth

**File:** `src/retrieval_agent/observability/client.py`

**Change** at line 336-340:
```python
os.environ[_httpx_exclude_key] = (
    "health,healthz,healthcheck,"
    "/api/v1/schema,/api/v1/documents/categories,"
    "/api/v1/documents/counts_by_category,"
    "/akb-instances,"
    "/api/glass-box/tools"
)
```

This prevents HTTPX from creating spans for known polling URLs. While Fix 2 already catches all bare HTTP method spans at the exporter level, this stops span object allocation entirely — more efficient for high-frequency polling.

---

## Implementation Order

1. **Fix 1** (spans.py) — most isolated, single function, eliminates 9% eval noise
2. **Fix 2** (client.py filter) — biggest impact, eliminates ~63% HTTP noise
3. **Fix 3** (server.py excluded_urls) — one config change, eliminates polling spans
4. **Fix 4** (client.py HTTPX excludes) — defense-in-depth
5. **Tests** — unit tests for the updated `_should_filter_span` and `create_span` suppression

## Files to Modify

| File | Change |
|---|---|
| `src/retrieval_agent/observability/spans.py` | Add `_SUPPRESS_INSTRUMENTATION_KEY` check in `create_span()` |
| `src/retrieval_agent/observability/client.py` | Add `_FILTERED_SPAN_BARE_HTTP_METHODS`, `_FILTERED_SPAN_NOISE_METHODS`, update `_should_filter_span`, expand HTTPX excludes |
| `src/retrieval_agent/server.py` | Expand `excluded_urls` with glass-box routes |

## Verification

1. `make lint` — ruff + mypy clean
2. `make test` — existing unit tests pass
3. Deploy to dev, wait for new traces, re-sample spans:
   ```python
   spans_df = client.get_spans_dataframe(project_name='retrieval-agent', limit=500)
   noise = spans_df[spans_df['span_kind'] == 'UNKNOWN']
   print(f"Noise: {len(noise)/len(spans_df)*100:.0f}%")  # Target: < 10%
   ```
4. Verify legitimate spans still appear: `acompletion`, `agent`, `finalize`, `tools`, `weaviate-hybrid-search`, `POST /copilot`, `POST /api/internal/query`

## Expected Impact

| Metric | Before | After |
|---|---|---|
| Noise ratio | 74% | ~5-10% |
| Span growth rate | ~1.6M+ | Dramatically reduced |
| Phoenix query performance | Slow (timeouts on 500-span queries) | Fast |

Existing 1.6M noisy spans will age out naturally (Phoenix retention policy). No manual cleanup needed.
