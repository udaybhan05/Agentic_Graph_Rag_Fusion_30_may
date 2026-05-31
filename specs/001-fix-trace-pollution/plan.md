# Implementation Plan: Fix Trace Pollution

**Branch**: `001-fix-trace-pollution` | **Date**: 2026-04-20 | **Spec**: [spec.md](spec.md)
**Input**: Feature specification from `/specs/001-fix-trace-pollution/spec.md`

## Summary

The `retrieval-agent` Phoenix project on dev has ~1.6M spans, ~74% noise. Four root causes identified and confirmed via code analysis:

1. **HTTPX bare method spans (~44%)**: `_should_filter_span()` expects `"get http..."` prefixes but HTTPX instrumentor emits bare `"GET"`, `"POST"` — filter never triggers.
2. **CORS preflights (~19%)**: `OPTIONS` spans not caught anywhere.
3. **Eval span leaks (~9%)**: `create_span()` bypasses `suppress_tracing()`.
4. **Glass-box polling (~2%)**: Polling endpoints not excluded from instrumentation.

Four targeted fixes across 3 source files + new test file. No API changes, no data model changes.

## Technical Context

**Language/Version**: Python 3.13+
**Primary Dependencies**: OpenTelemetry SDK, OpenInference, Arize Phoenix, FastAPI, HTTPX
**Storage**: N/A (observability pipeline — no persistent storage changes)
**Testing**: pytest via `make test` (unit tests in `tests/unit/`)
**Target Platform**: Linux server (K8s in `ignition-internal` namespace)
**Project Type**: Single project
**Performance Goals**: Reduce noise ratio from 74% to <10% in 500-span samples
**Constraints**: Must not break existing span export; graceful degradation when OTEL not installed
**Scale/Scope**: ~1.6M existing spans aging out; fix targets ongoing span creation rate

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

Constitution is unpopulated template — no project-specific gates defined. No violations possible. Proceeding.

## Project Structure

### Documentation (this feature)

```text
specs/001-fix-trace-pollution/
├── plan.md              # This file
├── research.md          # Phase 0 output (code analysis findings)
├── quickstart.md        # Phase 1 output (verification steps)
└── tasks.md             # Phase 2 output (via /speckit.tasks)
```

### Source Code (files to modify)

```text
src/retrieval_agent/observability/
├── spans.py             # Fix 1: Add suppress_tracing check to create_span()
├── client.py            # Fix 2: Add bare HTTP method + OPTIONS/PROPFIND filters
                         # Fix 4: Expand HTTPX URL exclusions

src/retrieval_agent/
├── server.py            # Fix 3: Expand FastAPI excluded_urls

tests/unit/
├── test_span_filtering.py    # NEW: Tests for _should_filter_span + create_span suppression
```

**Structure Decision**: Existing project structure. All changes are in-place modifications to existing files, plus one new test file following the established `tests/unit/test_*.py` convention.

## Complexity Tracking

No complexity violations — all changes are localized to existing modules.

---

## Fix 1: Make `create_span()` respect `suppress_tracing()`

**File**: `src/retrieval_agent/observability/spans.py`
**Impact**: Eliminates ~9% eval span noise

### Current behavior

`create_span()` (line 67-127) checks `_check_otel()` then goes straight to `tracer.start_as_current_span()`. It does NOT check `_SUPPRESS_INSTRUMENTATION_KEY`. Auto-instrumentors (LiteLLM, LangChain) check this key and skip span creation when `suppress_tracing()` is active — but `create_span()` bypasses it entirely.

All callers are evaluation code: `evaluators/base.py`, `metrics/base.py`, `result_logger.py`, `batch_runner.py`, `model_comparison.py`. No agent/graph/tool code calls `create_span()`.

### Change

Insert a suppression check after the existing `_check_otel()` guard at line 92, before the tracer setup block at line 101:

```python
# After _check_otel() returns True (line 92-95), before tracer setup:
try:
    from opentelemetry import context as _otel_ctx
    from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY as _SUPPRESS_KEY

    if _otel_ctx.get_value(_SUPPRESS_KEY):
        yield _NoOpSpan()
        return
except ImportError:
    pass
```

**Import pattern**: Uses `opentelemetry.context` module (same pattern as `evaluators/base.py:43-46` and `metrics/base.py:192-196`). Falls back on `ImportError` for environments without the OpenInference stack.

**Why `_otel_ctx.get_value()` not `get_value()`**: The existing codebase pattern uses the module reference (`_otel_ctx.set_value(...)`, `_otel_ctx.attach(...)`) rather than importing individual functions. Matches `evaluators/base.py:46`.

### Risk

Minimal. Only affects code running inside `suppress_tracing()` blocks. Normal agent execution (suppression key not set) is completely unaffected. `ImportError` fallback ensures no breakage if the library is missing.

---

## Fix 2: Filter bare HTTP method spans + OPTIONS/PROPFIND

**File**: `src/retrieval_agent/observability/client.py`
**Impact**: Eliminates ~63% noise (44% HTTPX + 19% CORS)

### Current behavior

`_should_filter_span()` (line 60-69) checks three filter sets:
- `_FILTERED_SPAN_EXACT` (line 36): `http send`, `http receive` variants
- `_FILTERED_SPAN_SUFFIXES` (line 39): ` http send`, ` http receive` variants
- `_FILTERED_SPAN_HTTP_PREFIXES` (line 42-57): `get http`, `post http`, etc.

The prefix filter expects patterns like `"get http://..."` but HTTPX instrumentor emits bare `"GET"`, `"POST"` — zero matches. No filter catches `OPTIONS` or `PROPFIND`.

### Changes

**Add two new frozensets** after line 57:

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

**Update `_should_filter_span()`** — add two checks after the existing three:

```python
def _should_filter_span(span_name: str) -> bool:
    """Check if a span should be filtered based on its name."""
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

### Why this is safe

| Span source | Name format | Affected by bare method filter? | Affected by noise method filter? |
| ----------- | ----------- | ------------------------------- | -------------------------------- |
| HTTPX client | `GET`, `POST` (bare) | Yes — filtered (intended) | No |
| FastAPI server | `POST /copilot`, `GET /api/internal/query` | No — contains space+route | No — `split()[0]` = `post`, not in noise set |
| Agent/LLM/Tool | `agent`, `acompletion`, `finalize` | No — not HTTP methods | No |
| CORS preflight | `OPTIONS` or `OPTIONS /path` | No — not in bare set | Yes — `split()[0]` = `options` (intended) |

### Existing filters preserved

The three existing checks (`_FILTERED_SPAN_EXACT`, `_FILTERED_SPAN_SUFFIXES`, `_FILTERED_SPAN_HTTP_PREFIXES`) remain unchanged. `_FILTERED_SPAN_HTTP_PREFIXES` still serves a purpose: a span named `"get http://localhost:8000/..."` has `name = "get http://..."` which does NOT match the bare set (`"get"` ≠ `"get http://..."`), but DOES match the prefix set (`"get http"`). Both filter sets are needed — they catch different span naming patterns.

---

## Fix 3: Expand FastAPI `excluded_urls`

**File**: `src/retrieval_agent/server.py`
**Impact**: Eliminates ~2% glass-box polling noise at the instrumentation level

### Current behavior

Line 221:
```python
excluded_urls="health,/api/internal/health,/copilot/health",
```

Glass-box polling endpoints (`/api/glass-box/tools`, `/api/glass-box/threads/{uuid}/state`) are not excluded.

### Change

```python
excluded_urls=(
    "health,"
    "/api/internal/health,"
    "/copilot/health,"
    "/api/glass-box/tools,"
    "/api/glass-box/threads"
),
```

`excluded_urls` uses regex substring matching, so `/api/glass-box/threads` matches `/api/glass-box/threads/{uuid}/state`.

### Safety

`POST /copilot` and `POST /api/internal/query` are not affected — they don't contain `glass-box` in the URL.

---

## Fix 4: Expand HTTPX URL exclusions

**File**: `src/retrieval_agent/observability/client.py`
**Impact**: Defense-in-depth for glass-box polling (prevents span object allocation)

### Current behavior

Lines 336-340:
```python
os.environ[_httpx_exclude_key] = (
    "health,healthz,healthcheck,"
    "/api/v1/schema,/api/v1/documents/categories,"
    "/api/glass-box/tools"
)
```

Note: `/api/glass-box/tools` is already excluded. `/api/glass-box/threads` is NOT.

### Change

Add `/api/glass-box/threads` (the missing endpoint):

```python
os.environ[_httpx_exclude_key] = (
    "health,healthz,healthcheck,"
    "/api/v1/schema,/api/v1/documents/categories,"
    "/api/glass-box/tools,/api/glass-box/threads"
)
```

### Note on the suggestion doc error

The original suggestion doc (`docs/observability/trace-pollution-fix.md`) also proposed adding `/api/v1/documents/counts_by_category` and `/akb-instances`. These weren't identified in the noise sample and aren't part of the current problem. If they generate noise in the future, they can be added then. Keeping the change minimal.

---

## Fix 5: Unit Tests

**File**: `tests/unit/test_span_filtering.py` (NEW)

### Test coverage plan

**`_should_filter_span()` tests:**

| Test case | Input | Expected |
| --------- | ----- | -------- |
| Existing exact match | `"http send"` | True (filtered) |
| Existing suffix match | `"GET /path http send"` | True (filtered) |
| Existing prefix match | `"get https://example.com"` | True (filtered) |
| Bare HTTP method — GET | `"GET"` | True (filtered) |
| Bare HTTP method — POST | `"POST"` | True (filtered) |
| Bare HTTP method — all 6 | `GET/POST/PUT/PATCH/DELETE/HEAD` | True (filtered) |
| OPTIONS bare | `"OPTIONS"` | True (filtered) |
| OPTIONS with route | `"OPTIONS /api/glass-box/tools"` | True (filtered) |
| PROPFIND bare | `"PROPFIND"` | True (filtered) |
| PROPFIND with route | `"PROPFIND /path"` | True (filtered) |
| Legitimate: POST /copilot | `"POST /copilot"` | False (kept) |
| Legitimate: GET /api/internal/query | `"GET /api/internal/query"` | False (kept) |
| Legitimate: agent span | `"agent"` | False (kept) |
| Legitimate: acompletion | `"acompletion"` | False (kept) |
| Legitimate: weaviate-hybrid-search | `"weaviate-hybrid-search"` | False (kept) |
| Case insensitivity | `"get"`, `"Get"`, `"GET"` | All True |

**`create_span()` suppression tests:**

| Test case | Setup | Expected |
| --------- | ----- | -------- |
| Normal operation (no suppression) | OTEL available, no suppression key | Real span created |
| Suppressed | OTEL available, suppression key active | `_NoOpSpan` yielded |
| OTEL unavailable | `_OTEL_AVAILABLE = False` | `_NoOpSpan` yielded |
| Import error on suppression check | Mock `ImportError` on context import | Falls through to normal span creation |

**Test approach**: Direct unit tests (no Phoenix/OTEL infrastructure needed). Mock `_OTEL_AVAILABLE` and OTEL context for `create_span` tests. Direct function calls for `_should_filter_span`.

---

## Implementation Order

| Order | Fix | File | Impact | Risk |
| ----- | --- | ---- | ------ | ---- |
| 1 | Fix 1: `create_span()` suppression | `spans.py` | 9% noise | Minimal — isolated function |
| 2 | Fix 2: Bare HTTP + OPTIONS/PROPFIND filter | `client.py` | 63% noise | Low — additive filter rules |
| 3 | Fix 3: FastAPI `excluded_urls` | `server.py` | 2% noise | Minimal — config change |
| 4 | Fix 4: HTTPX URL exclusions | `client.py` | Defense-in-depth | Minimal — env var addition |
| 5 | Fix 5: Unit tests | `test_span_filtering.py` | Test coverage | None |

**Validation after each fix**: `make lint` + `make test`

---

## Post-Phase 1 Constitution Re-check

Constitution is unpopulated template. No gates to re-evaluate. No violations.
