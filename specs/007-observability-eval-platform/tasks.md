# Tasks: Observability & Evaluation Platform

**Input**: Design documents from `/specs/007-observability-eval-platform/`
**Prerequisites**: plan.md (required), spec.md (required for user stories), research.md, data-model.md, contracts/

**Tests**: Tests are included for the core new module (online eval) as specified in plan.md project structure.

**Organization**: Tasks are grouped by user story to enable independent implementation and testing of each story.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: Which user story this task belongs to (e.g., US1, US2, US3)
- Include exact file paths in descriptions

## Path Conventions

- **Single project**: `src/retrieval_agent/`, `tests/` at repository root
- Config files: `configs/settings.yaml`, `configs/evaluation.yaml`
- Scripts: `scripts/`

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Create directory structure for new artifacts

- [X] T001 Create `data/golden/` directory for versioned golden dataset storage

---

## Phase 2: Foundational (Blocking Prerequisites — satisfies US2)

**Purpose**: Eval script trace separation (US2: Clean Trace Separation) and online eval configuration foundation. Completing this phase satisfies all US2 acceptance criteria.

**⚠️ CRITICAL**: No user story work can begin until this phase is complete

- [X] T002 [P] Add `os.environ.setdefault("OBSERVABILITY__PROJECT_NAME", "retrieval-agent-eval")` as first line (before `register_tracing()`) in `scripts/run_batch_evaluation.py` — one-line change (FR-009, FR-011, FR-012)
- [X] T003 [P] Add `os.environ.setdefault("OBSERVABILITY__PROJECT_NAME", "retrieval-agent-eval")` as first line (before `register_tracing()`) in `scripts/eval_full.py` — one-line change (FR-009, FR-011, FR-012)
- [X] T004 [P] Add `os.environ.setdefault("OBSERVABILITY__PROJECT_NAME", "retrieval-agent-eval")` as first line (before `register_tracing()`) in `scripts/run_model_comparison.py` — one-line change (FR-009, FR-011, FR-012)
- [X] T005 Add `OnlineEvalConfig` Pydantic model (enabled, sample_rate, phoenix_evaluators, ragas_metrics, concurrency, model) with validation to `src/retrieval_agent/core/config.py` and register as `online_eval` field on the root `Settings` class (FR-007). See `data-model.md` → OnlineEvalConfig for field definitions and validation rules.
- [X] T006 Add `online_eval:` section with defaults (enabled: false, sample_rate: 1.0, phoenix_evaluators: [hallucination], ragas_metrics: [answer_relevancy], concurrency: 3) to `configs/settings.yaml` (FR-007). See `contracts/online-eval-config.md` → settings.yaml Section for exact YAML.

**Checkpoint**: Eval script traces route to `retrieval-agent-eval` project (US2 complete). OnlineEvalConfig is loadable via `ONLINE_EVAL__*` env vars. Ready for US1 implementation.

---

## Phase 3: User Story 1 — Automatic Quality Scoring After Each Query (Priority: P1) 🎯 MVP

**Goal**: Background evaluation runs automatically after each sync query, producing quality annotations on agent traces within 15 seconds, with zero impact on user response time.

**Independent Test**: Send a query to `/api/internal/query` with `ONLINE_EVAL__ENABLED=true`, verify hallucination and answer_relevancy annotations appear on the trace in Phoenix within 15 seconds. Verify response time is unchanged.

### Tests for User Story 1

- [X] T007 [P] [US1] Write unit tests for `run_online_evaluation()` in `tests/unit/test_online_eval.py`: test sampling logic (sample_rate=0.0 skips, 1.0 always runs), test suppress_tracing is used, test failure isolation (eval error doesn't propagate), test structured log events (`online_eval_complete`, `online_eval_failed`), test concurrency semaphore bounds concurrent calls. Mock EvaluatorFactory, MetricFactory, and ResultLogger.

### Implementation for User Story 1

- [X] T008 [US1] Create `src/retrieval_agent/evaluation/online.py` with: (1) `_extract_rag_sample(query, answer, final_state, span_id) -> RAGSample` helper that extracts retrieved_contexts from ToolMessages in `final_state["messages"]`; (2) `run_online_evaluation(sample: RAGSample, config: OnlineEvalConfig, project_name: str) -> None` async function that: checks sampling via `random.random() < config.sample_rate`, runs configured Phoenix evaluators via `EvaluatorFactory` and RAGAS metrics via `MetricFactory` inside `suppress_tracing()` context, bounds concurrency with `asyncio.Semaphore(config.concurrency)`, logs results via `ResultLogger`, logs `online_eval_complete` structured event, catches all exceptions and logs `online_eval_failed`. See `contracts/online-eval-config.md` → Internal API Contract and `research.md` → R-1, R-3.
- [X] T009 [US1] Integrate background eval trigger in `src/retrieval_agent/api/routes/query.py`: after `final_state` is computed and `answer` is extracted (before return), add ~10 lines: load `OnlineEvalConfig` from settings, if enabled call `_extract_rag_sample()` and `asyncio.create_task(run_online_evaluation(...))`. Add imports for `run_online_evaluation`, `_extract_rag_sample`, and `OnlineEvalConfig`. See `contracts/online-eval-config.md` → Integration Contract for exact insertion point and data flow.

### Integration Test for User Story 1

- [X] T027 [US1] Write integration test for online eval end-to-end flow in `tests/integration/test_online_eval_e2e.py`: test that enabling online eval, sending a query via the sync endpoint, and waiting up to 15 seconds produces annotations on the trace. Test that disabling online eval produces no annotations. Requires running Phoenix instance and LLM endpoint (use `@pytest.mark.integration` marker).

**Checkpoint**: With `ONLINE_EVAL__ENABLED=true`, sending a query produces annotations on the agent span in Phoenix. With it disabled (default), no eval runs. Eval failures are logged but never affect user response. US1 is fully functional and testable independently.

---

## Phase 4: User Story 3 — Rich Trace Metadata for Debugging and Comparison (Priority: P2)

**Goal**: Every agent trace includes model version, feature flags, config hash, and tool execution sequence as filterable attributes in Phoenix.

**Independent Test**: Send a query, inspect the trace in Phoenix, verify `retrieval_agent.model.generation`, `retrieval_agent.feature.max_tool_rounds`, `retrieval_agent.config.prompt_hash`, and `retrieval_agent.execution.tool_sequence` are all visible and filterable.

### Tests for User Story 3

- [X] T025 [P] [US3] Write unit tests for trace metadata attributes in `tests/unit/test_trace_metadata.py`: test `compute_hash()` returns stable 8-char hex prefix, test model/parameter attributes are set on agent span, test feature flag attributes are set at graph level, test tool_sequence/config hashes are set in finalize node. Mock OTEL span context and `add_node_attributes()`.

### Implementation for User Story 3

- [X] T010 [P] [US3] Add config hash helper function `compute_hash(text: str) -> str` (returns SHA-256 prefix, 8 chars) to `src/retrieval_agent/observability/attributes.py`. This helper is used by finalize node and graph compilation to generate `config.prompt_hash` and `config.settings_hash` attributes.
- [X] T011 [P] [US3] Add model and parameter span attributes in `src/retrieval_agent/graph/nodes/agent.py`: after LLM invocation, set `retrieval_agent.model.generation` (full model string), `retrieval_agent.model.temperature`, `retrieval_agent.model.max_tokens` on the current span using `add_node_attributes()` or direct OTEL `set_attribute()` calls. See `data-model.md` → TraceMetadata and `contracts/online-eval-config.md` → Trace Metadata Attribute Contract for exact attribute names.
- [X] T012 [P] [US3] Add feature flag attributes at graph compilation in `src/retrieval_agent/graph/retrieval_graph.py`: set `retrieval_agent.feature.reflection_enabled` (bool) and `retrieval_agent.feature.max_tool_rounds` (int) as span attributes. These can be set on the root span via the agent node or during graph setup. See `research.md` → R-4 for attribute namespace decisions.
- [X] T013 [US3] Add execution metadata attributes in `src/retrieval_agent/graph/nodes/finalize.py`: set `retrieval_agent.execution.tool_sequence` (JSON array string of tool names from search_queries or tool_output_metas), `retrieval_agent.execution.tool_rounds` (int), `retrieval_agent.execution.confidence` (string), `retrieval_agent.config.prompt_hash` (8-char SHA-256 of system prompt), `retrieval_agent.config.settings_hash` (8-char SHA-256 of key settings like model + temperature). Use the `compute_hash()` helper from T010.

**Checkpoint**: Traces in Phoenix show model name, feature flags, tool sequence, and config hashes as filterable attributes. Comparing traces before and after a config change shows different hash values. US3 is fully functional.

---

## Phase 5: User Story 4 — Deployment Quality Gates (Priority: P2)

**Goal**: A single `make acceptance` command runs all quality gates (golden pass ratio, p95 latency, confidence coverage) and reports pass/fail with clear output.

**Independent Test**: Run `make acceptance` locally, verify it executes health preflight, golden suite, latency check, and confidence check, then reports pass/fail with exit code.

### Implementation for User Story 4

- [X] T014 [US4] Add `acceptance` target to `Makefile` that runs `uv run python scripts/run_agentic_acceptance.py` with auto-resolved LRA endpoint (following the pattern used by `golden-suite`, `query`, `health` targets). Include a brief help comment. (FR-018, FR-022). **Prerequisite verification**: before wiring the Makefile target, confirm that `scripts/run_agentic_acceptance.py` already implements: health-check preflight (FR-020), golden suite pass ratio + p95 latency + confidence coverage gates (FR-019), and configurable thresholds from `configs/evaluation.yaml` (FR-021). If any are missing, implement them as part of this task.
- [X] T015 [US4] ⚠️ **EXTERNAL DEPENDENCY** — Add acceptance gate step to `.ci/deploy.yml` as a post-deploy verification step that runs `make acceptance` or `uv run python scripts/run_agentic_acceptance.py` and fails the pipeline on non-zero exit code. (FR-023). **Blocked if**: `.ci/deploy.yml` is managed externally — coordinate with infra team before modifying. Split approach: (a) prepare the YAML step locally, (b) submit for review/merge via infra team's process.

**Checkpoint**: `make acceptance` runs locally and reports pass/fail. CI/CD pipeline runs gates after deployment. US4 is fully functional.

---

## Phase 6: User Story 5 — Versioned Golden Datasets (Priority: P3)

**Goal**: Golden datasets are versioned JSONL files stored in GCS, loadable by the golden query suite, and uploadable to Phoenix for experiments.

**Independent Test**: Create a golden dataset file, run `golden_query_suite.py --dataset data/golden/gold-v1-e2e.jsonl`, verify it loads from file. Upload to GCS and download back.

### Tests for User Story 5

- [X] T026 [P] [US5] Write unit tests for golden dataset loading in `tests/unit/test_golden_dataset_loader.py`: test `load_golden_dataset()` parses valid JSONL, test validation rejects missing required fields, test invalid lines are skipped with warning (not abort), test `GoldenDatasetEntry` model validation rules (expected_tool_path enum, version pattern). Use temp JSONL fixtures.

### Implementation for User Story 5

- [X] T016 [P] [US5] Add `GoldenDatasetEntry` Pydantic model (question, expected_tool_path, reference_answer, tags, version) with validation rules to `src/retrieval_agent/evaluation/data_model.py`. See `data-model.md` → GoldenDatasetEntry for field definitions. Add a `load_golden_dataset(path: str) -> list[GoldenDatasetEntry]` function that reads JSONL and validates each line. Invalid lines MUST be skipped with a warning log (not abort) — log the line number and validation error, then continue to the next line.
- [X] T017 [P] [US5] Create `data/golden/gold-v1-e2e.jsonl` by extracting the existing 15 hardcoded queries from `scripts/golden_query_suite.py` into JSONL format (one entry per line). Each entry must include question, expected_tool_path, and version="gold-v1". See `contracts/online-eval-config.md` → Golden Dataset Contract for JSONL schema.
- [X] T018 [US5] Add `--dataset` CLI flag to `scripts/golden_query_suite.py` to load test cases from a JSONL file via `load_golden_dataset()`. When `--dataset` is provided, use file-based cases instead of hardcoded ones. Preserve backward compatibility (no `--dataset` flag = existing hardcoded behavior). (FR-028). **Depends on**: T016 (`load_golden_dataset` function).
- [X] T019 [P] [US5] Create `scripts/upload_golden_to_gcs.py` — CLI script that uploads a local JSONL file to GCS at `gs://{bucket}/golden-datasets/{filename}`. Read bucket config from `configs/evaluation.yaml` → `gcs.bucket`. Use `google-cloud-storage` client. (FR-026)
- [X] T020 [P] [US5] Create `scripts/download_golden_from_gcs.py` — CLI script that downloads a golden dataset from GCS to `data/golden/`. Accept filename as argument. Read bucket config from `configs/evaluation.yaml` → `gcs.bucket`. (FR-026)
- [X] T021 [US5] Upload initial golden dataset to Phoenix using existing `scripts/upload_dataset_to_phoenix.py --file data/golden/gold-v1-e2e.jsonl --name "gold-v1-e2e"`. Verify dataset appears in Phoenix Datasets UI. (FR-027)

**Checkpoint**: Golden datasets are JSONL files with versioned naming. `golden_query_suite.py --dataset` loads from file. GCS upload/download scripts work. Dataset is available in Phoenix for experiments. US5 is fully functional.

---

## Phase 7: User Story 6 — KPI Visibility in Trace Platform (Priority: P3)

**Goal**: Tool execution sequence and structured error reasons are captured as span attributes, making all KPI data queryable in Phoenix.

**Independent Test**: Send queries that use tools (including one that triggers a tool failure), verify `retrieval_agent.execution.tool_sequence` on root span and `retrieval_agent.tool.error_reason` on failed tool spans in Phoenix.

### Implementation for User Story 6

- [X] T022 [US6] Add structured error reason attributes to tool failure spans in `src/retrieval_agent/graph/nodes/tool_node.py`: after `_build_tool_output_meta()` computes `ToolOutputMeta`, set `retrieval_agent.tool.error_reason` span attribute when `status == "error"`. Use the existing `error_detail` field (already truncated to 400 chars). Call `add_node_attributes()` with the error metadata. (FR-031). Note: `retrieval_agent.execution.tool_sequence` is already implemented in T013 (US3 finalize node) via FR-016.

**Checkpoint**: Tool failures have structured error reasons as span attributes. Combined with US3's tool_sequence attribute (T013), all KPI data (latency, tokens, cost, tool_sequence, error_reason, confidence) is queryable in Phoenix. US6 is complete.

---

## Phase 8: Polish & Cross-Cutting Concerns

**Purpose**: Validation, regression checks, and documentation

- [X] T023 [P] Run existing test suite (`make test`) to verify no regressions from config and node changes. Also verify existing behaviors relied upon by spec: batch eval supports full evaluator set (FR-034), evaluators auto-skip when contexts unavailable (FR-035).
- [X] T024 Validate quickstart.md scenarios end-to-end: enable online eval, send query, check annotations; run `make acceptance`; run golden suite with `--dataset` flag; verify auto-instrumented KPIs are queryable in Phoenix (latency ranges, token usage per LLM call, cost per LLM call) to confirm FR-032 coverage

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: No dependencies — can start immediately
- **Foundational (Phase 2)**: Depends on Setup — BLOCKS all user stories. Satisfies US2.
- **US1 (Phase 3)**: Depends on Phase 2 (OnlineEvalConfig). Core MVP.
- **US3 (Phase 4)**: Depends on Phase 2. Independent of US1 — can run in parallel.
- **US4 (Phase 5)**: Depends on Phase 2. Independent of US1/US3. Note: golden suite must be functional (existing).
- **US5 (Phase 6)**: Depends on Phase 1 (data/golden/ dir) and Phase 2. Independent of US1/US3/US4.
- **US6 (Phase 7)**: Depends on Phase 4 (US3 — tool_sequence attribute in finalize.py). Cannot start until US3 is complete.
- **Polish (Phase 8)**: Depends on all desired user stories being complete.

### User Story Dependencies

```text
Phase 2 (Foundational + US2)
    │
    ├──► US1 (P1): Online Eval          ──► Phase 8: Polish
    │
    ├──► US3 (P2): Trace Metadata        ──► US6 (P3): KPI Visibility ──► Phase 8
    │
    ├──► US4 (P2): Quality Gates         ──► Phase 8
    │
    └──► US5 (P3): Golden Datasets       ──► Phase 8
```

### Within Each User Story

- Tests (where included) should be written first
- Config/model changes before orchestration logic
- Core implementation before integration points
- Story complete before moving to next priority

### Parallel Opportunities

- T002, T003, T004 can all run in parallel (different script files)
- T005 and T006 can run in parallel (config.py vs settings.yaml)
- T025, T010, T011, T012 can all run in parallel (different files: test file, attributes.py, agent.py, retrieval_graph.py)
- T026, T016, T017 can run in parallel (test file, data_model.py, data/golden/ file)
- T019, T020 can run in parallel (different scripts, same pattern)
- After Phase 2, US1, US3, US4, US5 can all start in parallel (different file sets, no dependencies between them)

---

## Parallel Example: After Phase 2 Completion

```text
# All of these can start simultaneously:

Developer A: US1 (online eval)
  T007 → T008 → T009

Developer B: US3 (trace metadata)
  T010 + T011 + T012 (parallel) → T013

Developer C: US4 + US5 (quality gates + golden datasets)
  T014 + T015 (US4) + T016 + T017 (parallel) → T018 → T019 + T020 (parallel)
```

---

## Implementation Strategy

### MVP First (User Story 1 Only)

1. Complete Phase 1: Setup (1 task)
2. Complete Phase 2: Foundational — trace separation + config (5 tasks)
3. Complete Phase 3: US1 — Online Eval (3 impl tasks + 1 test task)
4. **STOP and VALIDATE**: Enable background eval, send queries, verify annotations in Phoenix
5. This delivers the core value: automated quality scoring on production traces

### Incremental Delivery

1. Phase 1 + Phase 2 → Trace separation done (US2) + config ready
2. Phase 3: US1 → Background eval working → **Deploy/Demo (MVP!)**
3. Phase 4: US3 → Rich trace metadata → Deploy
4. Phase 5: US4 → Quality gates in CI/CD → Deploy
5. Phase 6: US5 → Golden datasets → Deploy
6. Phase 7: US6 → KPI visibility complete → Deploy
7. Phase 8: Polish → Final validation

### Parallel Team Strategy

With 2-3 developers after Phase 2:
- Dev A: US1 (biggest, highest priority)
- Dev B: US3 + US6 (metadata chain)
- Dev C: US5 + US4 (datasets + gates)

---

## Notes

- [P] tasks = different files, no dependencies on incomplete tasks
- [Story] label maps task to specific user story for traceability
- US2 is satisfied by Phase 2 (Foundational) — 3 one-line eval script changes
- US6 depends on US3 (shares finalize.py tool_sequence attribute)
- All other user stories are independent after Phase 2
- Most tasks are small (1-line to ~50-line changes) — only T008 (online.py) is substantial new code
- Commit after each task or logical group
- Stop at any checkpoint to validate story independently
