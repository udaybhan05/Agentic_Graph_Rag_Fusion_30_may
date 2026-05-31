# Tasks: RAG Evaluation Pipeline

**Input**: Design documents from `/specs/001-rag-evaluation-pipeline/`
**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/
**Branch**: `001-rag-evaluation-pipeline`

**Tests**: Not explicitly requested in specification. Test tasks are omitted per spec.

**Organization**: Tasks grouped by user story to enable independent implementation.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: Which user story (US1-US6) - Setup/Foundational/Polish phases have no story label
- Exact file paths included in descriptions

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Project initialization, dependencies, and directory structure

- [X] T001 Add evaluation dependencies to pyproject.toml under [project.optional-dependencies]
- [X] T002 [P] Create evaluation module structure at src/retrieval_agent/evaluation/__init__.py
- [X] T003 [P] Create datasets module structure at src/retrieval_agent/datasets/__init__.py
- [X] T004 [P] Create data directories: data/silver/ and data/gold/ with .gitkeep files

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Shared data models and utilities that ALL user stories depend on

**⚠️ CRITICAL**: No user story work can begin until this phase is complete

- [X] T005 Create EvaluationResult model in src/retrieval_agent/evaluation/data_model.py
- [X] T006 Create EvaluationBatch model in src/retrieval_agent/evaluation/data_model.py (same file as T005)
- [X] T007 Create RAGSample model with to_phoenix_eval_input() and to_ragas_sample() methods in src/retrieval_agent/evaluation/data_model.py
- [X] T008 Create EvaluationConfig model in src/retrieval_agent/evaluation/data_model.py
- [X] T009 [P] Create SilverSample model with approve()/reject()/to_gold_sample() methods in src/retrieval_agent/datasets/data_model.py
- [X] T010 [P] Create GoldSample model with to_phoenix_dataset_row() method in src/retrieval_agent/datasets/data_model.py
- [X] T011 Create GoldenDataset model with validate_completeness() and to_phoenix_format() methods in src/retrieval_agent/datasets/data_model.py (depends on T010)
- [X] T012 Create DatasetGenerationConfig model in src/retrieval_agent/datasets/data_model.py
- [X] T013 Implement JSONL storage utilities (write_samples_jsonl, read_samples_jsonl, stream_samples_jsonl, update_sample_in_jsonl) in src/retrieval_agent/datasets/storage.py

**Checkpoint**: Foundation ready - data models and storage utilities available for all stories

---

## Phase 3: User Story 2 - LLM-as-Judge Evaluators (Priority: P1)

**Goal**: Provide Phoenix LLM-as-Judge evaluators with unified async interface

**Independent Test**: Run each evaluator type on a single RAG sample and verify scores in 0.0-1.0 range with explanations

### Implementation for User Story 2

- [X] T014 [P] [US2] Create BaseEvaluatorWrapper protocol in src/retrieval_agent/evaluation/evaluators/__init__.py
- [X] T015 [P] [US2] Implement HallucinationEvaluatorWrapper in src/retrieval_agent/evaluation/evaluators/hallucination.py
- [X] T016 [P] [US2] Implement QAEvaluatorWrapper in src/retrieval_agent/evaluation/evaluators/qa.py
- [X] T017 [P] [US2] Implement RelevanceEvaluatorWrapper in src/retrieval_agent/evaluation/evaluators/relevance.py
- [X] T018 [US2] Implement EvaluatorFactory with create() and create_all() methods in src/retrieval_agent/evaluation/evaluators/factory.py (depends on T015-T017)
- [X] T019 [US2] Export evaluator wrappers and factory from src/retrieval_agent/evaluation/evaluators/__init__.py

**Checkpoint**: All three Phoenix evaluators can independently score RAG samples

---

## Phase 4: User Story 1 - Batch Evaluation Runner (Priority: P1) 🎯 MVP

**Goal**: Orchestrate fetching traces from Phoenix, running evaluators, and logging results back

**Independent Test**: Fetch 10 traces from Phoenix, run evaluators, verify scores are logged back as annotations

**Dependencies**: Requires US2 evaluators to be complete

### Implementation for User Story 1

- [X] T020 [US1] Implement TraceFetcher with fetch_traces(), fetch_traces_stream(), get_trace_count() in src/retrieval_agent/evaluation/trace_fetcher.py
- [X] T021 [US1] Implement ResultLogger with log_result() and log_results_batch() in src/retrieval_agent/evaluation/result_logger.py
- [X] T022 [US1] Implement run_with_concurrency() helper using asyncio.Semaphore in src/retrieval_agent/evaluation/batch_runner.py
- [X] T023 [US1] Implement BatchRunner with run() and run_on_samples() methods in src/retrieval_agent/evaluation/batch_runner.py (depends on T020-T022)
- [X] T024 [US1] Create batch evaluation CLI script with argparse in scripts/run_batch_evaluation.py

**Checkpoint**: Batch evaluation can process traces from Phoenix and log results back

---

## Phase 5: User Story 3 - RAGAS Metrics (Priority: P2)

**Goal**: Provide RAGAS v0.4+ metrics with unified async interface

**Independent Test**: Create SingleTurnSample, run each metric, verify score in 0.0-1.0 range

### Implementation for User Story 3

- [X] T025 [P] [US3] Create BaseMetricWrapper protocol in src/retrieval_agent/evaluation/metrics/__init__.py
- [X] T026 [P] [US3] Implement FaithfulnessMetric wrapper in src/retrieval_agent/evaluation/metrics/faithfulness.py
- [X] T027 [P] [US3] Implement AnswerRelevancyMetric wrapper in src/retrieval_agent/evaluation/metrics/answer_relevancy.py
- [X] T028 [P] [US3] Implement ContextPrecisionMetric wrapper in src/retrieval_agent/evaluation/metrics/context_precision.py
- [X] T029 [P] [US3] Implement ContextRecallMetric wrapper in src/retrieval_agent/evaluation/metrics/context_recall.py
- [X] T030 [US3] Implement MetricFactory with create() and create_all() methods in src/retrieval_agent/evaluation/metrics/__init__.py (depends on T026-T029)
- [X] T031 [US3] Integrate RAGAS metrics into BatchRunner in src/retrieval_agent/evaluation/batch_runner.py
- [X] T032 [US3] Update CLI script to support --metrics flag in scripts/run_batch_evaluation.py

**Checkpoint**: RAGAS metrics available alongside Phoenix evaluators in batch runner

---

## Phase 6: User Story 4 - Synthetic Dataset Generation (Priority: P2)

**Goal**: Generate synthetic Q&A pairs from knowledge base documents using RAGAS TestsetGenerator

**Independent Test**: Provide 5 sample documents, run generation, verify Q&A pairs produced with questions, answers, and source references

### Implementation for User Story 4

- [X] T033 [US4] Implement SyntheticGenerator with generate() and generate_from_documents() methods in src/retrieval_agent/datasets/generator.py
- [X] T034 [US4] Create dataset generation CLI script with argparse in scripts/generate_synthetic_dataset.py

**Checkpoint**: Can generate synthetic Q&A pairs from documents and save to JSONL

---

## Phase 7: User Story 5 - Dataset Curation (Priority: P3)

**Goal**: Curate silver samples to gold dataset with approve/reject workflow

**Independent Test**: Load 10 silver samples, mark 7 approved and 3 rejected, verify only approved appear in gold export

**Dependencies**: Requires US4 to have generated samples (or manually created test samples)

### Implementation for User Story 5

- [X] T035 [US5] Implement DatasetCurator with load_pending_samples(), get_stats(), approve_sample(), reject_sample(), export_gold_dataset() in src/retrieval_agent/datasets/curator.py
- [X] T036 [US5] Create interactive curation CLI script with rich console prompts in scripts/curate_dataset.py

**Checkpoint**: Can review and curate samples through CLI, gold dataset contains only approved samples

---

## Phase 8: User Story 6 - Phoenix Dataset Upload (Priority: P3)

**Goal**: Upload curated gold dataset to Phoenix for experiment tracking

**Independent Test**: Upload 10-sample dataset to Phoenix, verify it appears in Phoenix UI datasets tab

**Dependencies**: Requires US5 to have curated samples (or manually created test dataset)

### Implementation for User Story 6

- [X] T037 [US6] Implement PhoenixUploader with upload(), check_exists(), list_datasets() in src/retrieval_agent/datasets/phoenix_uploader.py
- [X] T038 [US6] Create Phoenix upload CLI script with --validate flag in scripts/upload_dataset_to_phoenix.py

**Checkpoint**: Curated datasets can be uploaded to Phoenix and viewed in UI

---

## Phase 9: Polish & Cross-Cutting Concerns

**Purpose**: Finalization and validation across all stories

- [X] T039 [P] Export all public interfaces from src/retrieval_agent/evaluation/__init__.py
- [X] T040 [P] Export all public interfaces from src/retrieval_agent/datasets/__init__.py
- [X] T041 Validate quickstart.md workflows end-to-end
- [X] T042 Add structured logging to all evaluation and dataset operations

---

## Dependencies & Execution Order

### Phase Dependencies

```
Phase 1: Setup ──────────────────────────────────────────┐
                                                         │
Phase 2: Foundational ◄──────────────────────────────────┘
    │
    ├─────────────────────────────────────────┐
    │                                         │
    ▼                                         ▼
Phase 3: US2 Evaluators (P1)        Phase 6: US4 Generation (P2)
    │                                         │
    ▼                                         ▼
Phase 4: US1 Batch Runner (P1) 🎯   Phase 7: US5 Curation (P3)
    │                                         │
    ▼                                         ▼
Phase 5: US3 RAGAS Metrics (P2)     Phase 8: US6 Upload (P3)
    │                                         │
    └───────────────────┬─────────────────────┘
                        │
                        ▼
                Phase 9: Polish
```

### User Story Dependencies

| Story | Priority | Can Start After | Integrates With |
|-------|----------|-----------------|-----------------|
| US2 - Evaluators | P1 | Foundational | - |
| US1 - Batch Runner | P1 | US2 complete | US2 |
| US3 - RAGAS Metrics | P2 | Foundational | US1, US2 |
| US4 - Generation | P2 | Foundational | - |
| US5 - Curation | P3 | US4 complete | US4 |
| US6 - Upload | P3 | US5 complete | US5 |

### Critical Path (MVP)

**MVP = US2 + US1**: Complete Phoenix evaluator integration with batch runner
1. Setup (T001-T004)
2. Foundational (T005-T013)
3. US2 Evaluators (T014-T019)
4. US1 Batch Runner (T020-T024)

### Parallel Opportunities

**After Foundational completes**, two independent tracks can run in parallel:

**Track A: Evaluation Pipeline**
- US2 → US1 → US3

**Track B: Dataset Pipeline**
- US4 → US5 → US6

---

## Parallel Examples

### Setup Phase (T001-T004)

```bash
# Sequential: T001 first (dependencies needed)
T001 Add evaluation dependencies to pyproject.toml

# Then parallel:
T002 Create evaluation module structure
T003 Create datasets module structure
T004 Create data directories
```

### User Story 2 (T014-T019)

```bash
# Parallel evaluator wrappers:
T014 Create BaseEvaluatorWrapper protocol
T015 Implement HallucinationEvaluatorWrapper
T016 Implement QAEvaluatorWrapper
T017 Implement RelevanceEvaluatorWrapper

# Then sequential:
T018 Implement EvaluatorFactory (needs T015-T017)
T019 Export from __init__.py
```

### User Story 3 (T025-T032)

```bash
# Parallel metric wrappers:
T025 Create BaseMetricWrapper protocol
T026 Implement FaithfulnessMetric
T027 Implement AnswerRelevancyMetric
T028 Implement ContextPrecisionMetric
T029 Implement ContextRecallMetric

# Then sequential:
T030 Implement MetricFactory (needs T026-T029)
T031 Integrate into BatchRunner
T032 Update CLI script
```

---

## Implementation Strategy

### MVP First (User Stories 1 + 2)

1. Complete Phase 1: Setup
2. Complete Phase 2: Foundational (CRITICAL - blocks all stories)
3. Complete Phase 3: US2 - Evaluators
4. Complete Phase 4: US1 - Batch Runner
5. **STOP and VALIDATE**: Run batch evaluation on real traces
6. Deploy/demo if ready - operators can now evaluate RAG quality!

### Incremental Delivery

| Increment | Stories | Value Delivered |
|-----------|---------|-----------------|
| MVP | US2 + US1 | Batch evaluation with Phoenix evaluators |
| +RAGAS | +US3 | Industry-standard RAGAS metrics |
| +Generation | +US4 | Synthetic dataset creation |
| +Curation | +US5 | Gold dataset workflow |
| +Upload | +US6 | Phoenix experiment integration |

### Parallel Team Strategy

With 2 developers after Foundational:

- **Developer A**: Evaluation Track (US2 → US1 → US3)
- **Developer B**: Dataset Track (US4 → US5 → US6)

---

## Task Summary

| Phase | Story | Task Count | Parallel Tasks |
|-------|-------|------------|----------------|
| Setup | - | 4 | 3 |
| Foundational | - | 9 | 4 |
| US2 Evaluators | P1 | 6 | 4 |
| US1 Batch Runner | P1 | 5 | 0 |
| US3 RAGAS Metrics | P2 | 8 | 5 |
| US4 Generation | P2 | 2 | 0 |
| US5 Curation | P3 | 2 | 0 |
| US6 Upload | P3 | 2 | 0 |
| Polish | - | 4 | 2 |
| **Total** | | **42** | **18** |

---

## Notes

- All evaluator/metric wrappers use Result pattern from `src/retrieval_agent/core/types.py`
- CLI scripts follow existing `scripts/chat.py` pattern (argparse, rich console)
- Phoenix connection reuses existing observability configuration
- JSONL files stored in `data/silver/` and `data/gold/` directories
- Commit after each task or logical group
- Stop at any checkpoint to validate story independently
