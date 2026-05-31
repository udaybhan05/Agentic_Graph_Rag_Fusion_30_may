# Tasks: Fix Trace Pollution

**Input**: Design documents from `/specs/001-fix-trace-pollution/`
**Prerequisites**: plan.md (required), spec.md (required for user stories), research.md, quickstart.md

**Tests**: Included — FR-009 in spec.md explicitly requires unit tests for updated filter logic and `create_span()` suppression.

**Organization**: Tasks are grouped by user story. US1 and US2 are both P1 and fully independent (different files). US3 is P2 and touches `client.py` in a different section than US1.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: Which user story this task belongs to (e.g., US1, US2, US3)
- Include exact file paths in descriptions

---

## Phase 1: Setup

**Purpose**: Verify baseline before making changes

- [x] T001 Run `make lint` and `make test` to confirm clean baseline before changes

**Checkpoint**: Baseline validated — implementation can begin

---

## Phase 2: User Story 1 — Clean Agent Traces (Priority: P1) MVP

**Goal**: Filter bare HTTPX client spans (`GET`, `POST`, etc.) and CORS preflights (`OPTIONS`, `PROPFIND`) from the `retrieval-agent` Phoenix project. Eliminates ~63% of noise.

**Independent Test**: Run `make test` with new `test_span_filtering.py`. Verify `_should_filter_span("GET")` returns `True`, `_should_filter_span("POST /copilot")` returns `False`, `_should_filter_span("OPTIONS")` returns `True`.

### Tests for User Story 1

- [x] T002 [US1] Create test file `tests/unit/test_span_filtering.py` with `_should_filter_span()` tests covering: (1) existing exact matches (`"http send"`, `"http receive"`) still filtered, (2) existing suffix matches (`"GET /path http send"`) still filtered, (3) existing prefix matches (`"get https://example.com"`) still filtered, (4) all 6 bare HTTP methods (`GET/POST/PUT/PATCH/DELETE/HEAD`) filtered, (5) `OPTIONS` bare and with route (`"OPTIONS /api/glass-box/tools"`) filtered, (6) `PROPFIND` bare and with route filtered, (7) legitimate spans pass through: `"POST /copilot"`, `"GET /api/internal/query"`, `"agent"`, `"acompletion"`, `"finalize"`, `"weaviate-hybrid-search"`, (8) case insensitivity (`"get"`, `"Get"`, `"GET"` all filtered). Import `_should_filter_span` from `retrieval_agent.observability.client`.

### Implementation for User Story 1

- [x] T003 [US1] Add `_FILTERED_SPAN_BARE_HTTP_METHODS` frozenset after line 57 in `src/retrieval_agent/observability/client.py` containing `{"get", "post", "put", "patch", "delete", "head"}`. Add comment explaining HTTPX instrumentor naming convention vs FastAPI server spans.

- [x] T004 [US1] Add `_FILTERED_SPAN_NOISE_METHODS` frozenset after the bare methods set in `src/retrieval_agent/observability/client.py` containing `{"options", "propfind"}`. Add comment explaining these are CORS preflights and WebDAV probes.

- [x] T005 [US1] Update `_should_filter_span()` in `src/retrieval_agent/observability/client.py` (currently lines 60-69). After the existing three checks (exact, suffix, prefix), add: (1) bare method check: `if name in _FILTERED_SPAN_BARE_HTTP_METHODS: return True`, (2) noise method check using `name.split(" ", 1)[0]`: `if name_method in _FILTERED_SPAN_NOISE_METHODS: return True`. Keep existing three checks unchanged (FR-008).

- [x] T006 [US1] Run `make lint` and `make test` to validate US1 changes pass. All tests in `test_span_filtering.py` for filter logic should now pass.

**Checkpoint**: Bare HTTP method and CORS/PROPFIND spans are now filtered. `make test` passes. Legitimate spans (`POST /copilot`, `agent`, etc.) still pass through.

---

## Phase 3: User Story 2 — Evaluation Spans Isolated (Priority: P1)

**Goal**: Make `create_span()` respect `suppress_tracing()` so evaluation spans don't leak into the `retrieval-agent` Phoenix project. Eliminates ~9% of noise.

**Independent Test**: Run `make test` with new suppression tests in `test_span_filtering.py`. Verify that `create_span()` yields `_NoOpSpan` when suppression key is active, and creates real spans when it's not.

### Tests for User Story 2

- [x] T007 [US2] Add `create_span()` suppression tests to `tests/unit/test_span_filtering.py` covering: (1) when OTEL suppression key is active, `create_span()` yields a `_NoOpSpan` (mock `opentelemetry.context` to set `_SUPPRESS_INSTRUMENTATION_KEY` to `True`), (2) when suppression key is not set, `create_span()` creates a real span (or falls through to tracer — test that it does NOT yield `_NoOpSpan`), (3) when `_OTEL_AVAILABLE` is `False`, `create_span()` yields `_NoOpSpan` regardless, (4) when `opentelemetry.context` import fails (`ImportError`), `create_span()` falls through gracefully to normal span creation (not `_NoOpSpan` — the suppression check is skipped).

### Implementation for User Story 2

- [x] T008 [US2] Add suppression check to `create_span()` in `src/retrieval_agent/observability/spans.py`. Insert after the `_check_otel()` guard (line 92-95) and before the tracer setup block (line 101): `try: from opentelemetry import context as _otel_ctx; from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY as _SUPPRESS_KEY; if _otel_ctx.get_value(_SUPPRESS_KEY): yield _NoOpSpan(); return; except ImportError: pass`. This uses the same import pattern as `evaluators/base.py:43-46`.

- [x] T009 [US2] Run `make lint` and `make test` to validate US2 changes pass. All suppression tests should now pass.

**Checkpoint**: `create_span()` now respects `suppress_tracing()`. Evaluation spans are suppressed when called within `suppress_tracing()` blocks in `online.py`.

---

## Phase 4: User Story 3 — Polling Endpoints Excluded (Priority: P2)

**Goal**: Exclude glass-box polling endpoints from both FastAPI and HTTPX instrumentation. Eliminates ~2% noise and prevents span object allocation for high-frequency polling.

**Independent Test**: Verify the updated `excluded_urls` string contains `glass-box` patterns. Verify HTTPX exclusion env var includes `/api/glass-box/threads`.

### Tests for User Story 3

- [x] T010 [US3] Add `excluded_urls` safety tests to `tests/unit/test_span_filtering.py` verifying that the new `excluded_urls` string does NOT substring-match legitimate endpoints: (1) `"/copilot"` must NOT be matched, (2) `"/api/internal/query"` must NOT be matched, (3) `"/api/glass-box/tools"` MUST be matched, (4) `"/api/glass-box/threads/abc-123/state"` MUST be matched (via `/api/glass-box/threads` substring). Test is a simple string containment check against the literal `excluded_urls` value.

### Implementation for User Story 3

- [x] T011 [P] [US3] Update FastAPI `excluded_urls` at line 221 in `src/retrieval_agent/server.py`. Change from `"health,/api/internal/health,/copilot/health"` to multi-line string: `"health," "/api/internal/health," "/copilot/health," "/api/glass-box/tools," "/api/glass-box/threads"`. The substring matching ensures `/api/glass-box/threads` catches `/api/glass-box/threads/{uuid}/state`.

- [x] T012 [P] [US3] Update HTTPX exclusion env var at lines 336-340 in `src/retrieval_agent/observability/client.py`. Add `,/api/glass-box/threads` to the existing exclusion string (after `/api/glass-box/tools` which is already there). Result: `"health,healthz,healthcheck," "/api/v1/schema,/api/v1/documents/categories," "/api/glass-box/tools,/api/glass-box/threads"`.

- [x] T013 [US3] Run `make lint` and `make test` to validate US3 changes pass.

**Checkpoint**: Glass-box polling endpoints no longer generate spans at either the FastAPI server or HTTPX client level.

---

## Phase 5: Polish & Cross-Cutting Concerns

**Purpose**: Final validation and cleanup

- [x] T014 Run full `make lint` (ruff + mypy) to verify all changes are clean
- [x] T015 Run full `make test` to verify zero regressions across all unit tests
- [x] T016 Update `docs/observability/trace-pollution-fix.md` status from "Planned" to "Implemented" and add a note about the Fix 4 correction (`/api/glass-box/tools` was already excluded; only `/api/glass-box/threads` was added)

**Note**: SC-006 (span growth rate drops proportionally) is verified post-deployment via quickstart.md — no implementation task needed.

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: No dependencies — baseline validation
- **US1 (Phase 2)**: Depends on Phase 1 — modifies `client.py` (lines 57-69)
- **US2 (Phase 3)**: Depends on Phase 1 — modifies `spans.py` (lines 92-108)
- **US3 (Phase 4)**: Depends on Phase 1 — modifies `server.py` (line 221) and `client.py` (lines 336-340)
- **Polish (Phase 5)**: Depends on all user stories complete

### User Story Dependencies

- **US1 (P1)**: Independent — modifies `client.py` lines 42-69 (filter sets + filter function)
- **US2 (P1)**: Independent — modifies `spans.py` only (different file from US1)
- **US3 (P2)**: Independent — modifies `server.py` line 221 + `client.py` lines 336-340 (different section from US1's changes at lines 42-69)

**US1 and US2 can run fully in parallel** (different files). US3 touches `client.py` in a different region (lines 336-340 vs lines 42-69) so it can also run in parallel with US1, but sequential execution is safer to avoid merge conflicts in the same file.

### Within Each User Story

- Tests written first (T002/T007/T010), then implementation (T003-T005/T008/T011-T012), then validation (T006/T009/T013)
- Each story's tests should fail before implementation and pass after

### Parallel Opportunities

```
Phase 1: T001 (sequential — baseline check)
          │
          ▼
Phase 2+3 (parallel):
  ┌─── US1: T002 → T003 → T004 → T005 → T006
  │
  └─── US2: T007 → T008 → T009

Phase 4: US3: T010 → T011+T012 (parallel, different files) → T013

Phase 5: T014 → T015 → T016 (sequential)
```

---

## Parallel Example: US1 + US2 Simultaneously

```bash
# US1 and US2 can run in parallel since they touch different files:

# Agent 1 (US1 — client.py):
Task: "Create test file tests/unit/test_span_filtering.py with _should_filter_span() tests"
Task: "Add _FILTERED_SPAN_BARE_HTTP_METHODS in src/retrieval_agent/observability/client.py"
Task: "Add _FILTERED_SPAN_NOISE_METHODS in src/retrieval_agent/observability/client.py"
Task: "Update _should_filter_span() in src/retrieval_agent/observability/client.py"

# Agent 2 (US2 — spans.py):
Task: "Add create_span() suppression tests to tests/unit/test_span_filtering.py"
Task: "Add suppression check to create_span() in src/retrieval_agent/observability/spans.py"
```

Note: US1 and US2 both add tests to the same file (`test_span_filtering.py`). If running in parallel, one agent creates the file (T002) and the other appends to it (T007). To avoid conflicts, run T002 first, then T007.

---

## Implementation Strategy

### MVP First (User Story 1 Only)

1. Complete Phase 1: Baseline validation
2. Complete Phase 2: US1 — Filter bare HTTP + CORS spans
3. **STOP and VALIDATE**: `make test` passes, filter logic correct
4. This alone eliminates ~63% of noise — the biggest single improvement

### Incremental Delivery

1. US1 (Phase 2) → 63% noise eliminated → Validate
2. US2 (Phase 3) → +9% noise eliminated (total ~72%) → Validate
3. US3 (Phase 4) → +2% noise eliminated + defense-in-depth → Validate
4. Polish (Phase 5) → Final lint/test/docs

### Single Developer Strategy

Execute phases sequentially: T001 → T002-T006 → T007-T009 → T010-T013 → T014-T016

Total: 16 tasks, ~30-45 minutes for an experienced developer with the plan.

---

## Notes

- All changes are additive — no existing behavior is removed or refactored
- `_FILTERED_SPAN_HTTP_PREFIXES` is kept unchanged (defense-in-depth for URL-prefixed HTTPX spans)
- The test file imports `_should_filter_span` which is a module-private function (prefixed with `_`). This is acceptable for unit tests in this codebase — see `test_litellm_noise_filter.py` which imports `_LiteLLMShutdownFilter`.
- Commit after each user story phase for clean git history
