# Research: Fix Trace Pollution

**Phase 0 output** — All unknowns resolved via direct code analysis. No external research needed.

## R1: HTTPX Instrumentor Span Naming

**Decision**: HTTPX instrumentor emits bare HTTP method names (`GET`, `POST`), not URL-prefixed names.

**Rationale**: Confirmed by reading `client.py:42-57` — the existing `_FILTERED_SPAN_HTTP_PREFIXES` filter expects `"get http..."` patterns. The 500-span sample on dev shows spans named just `"GET"`, `"POST"`. The comment on line 40 even says "outbound HTTP calls (e.g., `POST http://localhost:8000/...`)" — this comment is wrong; the actual HTTPX instrumentor's `_get_default_span_name()` returns only the method.

**Alternatives considered**: None — this is a fact about the instrumentor behavior, not a design choice.

## R2: `create_span()` Suppression Gap

**Decision**: `create_span()` must check `_SUPPRESS_INSTRUMENTATION_KEY` before creating spans.

**Rationale**: Confirmed by reading `spans.py:92-110`. The function checks `_check_otel()` but has no suppression check. All callers are evaluation code (confirmed by grep — `evaluators/base.py`, `metrics/base.py`, `result_logger.py`, `batch_runner.py`, `model_comparison.py`). The import pattern `from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY` is established in `evaluators/base.py:43` and `metrics/base.py:192`.

**Alternatives considered**:
- Move suppression check into each caller: Rejected — DRY violation; `create_span()` is the right place since it's the span creation point.
- Wrap `create_span()` callers in additional suppression: Rejected — they're already inside `suppress_tracing()` blocks in `online.py:257` and `online.py:336`; the bug is that `create_span()` ignores it.

## R3: FastAPI `excluded_urls` Format

**Decision**: `excluded_urls` uses comma-separated substring matching (regex).

**Rationale**: Confirmed from `server.py:221`. Pattern `/api/glass-box/threads` will match `/api/glass-box/threads/{uuid}/state` via substring. This is standard OpenTelemetry FastAPI instrumentor behavior.

**Alternatives considered**: None — this is the standard mechanism.

## R4: HTTPX Exclusion Current State

**Decision**: `/api/glass-box/tools` is already excluded in HTTPX config. Only `/api/glass-box/threads` needs adding.

**Rationale**: Confirmed by reading `client.py:336-340`. The suggestion doc (`docs/observability/trace-pollution-fix.md`) incorrectly implies `/api/glass-box/tools` is new — it's already present.

**Alternatives considered**:
- Add `/api/v1/documents/counts_by_category` and `/akb-instances` (per suggestion doc): Rejected for now — not identified in the noise sample. Can be added later if needed.

## R5: Bare HTTP Method Filter Safety

**Decision**: Unconditional filtering of bare HTTP methods (`get`, `post`, `put`, `patch`, `delete`, `head`) is safe.

**Rationale**: Three span sources confirmed:
- HTTPX client: Always bare method (these ARE the noise)
- FastAPI server: Always `METHOD /route` (never bare — includes the path)
- Agent/LLM/Tool: Named after function (`agent`, `acompletion`, `finalize`, `weaviate-hybrid-search`)

No current or planned span names collide with bare HTTP methods. The risk of a future tool named `"get"` is addressed by documenting the filter behavior.

**Alternatives considered**:
- Filter only spans with specific `span_kind`: Rejected — `span_kind` is not reliably set across all instrumentors; name-based filtering is simpler and more consistent with existing filter patterns.

## R6: OPTIONS/PROPFIND Filter with `split()`

**Decision**: Use `name.split(" ", 1)[0]` to catch both bare `OPTIONS` and route-prefixed `OPTIONS /path`.

**Rationale**: `OPTIONS` can appear as bare method or with route. `split(" ", 1)[0]` extracts the method part. For `POST /copilot`, `split()[0]` = `post` which is NOT in `_FILTERED_SPAN_NOISE_METHODS`, so legitimate spans pass through.

**Alternatives considered**:
- Add `OPTIONS` to bare method set + add `OPTIONS /` prefix: Would work but requires two checks. `split()` approach is one check that handles both forms.
