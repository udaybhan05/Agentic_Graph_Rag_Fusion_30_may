# Tasks: RAG Evaluation Pipeline Enhancements

**Input**: Design documents from `/specs/002-rag-eval-enhancements/`
**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/cli-interfaces.md

**Tests**: Included as specified in plan.md ("Tests will be added for new modules in tests/unit/ and tests/integration/")

**Organization**: Tasks are grouped by user story to enable independent implementation and testing of each story.

**User Note**: GCS bucket is configured via `GCS_BUCKET` environment variable

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: Which user story this task belongs to (e.g., US1, US2)
- Include exact file paths in descriptions

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Project initialization, dependencies, and configuration

- [X] T001 Add GCS dependencies to pyproject.toml: `google-cloud-storage>=2.14.0` in `[project.optional-dependencies.gcs]`
- [X] T002 [P] Create GCS environment variables template in .env.example (GCS_BUCKET, GCS_DOCUMENTS_PREFIX, GCS_REPORTS_PREFIX)
- [X] T003 [P] Create evaluation config schema in configs/evaluation.yaml with models, metrics, and GCS settings
- [X] T004 Create gcs module package in src/retrieval_agent/gcs/__init__.py

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: GCS client infrastructure that MUST be complete before US1, US2, US3 can be implemented

**CRITICAL**: User Stories 1, 2, and 3 cannot begin until this phase is complete

### Tests for Foundational Phase

- [X] T005 [P] Unit test for GCSConfig validation in tests/unit/test_gcs_config.py
- [X] T006 [P] Unit test for GCSClient authentication in tests/unit/test_gcs_client.py (with mocked GCS API)

### Implementation for Foundational Phase

- [X] T007 [P] Create GCSConfig model in src/retrieval_agent/gcs/config.py (bucket, documents_prefix, reports_prefix, local_documents_path, local_reports_path)
- [X] T008 [P] Create SourceDocument model in src/retrieval_agent/gcs/operations.py (filename, item_id, size_bytes, last_modified, local_path, downloaded_at, needs_download method)
- [X] T009 Create GCSClient in src/retrieval_agent/gcs/client.py (authenticate via Application Default Credentials, session management)
- [X] T010 Export public API from src/retrieval_agent/gcs/__init__.py (GCSConfig, GCSClient, SourceDocument)

**Checkpoint**: GCS foundation ready - US1, US2, US3 implementation can now begin

---

## Phase 3: User Story 1 - Download Source Documents from GCS (Priority: P1)

**Goal**: Enable ML Engineers to download source PDFs from GCS for dataset generation

**Independent Test**: Run download command with GCS credentials configured, verify PDFs appear in `data/documents/`

### Tests for User Story 1

- [X] T011 [P] [US1] Unit test for list_documents operation in tests/unit/test_gcs_operations.py
- [X] T012 [P] [US1] Unit test for download_documents operation in tests/unit/test_gcs_operations.py (including skip-if-exists logic)
- [X] T013 [P] [US1] Integration test for download workflow in tests/integration/test_gcs_download.py (with mocked GCS API)

### Implementation for User Story 1

- [X] T014 [P] [US1] Implement list_documents() in src/retrieval_agent/gcs/client.py (query GCS folder, return list of SourceDocument)
- [X] T015 [US1] Implement download_documents() in src/retrieval_agent/gcs/client.py (download files, skip if exists with same size per FR-005)
- [X] T016 [US1] Create download_documents.py CLI script in scripts/download_documents.py (--output, --folder, --list, --force args per cli-interfaces.md)
- [X] T017 [US1] Add Rich console output to download script (progress bars, file listing, download status per cli-interfaces.md output format)
- [X] T018 [US1] Implement error handling for GCS connection failures with troubleshooting guidance

**Checkpoint**: User Story 1 complete - can download PDFs from GCS independently

---

## Phase 4: User Story 2 - Upload Comparison Report to GCS (Priority: P1)

**Goal**: Enable ML Engineers to upload evaluation reports to GCS for team sharing

**Independent Test**: Generate a test Markdown report, run upload command, verify file appears in GCS `Evaluation/Reports/` folder

### Tests for User Story 2

- [X] T019 [P] [US2] Unit test for upload_report operation in tests/unit/test_gcs_client.py
- [X] T020 [P] [US2] Integration test for upload workflow in tests/integration/test_gcs_upload.py (with mocked GCS API)

### Implementation for User Story 2

- [X] T021 [US2] Implement upload_report() in src/retrieval_agent/gcs/client.py (upload file, handle duplicates with timestamp suffix)
- [X] T022 [US2] Create upload_report.py CLI script in scripts/upload_report.py (positional file arg, --folder, --dry-run args per cli-interfaces.md)
- [X] T023 [US2] Add Rich console output to upload script (progress, success message, GCS URL per cli-interfaces.md output format)
- [X] T024 [US2] Implement retry logic for upload failures (exponential backoff, 3 attempts max)

**Checkpoint**: User Story 2 complete - can upload reports to GCS independently

---

## Phase 5: User Story 4 - Compare Models on Same Dataset (Priority: P1)

**Goal**: Enable Tech Leads to run evaluations with multiple LLM models on the same dataset

**Independent Test**: Run evaluation with 3 models (Gemini, GPT-4o, Claude) on a 10-sample local dataset, verify results for each model

**Note**: This story is numbered US4 in spec.md but implemented before US3 (workflow) as US3 depends on comparison functionality

### Tests for User Story 4

- [X] T025 [P] [US4] Unit test for ModelComparisonRun model in tests/unit/test_model_comparison.py
- [X] T026 [P] [US4] Unit test for ModelEvaluationResult aggregation in tests/unit/test_model_comparison.py
- [X] T027 [P] [US4] Integration test for multi-model evaluation in tests/integration/test_model_comparison.py (with mocked LLM calls)

### Implementation for User Story 4

- [X] T028 [P] [US4] Create ModelComparisonRun model in src/retrieval_agent/evaluation/model_comparison.py (run_id, models list, judge_model, dataset_name, results dict, status, timing)
- [X] T029 [P] [US4] Create ModelEvaluationResult model in src/retrieval_agent/evaluation/model_comparison.py (model_id, metrics dict, total_cost_usd, avg_latency_ms, error_count, sample_results)
- [X] T030 [P] [US4] Create SampleEvaluationResult model in src/retrieval_agent/evaluation/model_comparison.py (sample_id, model_id, question, answer, metrics, cost_usd, latency_ms, error)
- [X] T031 [US4] Implement cost tracking using litellm.completion_cost() in src/retrieval_agent/evaluation/model_comparison.py
- [X] T032 [US4] Implement run_model_comparison() function in src/retrieval_agent/evaluation/model_comparison.py (sequential evaluation with aggregated metrics, error isolation per model)
- [X] T033 [US4] Implement Phoenix experiment logging for comparison runs in src/retrieval_agent/evaluation/model_comparison.py (log results per model)
- [X] T034 [US4] Create run_model_comparison.py CLI script in scripts/run_model_comparison.py (--dataset, --models, --judge-model, --metrics, --output, --no-upload, --dry-run, --concurrency args per cli-interfaces.md)
- [X] T035 [US4] Add Rich console output to comparison script (progress bars per model, results table per cli-interfaces.md output format)

**Checkpoint**: User Story 4 complete - can compare multiple models on same dataset

---

## Phase 6: User Story 5 - Generate Model Comparison Report (Priority: P1)

**Goal**: Enable Tech Leads to get formatted comparison reports for stakeholder communication

**Independent Test**: Generate report from completed multi-model evaluation, verify Markdown contains tables, rankings, and recommendations

### Tests for User Story 5

- [X] T036 [P] [US5] Unit test for ComparisonReport model in tests/unit/test_comparison_report.py
- [X] T037 [P] [US5] Unit test for report generation from ModelComparisonRun in tests/unit/test_comparison_report.py

### Implementation for User Story 5

- [X] T038 [P] [US5] Create ComparisonReport model in src/retrieval_agent/evaluation/comparison_report.py (title, generated_at, models_compared, summary_table, detailed_results, recommendations, markdown_content)
- [X] T039 [US5] Implement ComparisonReport.from_comparison_run() classmethod in src/retrieval_agent/evaluation/comparison_report.py (generate Markdown from results)
- [X] T040 [US5] Implement summary table generation (per-metric scores, rankings, latency, cost) in src/retrieval_agent/evaluation/comparison_report.py
- [X] T041 [US5] Implement detailed results section generation (per-sample breakdown) in src/retrieval_agent/evaluation/comparison_report.py
- [X] T042 [US5] Implement recommendations section generation in src/retrieval_agent/evaluation/comparison_report.py
- [X] T043 [US5] Implement ComparisonReport.save() method in src/retrieval_agent/evaluation/comparison_report.py (write to local file with timestamped filename)
- [X] T044 [US5] Integrate report generation into run_model_comparison.py script (auto-generate report after comparison)

**Checkpoint**: User Story 5 complete - can generate formatted comparison reports

---

## Phase 7: User Story 3 - Single Command Evaluation Workflow (Priority: P1)

**Goal**: Enable Developers to run complete evaluation cycles with a single command

**Independent Test**: Run `make eval-full` with all config set, verify: documents downloaded, dataset generated, evaluation completed, results in Phoenix, report uploaded to GCS

**Dependencies**: Requires US1 (download), US2 (upload), US4 (comparison), US5 (report) components

### Tests for User Story 3

- [X] T045 [P] [US3] Integration test for unified workflow in tests/integration/test_eval_workflow.py (with mocked GCS and LLM)
- [X] T046 [P] [US3] Unit test for workflow step orchestration in tests/unit/test_eval_full.py

### Implementation for User Story 3

- [X] T047 [US3] Create eval_full.py CLI script in scripts/eval_full.py (orchestrate all steps via subprocess per research.md decision)
- [X] T048 [US3] Implement step 1: Download documents (call download_documents.py)
- [X] T049 [US3] Implement step 2: Generate synthetic dataset (call existing generate_synthetic_dataset.py)
- [X] T050 [US3] Implement step 3: Curate dataset (call existing curate_dataset_llm.py)
- [X] T051 [US3] Implement step 4: Upload to Phoenix (call existing upload_dataset_to_phoenix.py)
- [X] T052 [US3] Implement step 5: Run model comparison (call run_model_comparison.py)
- [X] T053 [US3] Implement step 6: Upload report (call upload_report.py)
- [X] T054 [US3] Add Rich console output for workflow progress (step indicators, timing, summary per cli-interfaces.md output format)
- [X] T055 [US3] Implement --skip-download, --skip-generate, --skip-curate, --skip-upload flags for partial workflows
- [X] T056 [US3] Implement fail-fast error handling (stop on step failure, log recovery guidance)
- [X] T057 [US3] Add `make eval-full` target to Makefile (wrapper for eval_full.py per FR-013)
- [X] T058 [US3] Add `make eval-download`, `make eval-compare`, `make eval-upload` helper targets to Makefile

**Checkpoint**: User Story 3 complete - single command runs full evaluation workflow

---

## Phase 8: Polish & Cross-Cutting Concerns

**Purpose**: Improvements that affect multiple user stories

- [X] T059 [P] Add type hints and docstrings to all new modules
- [X] T060 [P] Run linting (ruff) and fix any issues across new files
- [ ] T061 [P] Add mypy type checking for new modules
- [ ] T062 Update docs/getting-started/quickstart.md with evaluation pipeline usage
- [X] T063 [P] Add logging statements for key operations (download, upload, comparison) using structlog
- [ ] T064 Validate quickstart.md steps work end-to-end
- [X] T065 Run `uv sync --extra gcs` and verify dependencies install correctly

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: No dependencies - can start immediately
- **Foundational (Phase 2)**: Depends on Setup completion - BLOCKS US1, US2, US3
- **User Story 1 (Phase 3)**: Depends on Foundational
- **User Story 2 (Phase 4)**: Depends on Foundational (can run parallel with US1)
- **User Story 4 (Phase 5)**: Depends only on Setup (no GCS needed) - can run parallel with US1/US2
- **User Story 5 (Phase 6)**: Depends on US4 (needs comparison results)
- **User Story 3 (Phase 7)**: Depends on US1, US2, US4, US5 (orchestrates all)
- **Polish (Phase 8)**: Depends on all user stories being complete

### User Story Dependencies

```
Setup (Phase 1)
    │
    ├─────────────────┬───────────────────┐
    ▼                 ▼                   │
Foundational      US4: Model Comparison   │
(Phase 2)         (Phase 5)               │
    │                 │                   │
    ├─────┬───────────│                   │
    ▼     ▼           ▼                   │
   US1   US2       US5: Report            │
(Phase 3)(Phase 4) (Phase 6)              │
    │     │           │                   │
    └─────┴───────────┴───────────────────┘
                      │
                      ▼
              US3: Unified Workflow
                  (Phase 7)
                      │
                      ▼
                 Polish (Phase 8)
```

### Within Each User Story

- Tests MUST be written and FAIL before implementation
- Models before services/operations
- Operations before CLI scripts
- CLI scripts include Rich output formatting
- Story complete before moving to dependent stories

### Parallel Opportunities

**Phase 1 (Setup)**:
- T002, T003, T004 can run in parallel after T001

**Phase 2 (Foundational)**:
- T005, T006 (tests) can run in parallel
- T007, T008 (models) can run in parallel after tests
- T009 (client) depends on T007

**Phase 3, 4, 5 (US1, US2, US4)**:
- US1 and US2 can run in parallel after Foundational
- US4 can run in parallel with US1/US2 (no GCS dependency)
- All test tasks within a story can run in parallel

**Phase 6 (US5)**:
- Depends on US4 models being complete (T028-T030)

---

## Parallel Example: Foundation + US4 Early Start

```bash
# After Setup complete, launch in parallel:

# Thread A: Foundational Phase
Task: "Unit test for GCSConfig in tests/unit/test_gcs_config.py"
Task: "Unit test for GCSClient in tests/unit/test_gcs_client.py"
# Then T007, T008, T009, T010

# Thread B: User Story 4 (no GCS dependency)
Task: "Unit test for ModelComparisonRun in tests/unit/test_model_comparison.py"
Task: "Unit test for ModelEvaluationResult in tests/unit/test_model_comparison.py"
# Then T028, T029, T030, T031...
```

## Parallel Example: US1 + US2 After Foundation

```bash
# After Foundational complete, launch in parallel:

# Thread A: User Story 1
Task: "Unit test for list_documents in tests/unit/test_gcs_operations.py"
Task: "Unit test for download_documents in tests/unit/test_gcs_operations.py"
# Then T014, T015, T016...

# Thread B: User Story 2
Task: "Unit test for upload_report in tests/unit/test_gcs_operations.py"
# Then T021, T022, T023...
```

---

## Implementation Strategy

### MVP First (GCS Download + Model Comparison)

1. Complete Phase 1: Setup
2. Complete Phase 2: Foundational
3. Complete Phase 3: User Story 1 (Download)
4. Complete Phase 5: User Story 4 (Model Comparison)
5. **STOP and VALIDATE**: Can download docs and run comparison independently
6. This delivers core value: automated document management + model comparison

### Incremental Delivery

1. Setup + Foundational → Foundation ready
2. Add US1 (Download) → Test independently → Can automate document access
3. Add US4 (Comparison) → Test independently → Can compare models
4. Add US5 (Report) → Test independently → Can generate reports
5. Add US2 (Upload) → Test independently → Can share reports
6. Add US3 (Workflow) → Test independently → Full automation
7. Polish → Production ready

### Single Developer Strategy

Recommended order for solo implementation:
1. Phase 1: Setup (T001-T004)
2. Phase 2: Foundational (T005-T010)
3. Phase 5: US4 Model Comparison (T025-T035) - highest value
4. Phase 6: US5 Report Generation (T036-T044)
5. Phase 3: US1 Download (T011-T018)
6. Phase 4: US2 Upload (T019-T024)
7. Phase 7: US3 Unified Workflow (T045-T058)
8. Phase 8: Polish (T059-T065)

---

## Notes

- [P] tasks = different files, no dependencies
- [Story] label maps task to specific user story for traceability
- Each user story is independently completable and testable
- Verify tests fail before implementing
- Commit after each task or logical group
- Stop at any checkpoint to validate story independently
- GCS folder path: `Projects/Glassbox/Glassbox_evaluation_dataset`
