# Feature Specification: RAG Evaluation Pipeline

**Feature Branch**: `001-rag-evaluation-pipeline`
**Created**: 2026-02-11
**Status**: Draft
**Input**: User description: "Build automated RAG quality measurement using Arize Phoenix evaluators and RAGAS metrics, plus a synthetic golden dataset for systematic testing."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Run Batch Evaluations on Recent Traces (Priority: P1)

As a RAG system operator, I want to run automated quality evaluations on recently collected traces so that I can identify quality issues without manual review.

**Why this priority**: This is the core functionality that enables continuous quality monitoring. Without batch evaluation, there's no way to systematically measure RAG quality at scale.

**Independent Test**: Can be fully tested by fetching 10 traces from Phoenix, running evaluators, and verifying scores are logged back to Phoenix. Delivers immediate quality visibility.

**Acceptance Scenarios**:

1. **Given** Phoenix has 50 RAG traces from the last hour, **When** the operator runs batch evaluation, **Then** all 50 traces receive evaluation scores for each configured evaluator type
2. **Given** a batch evaluation is running, **When** one trace evaluation fails, **Then** evaluation continues for remaining traces and the failure is logged
3. **Given** Phoenix has no traces matching the time filter, **When** batch evaluation runs, **Then** the system reports "No traces found" and completes gracefully

---

### User Story 2 - Evaluate RAG Quality with LLM-as-Judge (Priority: P1)

As a RAG system operator, I want to use LLM-based evaluators (hallucination detection, answer quality, relevance) so that I can measure semantic quality aspects that simple metrics cannot capture.

**Why this priority**: LLM-as-Judge evaluators are essential for measuring semantic quality - hallucination detection and answer relevance are impossible to measure with rule-based approaches alone.

**Independent Test**: Can be tested by running each evaluator type on a single RAG sample and verifying scores are returned in the 0.0-1.0 range with explanations.

**Acceptance Scenarios**:

1. **Given** a RAG trace with user question, retrieved context, and generated answer, **When** HallucinationEvaluator runs, **Then** a score (0.0-1.0) and explanation are returned indicating whether the answer contains unsupported claims
2. **Given** a RAG trace with question and answer, **When** QAEvaluator runs, **Then** a score indicates how well the answer addresses the question
3. **Given** a RAG trace with question and retrieved context, **When** RelevanceEvaluator runs, **Then** a score indicates how relevant the retrieved context is to the question

---

### User Story 3 - Evaluate RAG Quality with RAGAS Metrics (Priority: P2)

As a RAG system operator, I want to run RAGAS metrics (Faithfulness, AnswerRelevancy, ContextPrecision, ContextRecall) so that I can benchmark my system using industry-standard RAG evaluation metrics.

**Why this priority**: RAGAS provides standardized metrics that enable comparison with industry benchmarks and published research. However, it requires the LLM infrastructure from P1 to be functional first.

**Independent Test**: Can be tested by creating a SingleTurnSample with question, answer, and context, then running each metric and verifying a score in 0.0-1.0 range.

**Acceptance Scenarios**:

1. **Given** a RAG sample with question, answer, and retrieved contexts, **When** Faithfulness metric runs, **Then** a score indicates what fraction of answer claims are supported by context
2. **Given** a RAG sample with question and answer, **When** AnswerRelevancy metric runs, **Then** a score indicates how relevant the answer is to the question
3. **Given** a RAG sample with question and contexts with ground truth, **When** ContextPrecision metric runs, **Then** a score indicates what fraction of retrieved context is relevant
4. **Given** a RAG sample with question and ground truth contexts, **When** ContextRecall metric runs, **Then** a score indicates what fraction of ground truth context was retrieved

---

### User Story 4 - Generate Synthetic Test Dataset (Priority: P2)

As a RAG system operator, I want to generate synthetic Q&A pairs from my knowledge base documents so that I can create a test dataset without manual question authoring.

**Why this priority**: A golden dataset is essential for systematic testing and regression detection, but the evaluation infrastructure (P1/P2) must exist first to validate the dataset quality.

**Independent Test**: Can be tested by providing 5 sample documents, running generation, and verifying Q&A pairs are produced with questions, expected answers, and source context references.

**Acceptance Scenarios**:

1. **Given** a set of knowledge base documents, **When** synthetic generation runs, **Then** question-answer pairs are generated that can be answered from the document content
2. **Given** generation targets 200 samples, **When** generation completes, **Then** approximately 200 samples are produced (within 10% tolerance)
3. **Given** documents span multiple topics, **When** generation completes, **Then** generated questions cover the diversity of topics in the source documents

---

### User Story 5 - Curate Silver Dataset to Gold Standard (Priority: P3)

As a RAG system operator, I want to review generated Q&A pairs and approve/reject them so that I can create a high-quality curated "gold" dataset for reliable testing.

**Why this priority**: Curation ensures dataset quality but depends on having generated samples (P2) to curate. This is a refinement step rather than core functionality.

**Independent Test**: Can be tested by loading 10 silver samples, marking 7 as approved and 3 as rejected, then verifying only approved samples appear in gold dataset export.

**Acceptance Scenarios**:

1. **Given** 200 generated silver samples, **When** operator reviews and approves 150, **Then** the gold dataset contains exactly 150 samples
2. **Given** a silver sample is marked as rejected, **When** gold dataset is exported, **Then** the rejected sample is not included
3. **Given** samples are categorized during curation, **When** gold dataset is exported, **Then** category labels are preserved with each sample

---

### User Story 6 - Upload Dataset to Phoenix (Priority: P3)

As a RAG system operator, I want to upload my curated gold dataset to Phoenix so that I can track experiments and compare evaluation results over time.

**Why this priority**: Phoenix integration enables experiment tracking but requires curated dataset (P3) to be meaningful. This is the final step that enables the full workflow.

**Independent Test**: Can be tested by uploading a 10-sample dataset to Phoenix and verifying it appears in the Phoenix UI datasets tab.

**Acceptance Scenarios**:

1. **Given** a curated gold dataset with 150 samples, **When** upload completes, **Then** the dataset is visible in Phoenix UI datasets tab
2. **Given** dataset samples have categories, **When** viewed in Phoenix, **Then** category metadata is visible for filtering
3. **Given** a dataset with the same name exists, **When** upload runs, **Then** the operator can choose to version or replace the existing dataset

---

### Edge Cases

- What happens when Phoenix is unreachable during batch evaluation? System logs error and retries with exponential backoff; after max retries, reports partial results.
- What happens when LLM rate limits are hit during evaluation? Concurrency is reduced and evaluation continues at slower pace.
- What happens when a trace is missing required fields (no context or no answer)? That trace is skipped with a warning log, evaluation continues for other traces.
- What happens when document parsing fails during synthetic generation? Document is skipped with error logged, generation continues with remaining documents.
- What happens when all evaluations in a batch fail? System completes with error summary rather than throwing exception.

## Requirements *(mandatory)*

### Functional Requirements

**Evaluator Infrastructure**

- **FR-001**: System MUST provide an evaluator factory that creates Phoenix LLM-as-Judge evaluator instances (HallucinationEvaluator, QAEvaluator, RelevanceEvaluator)
- **FR-002**: System MUST support configurable LLM model selection for evaluators (using existing LLM configuration patterns)
- **FR-003**: Each evaluator MUST return a score in the 0.0 to 1.0 range and an explanation string

**Batch Evaluation Runner**

- **FR-004**: System MUST provide a CLI script to trigger batch evaluation manually (operator-initiated)
- **FR-005**: System MUST fetch traces from Phoenix within a configurable time window (default: last 24 hours)
- **FR-006**: System MUST run evaluations asynchronously with configurable concurrency (default: 10 concurrent evaluations)
- **FR-007**: System MUST log evaluation results back to Phoenix traces as annotations
- **FR-008**: System MUST continue processing remaining traces when individual evaluations fail (graceful degradation)

**RAGAS Integration**

- **FR-009**: System MUST support RAGAS v0.4+ metrics: Faithfulness, AnswerRelevancy, ContextPrecision, ContextRecall
- **FR-010**: System MUST use RAGAS SingleTurnSample API for sample representation
- **FR-011**: System MUST use RAGAS metric.ascore() async API for score computation
- **FR-012**: RAGAS metrics MUST return scores in the 0.0 to 1.0 range

**Golden Dataset Generation**

- **FR-013**: System MUST generate synthetic Q&A pairs from knowledge base documents using RAGAS TestsetGenerator
- **FR-014**: System MUST support targeting a specific sample count for generation (default: 200)
- **FR-015**: Generated samples MUST include: question, expected answer, source context references, and difficulty category

**Dataset Curation**

- **FR-016**: System MUST provide a CLI command with interactive prompts for marking samples as approved or rejected (one-by-one review workflow)
- **FR-017**: System MUST support categorizing samples into at least 6 categories (e.g., factual, reasoning, comparison, procedural, clarification, multi-hop)
- **FR-018**: System MUST export only approved samples to the gold dataset
- **FR-019**: System MUST store silver and gold datasets locally in JSON Lines format (.jsonl)

**Phoenix Dataset Integration**

- **FR-020**: System MUST upload curated datasets to Phoenix using the Phoenix datasets API
- **FR-021**: Uploaded datasets MUST include sample metadata (category, source references)
- **FR-022**: System MUST support dataset versioning or replacement when uploading

### Key Entities

- **Evaluation**: A quality assessment of a single RAG trace, including evaluator type, score, explanation, and trace reference
- **EvaluationBatch**: A collection of evaluations run together, with metadata about time window, evaluator types, and aggregate statistics
- **RAGSample**: A single RAG interaction sample containing question, retrieved contexts, generated answer, and optional ground truth
- **GoldenDataset**: A curated collection of RAG samples approved for testing, organized by category
- **SilverSample**: A generated Q&A pair awaiting curation, including approval status and rejection reason if applicable

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Batch evaluation processes 100 traces in under 5 minutes (given default concurrency of 10)
- **SC-002**: All RAGAS metrics return valid scores in the 0.0 to 1.0 range for well-formed RAG samples
- **SC-003**: Golden dataset contains at least 150 curated samples after curation process
- **SC-004**: Curated samples span at least 6 distinct categories with minimum 10 samples per category
- **SC-005**: Uploaded dataset is visible and searchable in Phoenix UI datasets tab
- **SC-006**: System maintains 95%+ evaluation completion rate even when individual traces have issues (graceful degradation)
- **SC-007**: Evaluation operations do not block main RAG request processing (runs as separate background process)
- **SC-008**: All evaluation operations produce structured logs suitable for debugging and monitoring

## Clarifications

### Session 2026-02-11

- Q: How should evaluation data handle sensitive information (PII in RAG traces)? → A: No additional PII handling - inherit existing system's data handling posture
- Q: How do operators mark samples as approved/rejected during curation? → A: CLI command with interactive prompts (review samples one-by-one)
- Q: How is batch evaluation triggered? → A: Manual CLI script (operator runs command when needed)
- Q: What format for local dataset storage (silver/gold samples)? → A: JSON Lines (.jsonl) - one JSON object per line
- Q: Should evaluation results be retained locally or only in Phoenix? → A: Phoenix only - no local retention of evaluation results

## Assumptions

- Phoenix is already configured and accessible (existing observability infrastructure in place)
- LLM access is available for LLM-as-Judge evaluators (using existing LLM configuration)
- Knowledge base documents are accessible for synthetic dataset generation
- RAGAS v0.4+ is used (not earlier versions with different APIs)
- Evaluations run as a separate offline process, not in the request path
- Users have familiarity with Phoenix UI for viewing datasets and annotations
- Evaluation data inherits the same data sensitivity handling as the main RAG system (no additional PII processing required)
- Phoenix is the sole system of record for evaluation results (no local retention required)

## Out of Scope

- Experiment framework integration (future phase)
- Real-time production scoring / online evaluations (future phase)
- Human feedback UI integration (future phase)
- Custom evaluator development (only using Phoenix and RAGAS built-in evaluators)
- Automated regression detection and alerting
