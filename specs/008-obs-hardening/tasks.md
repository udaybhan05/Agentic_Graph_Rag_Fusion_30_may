# Tasks: Observability Platform Hardening

**Input**: Design documents from `/specs/008-obs-hardening/`
**Prerequisites**: plan.md ✅ spec.md ✅ research.md ✅ data-model.md ✅ contracts/ ✅ quickstart.md ✅

**Tests**: Unit tests are included for all new utilities and behaviour-changing fixes (required by spec acceptance criteria SC-001 through SC-014).

**Organization**: Tasks grouped by user story, ordered by priority (P1 → P2 → P3). No new project structure needed — all changes are within existing modules.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no blocking dependencies)
- **[Story]**: Which user story this task belongs to (US1–US9)

---

## Phase 1: Setup (Shared Foundation Utilities)

**Purpose**: Create new standalone files that multiple user stories depend on. No existing code changes yet.

- [X]T001 [P] Create `src/retrieval_agent/observability/url_utils.py` with `strip_otlp_path(url: str) -> str` — strips `/v1/traces` suffix only when present (FR-002)
- [X]T002 [P] Create `tests/unit/test_url_utils.py` — 5 edge-case tests: with suffix, without, no path, empty string, mid-path (FR-002, SC-009)
- [X]T003 [P] Create `src/retrieval_agent/evaluation/context_utils.py` with `extract_contexts(tool_output: str) -> list[str]` — extracted from `TraceFetcher._extract_contents_from_tool_output`; handles flat-list, wrapped-dict, nested-JSON formats (FR-012)
- [X]T004 [P] Create `tests/unit/test_context_utils.py` — tests for flat list, wrapped dict, nested JSON, empty input, unparseable input (FR-012, SC-003)

**Checkpoint**: Two new utility modules with passing tests. Zero changes to existing code.

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: State and config field additions that US2 and US4 depend on.

**⚠️ CRITICAL**: US2 (T013, T019) and US4 (T026–T027) cannot be completed until this phase is done.

- [X]T005 Add `llm_timeout_occurred: bool = False` field to `RetrievalState` in `src/retrieval_agent/graph/state.py` with last-write-wins reducer (FR-026 prerequisite)
- [X]T006 Add `eval_project_name: str = "retrieval-agent-eval"` field to `EvalSettings` in `src/retrieval_agent/evaluation/config.py` (FR-023 prerequisite)
- [X]T007 Add `eval_project_name: retrieval-agent-eval` entry to `configs/evaluation.yaml` (FR-023 prerequisite)

**Checkpoint**: Foundation ready — all user story phases can now proceed.

---

## Phase 3: User Story 1 — Evaluation Scores Reliably Reach Phoenix (Priority: P1) 🎯 MVP

**Goal**: Fix the broken Phoenix annotation client so all five metric types are written to Phoenix after batch evaluation.

**Independent Test**: Run `python scripts/run_batch_evaluation.py --hours 1` against a Phoenix instance with ≥5 recent traces. Open Phoenix → Evaluations tab on any span → all five metric types must appear.

- [X]T008 [US1] Fix `_get_phoenix_client()` in `src/retrieval_agent/observability/scoring.py` — change `Client(endpoint=endpoint)` to `Client(base_url=endpoint)` (FR-001)
- [X]T009 [US1] Rename `log_evaluation` parameter `trace_id` → `span_id` in `src/retrieval_agent/observability/scoring.py`; update internal call to `add_evaluation(span_id=span_id, ...)` (FR-003)
- [X]T010 [US1] Update all callers of `log_evaluation` to use keyword `span_id=` — search `src/retrieval_agent/evaluation/result_logger.py` and any other callers (FR-003)
- [X]T011 [US1] Fix `get_annotations()` in `src/retrieval_agent/observability/scoring.py` to use the correct Phoenix client API `client.spans.get_span_annotations(span_ids=[span_id], project_identifier=...)` (FR-004)
- [X]T012 [US1] Create `tests/unit/test_scoring.py` — verify `log_evaluation` accepts `span_id` kwarg; verify it does NOT accept `trace_id` positional (FR-003, SC-001)

**Checkpoint**: Annotation write path is correct. Running batch eval writes scores to Phoenix spans (not trace IDs).

---

## Phase 4: User Story 2 — Latency, Tokens, Confidence, and Error Signals Are Filterable (Priority: P1)

**Goal**: Move all KPI values from custom events to filterable Phoenix span attributes on the finalize span.

**Independent Test**: Submit a query; open Phoenix; filter using `retrieval_agent.execution.total_latency_ms` — must return the trace. All 8 new attributes (see data-model.md) must be present on the finalize span.

- [X]T013 [US2] Add `feature.model_driven_planner_enabled` attribute to the `add_node_attributes("agent", ...)` call in `src/retrieval_agent/graph/nodes/agent.py` — read `graph_cfg_attrs.model_driven_planner_enabled` (FR-010)
- [X]T014 [US2] Record `llm_timeout_occurred: True` in the return dict of the `TimeoutError` branch in `src/retrieval_agent/graph/nodes/agent.py` — add to `_make_result(...)` return or directly in the except block; do after T013 (same file) (FR-026)
- [X]T015 [US2] Replace `adispatch_custom_event("execution_meta", ...)` with span attribute calls in `src/retrieval_agent/graph/nodes/finalize.py` — write `total_latency_ms`, `retrieval_latency_ms`, `generation_latency_ms`, `input_tokens`, `output_tokens` as span attributes via `add_node_attributes("finalize", ...)` (FR-006, FR-007)
- [X]T016 [US2] Add `confidence_score` float span attribute to `add_node_attributes("finalize", ...)` in `src/retrieval_agent/graph/nodes/finalize.py` — emit as numeric float alongside existing confidence label string (FR-008)
- [X]T017 [US2] Fix model identity in `src/retrieval_agent/graph/nodes/finalize.py` — read `model_override` from `config.get("configurable", {}).get("model_override")`; use it for `model_id` in `ExecutionMeta` and for `settings_key` in `compute_hash` when active (FR-009)
- [X]T018 [US2] Fix `prompt_hash` in `src/retrieval_agent/graph/nodes/finalize.py` — per plan.md Decision 5: import `_build_system_prompt` from `graph.nodes.agent` (or wherever it lives) and call it with `(state, tools=[], registry=registry, planner_guidance="")` to render the actual system prompt content, then pass the rendered string to `compute_hash()`. Do NOT hash a static constant like `AGENT_SYSTEM_PROMPT` — the hash must reflect the rendered content so it changes when prompt copy changes. (FR-011, SC-006)
- [X]T019 [US2] Add `tool_error_count` span attribute in `src/retrieval_agent/graph/nodes/finalize.py` — count `ToolMessage` items in `state["messages"]` where `getattr(msg, "status", None) == "error"`; emit as int via `add_node_attributes("finalize", ...)` (FR-025)
- [X]T020 [US2] Add `llm_timeout_occurred` span attribute in `src/retrieval_agent/graph/nodes/finalize.py` — read `state.get("llm_timeout_occurred", False)`; emit as bool via `add_node_attributes("finalize", ...)` (FR-026)
- [X]T052 [P] [US2] Create `tests/unit/test_finalize_attrs.py` — unit tests for finalize node span attribute emission with a mocked state: (a) `tool_error_count` is `0` with no error-status messages; (b) `tool_error_count` is `2` with two error-status `ToolMessage` items; (c) `llm_timeout_occurred` defaults to `False`; (d) `llm_timeout_occurred` is `True` when `state["llm_timeout_occurred"]` is `True`; (e) `confidence_score` is emitted as a `float`; (f) `model_override` is used in `model_id` when present in configurable (FR-008, FR-009, FR-025, FR-026, SC-013, SC-014)
- [X]T053 [P] [US2] Create `tests/unit/test_agent_attrs.py` — unit tests for agent node: (a) `feature.model_driven_planner_enabled` is emitted as a `bool` span attribute; (b) state field `llm_timeout_occurred` is set to `True` when agent LLM raises `TimeoutError` (FR-010, FR-026)

**Checkpoint**: Finalize span has all 8 new attributes. `model_override` runs produce correct model in Phoenix. Prompt hash changes when `AGENT_SYSTEM_PROMPT` changes.

---

## Phase 5: User Story 3 — Online and Batch Evaluation Produce Comparable Scores (Priority: P2)

**Goal**: Both paths use identical context extraction so faithfulness scores are within ±10%.

**Independent Test**: Run the same query live then run batch eval on its trace. Context inputs to faithfulness metric must be identical plain text strings.

- [X]T021 [P] [US3] Replace `TraceFetcher._extract_contents_from_tool_output` call sites in `src/retrieval_agent/evaluation/trace_fetcher.py` to use `context_utils.extract_contexts()` instead — import from `evaluation.context_utils` (FR-012)
- [X]T022 [P] [US3] Replace `_extract_rag_sample` context extraction in `src/retrieval_agent/evaluation/online.py` — replace raw `msg.content` append with `context_utils.extract_contexts(msg.content)` for each `ToolMessage` (FR-012)
- [X]T023 [US3] Remove `phoenix_evaluators` and `ragas_metrics` fields from `OnlineEvalConfig` in `src/retrieval_agent/core/config.py` — **do AFTER T024** (T024 removes the reads of these fields from online.py first; T023 then removes the source fields; implement both in the same commit to avoid a broken intermediate state) (FR-024)
- [X]T024 [US3] Update `run_online_evaluation` in `src/retrieval_agent/evaluation/online.py` to accept `eval_settings: EvalSettings` as a required keyword argument; read `eval_settings.metrics.phoenix` and `eval_settings.metrics.ragas` — removing the per-request reads from `OnlineEvalConfig.phoenix_evaluators`/`ragas_metrics`. Do NOT fall back to empty lists — a missing `eval_settings` should raise `TypeError` at call time, preventing silent no-op evaluation. Also remove any now-unused `phoenix_evaluators`/`ragas_metrics` reads from the existing function body. (FR-024)
- [X]T025 [US3] Update the existing call site in `src/retrieval_agent/api/routes/query.py:318` — the current call is `run_online_evaluation(eval_sample, online_eval_config, "retrieval-agent")`. Change to `run_online_evaluation(eval_sample, online_eval_config, eval_settings=get_eval_settings())`, removing the now-unused `"retrieval-agent"` positional argument (the project name is now read from `eval_settings.eval_project_name`). Import `get_eval_settings` if not already imported. (FR-024)

**Checkpoint**: Online and batch eval pass the same list of evaluator/metric types from `evaluation.yaml`. Context strings are clean prose in both paths.

---

## Phase 6: User Story 4 — Production Traces Free of Eval Infrastructure Noise (Priority: P2)

**Goal**: All evaluation spans route to `retrieval-agent-eval` project; zero `log_results_batch` spans in production.

**Independent Test**: Submit several queries with online eval enabled. Open `retrieval-agent` project in Phoenix. Filter spans named `log_results_batch` — must return zero results.

- [X]T026 [US4] Wrap `result_logger.log_results_batch(...)` call in `src/retrieval_agent/evaluation/online.py` with `suppress_tracing()` context manager (FR-013)
- [X]T054 [P] [US4] Create `tests/unit/test_online_suppression.py` — unit test verifying `suppress_tracing()` wraps the `log_results_batch` call: mock `suppress_tracing` and assert it is entered before `ResultLogger.log_results_batch` is invoked (FR-013, SC-004)
- [X]T055 [US4] Modify `register_tracing()` in `src/retrieval_agent/observability/client.py` — add `project_name: str | None = None` as a keyword-only argument; when provided, use it as the Phoenix project name for that call instead of `config.project_name` from main Settings (FR-023). **Must be done before T027 and T028**, which call `register_tracing(project_name=...)`.
- [X]T027 [P] [US4] Update `scripts/run_batch_evaluation.py` — call `register_tracing(project_name=get_eval_settings().eval_project_name)` instead of bare `register_tracing()` before any spans are emitted (FR-023)
- [X]T028 [P] [US4] Update `scripts/golden_query_suite.py` — call `register_tracing(project_name=get_eval_settings().eval_project_name)` instead of bare `register_tracing()` (FR-023)

**Checkpoint**: Batch eval and golden suite spans appear in `retrieval-agent-eval`. Production project is clean.

---

## Phase 7: User Story 5 — Health Check Filter Does Not Block Legitimate Queries (Priority: P2)

**Goal**: "What health insurance benefits are available?" passes the filter; "ping" and "health" are blocked.

**Independent Test**: Confirm via unit test and manual run — see quickstart.md for detail.

- [X]T029 [US5] Fix health-check filter in `src/retrieval_agent/evaluation/trace_fetcher.py` `_should_include_span` — change from substring `in` check to exact match: `strip().lower()` of input must be in `{p.lower() for p in config.health_check_patterns}` (FR-014)
- [X]T030 [US5] Ensure `health_check_patterns` in `configs/evaluation.yaml` contains exactly `["ping", "health", "healthcheck", "status"]` (the full required probe set from FR-014). Add any missing entries — do not assume any are already present. (FR-014)
- [X]T031 [US5] Create `tests/unit/test_health_filter.py` — verify "health insurance benefits" passes; verify "ping", "health", "healthcheck", "status" are filtered; verify "PING" (uppercase) is filtered (FR-014, SC-010)

**Checkpoint**: Natural-language queries containing "health" are no longer incorrectly excluded from evaluation.

---

## Phase 8: User Story 6 — CI Golden Suite Enforces Quality Gates (Priority: P2)

**Goal**: Suite exits non-zero with a gate-specific message when pass ratio or p95 latency thresholds are exceeded.

**Independent Test**: Set `golden_pass_ratio_min=1.0` in evaluation.yaml and introduce a known-failing query. Suite must exit non-zero with "GATE FAILED: pass_ratio" in the message.

- [X]T032 [US6] Add gate enforcement block in `scripts/golden_query_suite.py` `main()` — after results are collected, load `AcceptanceGatesConfig` from `get_eval_settings()`; check pass ratio; check LRA p95 latency; exit non-zero with gate name in message on failure (FR-015)
- [X]T033 [US6] Create `tests/unit/test_golden_gates.py` — unit tests for gate logic: pass ratio above threshold (exit 0), pass ratio below (exit 1 with message), p95 latency above threshold (exit 1), all thresholds met (exit 0) (FR-015, SC-005)

**Checkpoint**: CI will detect latency regressions and confidence degradation automatically.

---

## Phase 9: User Story 7 — Direct-Response LRA Queries Pass the Golden Suite (Priority: P2)

**Goal**: A golden entry with `direct` tool path and correct answer passes even with empty sources.

**Independent Test**: Add one golden case with `expected_tool_path="direct"` and empty sources. Run suite — must pass.

- [X]T034 [US7] Add `expected_tool_path: str = "domain"` field to `SuiteCase` dataclass in `scripts/golden_query_suite.py` (FR-016)
- [X]T035 [US7] Fix `_eval_lra` in `scripts/golden_query_suite.py` — add `expected_tool_path: str = "domain"` parameter; skip `source_count == 0` failure when `expected_tool_path == "direct"`; callers pass via lambda closure (FR-016)
- [X]T036 [US7] Create `tests/unit/test_eval_lra_direct.py` — verify `_eval_lra` passes with empty sources when `expected_tool_path="direct"`; verify it fails with empty sources when `expected_tool_path="domain"` (FR-016, SC-005)

**Checkpoint**: False CI failures from valid direct-response queries are eliminated.

---

## Phase 10: User Story 8 — Phoenix URL Normalization Is Centralized (Priority: P3)

**Goal**: All four components that strip `/v1/traces` call `strip_otlp_path()` from `url_utils`; no independent implementations remain.

**Independent Test**: Search codebase for `"/v1/traces"` — must find zero occurrences outside `url_utils.py` and its tests.

- [X]T037 [P] [US8] Update `src/retrieval_agent/observability/scoring.py` `_get_phoenix_client()` — replace inline `rsplit("/v1/traces", 1)[0]` with `from .url_utils import strip_otlp_path; endpoint = strip_otlp_path(endpoint)` (FR-002)
- [X]T038 [P] [US8] Update `src/retrieval_agent/evaluation/trace_fetcher.py` `__init__` or `_get_client` — replace any inline URL normalization with `strip_otlp_path()` imported from `observability.url_utils` (FR-002)
- [X]T039 [P] [US8] Update `src/retrieval_agent/evaluation/result_logger.py` — replace any inline URL normalization with `strip_otlp_path()` (FR-002)
- [X]T040 [P] [US8] Update `src/retrieval_agent/datasets/phoenix_uploader.py` — replace the inline `replace("/v1/traces", "").rstrip("/")` URL normalization in `_get_base_url()` (or equivalent method) with `from retrieval_agent.observability.url_utils import strip_otlp_path` and call `strip_otlp_path(url)` (FR-002, US-8 SC-4). Acceptance: `grep -r '"/v1/traces"' src/` returns zero matches outside url_utils.py and its tests.

**Checkpoint**: `grep -r '"/v1/traces"' src/` returns zero matches outside url_utils.py.

---

## Phase 11: User Story 9 — Dead Code and Broken Defaults Are Removed (Priority: P3)

**Goal**: Three dead attribute extractors removed; `gpt-5.2` default replaced; lock ordering fixed; noop context managers work for both sync and async.

**Independent Test**: `python -c "from retrieval_agent.observability import extract_orchestrator_attrs"` must raise `ImportError`. Model comparison with default config must not fail with model-not-found.

- [X]T041 [P] [US9] Remove `extract_orchestrator_attrs`, `extract_retrieve_attrs`, `extract_fuse_attrs` function bodies from `src/retrieval_agent/observability/decorators.py` (FR-005)
- [X]T042 [P] [US9] Remove the three dead extractors from imports and `__all__` in `src/retrieval_agent/observability/__init__.py` (FR-005)
- [X]T043 [P] [US9] Fix `ModelsConfig.generation` default in `src/retrieval_agent/evaluation/config.py` — replace `"gpt-5.2"` with `"vertex_ai/gemini-2.5-pro"` (FR-017)
- [X]T044 [P] [US9] Fix `TraceFetcher._get_client()` in `src/retrieval_agent/evaluation/trace_fetcher.py` — acquire `self._client_lock` before the `if self._client is None` check; re-check inside lock (double-checked locking, FR-019)
- [X]T045 [P] [US9] Fix `using_session()` noop in `src/retrieval_agent/observability/decorators.py` — replace `@asynccontextmanager` noop with a class implementing `__enter__`/`__exit__` AND `__aenter__`/`__aexit__` so both `with using_session(...)` and `async with using_session(...)` work (FR-020)
- [X]T046 [P] [US9] Fix `using_user()` noop in `src/retrieval_agent/observability/decorators.py` — same dual-protocol noop class as T045 (FR-020)
- [X]T047 [US9] Cache `EvaluatorFactory` and `MetricFactory` instances at module level in `src/retrieval_agent/evaluation/online.py` using module-level `_evaluator_factory`/`_metric_factory` singletons initialized on first use; remove per-request factory creation (FR-021)
- [X]T048 [US9] Verify `run_online_evaluation` top-level `except Exception` in `src/retrieval_agent/evaluation/online.py` catches all exceptions from Phoenix connectivity failures including those from the `suppress_tracing` block; add explicit try/except around `ResultLogger` instantiation and annotation write if not already covered (FR-022)

**Checkpoint**: Dead exports are gone. `gpt-5.2` default is replaced. Lock is safe. Noop managers work sync and async.

---

## Phase 12: Polish & Cross-Cutting Concerns

**Purpose**: Documentation update, lint/type checks, final validation.

- [X]T049 Add `workflow_state.py` to the Evaluation Pipeline section of the file map in `CLAUDE.md` (FR-018)
- [X]T050 [P] Run `make lint` (ruff + mypy) and fix any type errors or lint violations introduced by the changes
- [X]T051 Run `make test` and confirm all unit tests pass — pay special attention to `test_workflow_state.py` (must remain unchanged and passing)

**Manual / Integration-only SC verification** (no automated tasks — verify post-deploy):

| SC | How to verify |
|----|--------------|
| SC-002 | Submit query; open Phoenix; confirm `total_latency_ms`, `input_tokens`, `confidence_score` etc. present on finalize span |
| SC-003 | Run same query live + batch eval; compare faithfulness scores — must be within ±10% |
| SC-004 | Submit queries with online eval on; open production Phoenix; filter `log_results_batch` — must be zero |
| SC-006 | Change a line in the system prompt; submit query; confirm `prompt_hash` differs from previous trace |
| SC-007 | Run model comparison with `model_override`; confirm Phoenix span shows override model, not YAML default |
| SC-011 | Run golden suite; open production Phoenix; zero spans from the suite scripts (agent spans exempt — GKE config out of scope) |
| SC-012 | Change `metrics.phoenix` in `evaluation.yaml`; run both online eval and batch eval; confirm both use updated list |
| SC-013 | Submit query with a tool failure; filter `tool_error_count > 0` in Phoenix — must return trace |
| SC-014 | Simulate LLM timeout; confirm `llm_timeout_occurred = True` on finalize span |

**Checkpoint**: All 54 tasks complete. Lint clean. All unit tests green. Manual SC checklist reviewed.

---

## Dependencies & Execution Order

### Phase Dependencies

```
Phase 1 (Setup)            → No dependencies — start immediately [T001–T004]
Phase 2 (Foundational)     → No dependencies — can run in parallel with Phase 1 [T005–T007]
Phase 3 (US1, P1)          → Depends on nothing from Phase 1/2 [T008–T012]
Phase 4 (US2, P1)          → Depends on T005 (llm_timeout_occurred state field) [T013–T020]
Phase 5 (US3, P2)          → Depends on T003 (context_utils.py) [T021–T025]
Phase 6 (US4, P2)          → Depends on T006 (eval_project_name) [T026–T028]
Phase 7 (US5, P2)          → No blocking dependencies [T029–T031]
Phase 8 (US6, P2)          → Depends on T006 (eval_project_name via EvalSettings) [T032–T033]
Phase 9 (US7, P2)          → No blocking dependencies [T034–T036]
Phase 10 (US8, P3)         → Depends on T001 (url_utils.py) and T008 (scoring.py touched) [T037–T040]
Phase 11 (US9, P3)         → No blocking dependencies [T041–T048]
Phase 12 (Polish)          → Depends on all prior phases [T049–T051]
```

### User Story Dependencies

| Story | Priority | Depends On | Independently Testable |
|-------|----------|------------|----------------------|
| US1 | P1 | Nothing | Yes |
| US2 | P1 | T005 (Phase 2) | Yes |
| US3 | P2 | T003 (Phase 1) | Yes |
| US4 | P2 | T006 (Phase 2), T026/T028 (same phase) | Yes |
| US5 | P2 | Nothing | Yes |
| US6 | P2 | T006 (Phase 2) | Yes |
| US7 | P2 | Nothing | Yes |
| US8 | P3 | T001 (Phase 1), T008 (US1 touched scoring.py) | Yes |
| US9 | P3 | Nothing | Yes |

### Parallel Opportunities

**Within Phase 1**: T001+T002 can run in parallel with T003+T004
**Within Phase 2**: T005, T006, T007 are all independent
**Within Phase 4 (US2)**: T013 then T014 are sequential (same file, agent.py); T015–T020 (finalize.py) are sequential on the same file
**Within Phase 10 (US8)**: T037, T038, T039, T040 are all different files — full parallel
**Within Phase 11 (US9)**: T041–T046 all touch different files — full parallel; T047–T048 touch same file (online.py) — sequential

---

## Execution Example: User Story 2

```text
# Sequential (same file, agent.py):
T013 → T014

# Sequential (same file, finalize.py):
T015 → T016 → T017 → T018 → T019 → T020
```

## Parallel Example: User Story 9

```text
# All independent (different files):
T041: decorators.py — remove function bodies
T042: __init__.py — remove exports
T043: config.py — fix ModelsConfig default
T044: trace_fetcher.py — fix lock ordering
T045: decorators.py — fix using_session noop (same file as T041, do after)
T046: decorators.py — fix using_user noop (same file as T045)
T047: online.py — cache factories
T048: online.py — verify exception handling (same file as T047)
```

---

## Implementation Strategy

### MVP First (P1 User Stories Only)

1. Complete Phase 1 + Phase 2 (foundation, ~2h)
2. Complete Phase 3 (US1 — Phoenix annotation fix, ~1h)
3. **STOP**: Verify batch eval writes scores to Phoenix ✓
4. Complete Phase 4 (US2 — KPI span attributes, ~2h)
5. **STOP**: Verify all 8 attributes filterable in Phoenix ✓

### Incremental Delivery (All Stories)

1. Setup + Foundational → P1 stories → Deploy/validate
2. P2 stories (US3–US7) in any order — all independently testable
3. P3 stories (US8–US9) — cleanup sprint
4. Polish phase

### Single-Developer Sequence

Optimal sequential order: T001 → T003 → T005 → T006 → T007 → T002 → T004 → T008 → T009 → T010 → T011 → T012 → T013 → T014 → T052 → T053 → T015 → T016 → T017 → T018 → T019 → T020 → T021 → T022 → T024 → T023 → T025 → T026 → T054 → T027 → T028 → T029 → T030 → T031 → T032 → T033 → T034 → T035 → T036 → T037 → T038 → T039 → T040 → T041 → T042 → T043 → T044 → T045 → T046 → T047 → T048 → T049 → T050 → T051

---

## Notes

- [P] tasks = different files, no blocking dependencies on incomplete tasks
- [Story] label maps each task to the user story for traceability
- No TDD required — tests validate post-implementation behaviour
- Commit after each phase checkpoint
- `make test` should pass after every phase
- Do NOT modify `tests/unit/test_workflow_state.py` — it must stay green
- Total: **55 tasks** across 12 phases (T001–T051 original + T052–T054 test tasks added in analysis remediation + T055 added in consistency remediation)
