# Feature Specification: RAG Evaluation Pipeline Enhancements

**Feature Branch**: `002-rag-eval-enhancements`
**Created**: 2026-02-13
**Status**: Draft
**Input**: User description: "Add GCS document management, model comparison capabilities, and unified evaluation workflow to the existing RAG evaluation pipeline."
**Depends On**: `001-rag-evaluation-pipeline` (existing Phoenix + RAGAS infrastructure)

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Download Source Documents from GCS (Priority: P1)

As an ML Engineer, I want to download source documents (PDFs) from a shared GCS bucket so that I can generate evaluation datasets from team-managed knowledge base documents.

**Why this priority**: Document access is foundational - synthetic dataset generation depends on having source documents available. Without automated download, teams waste time on manual file transfers.

**Independent Test**: Can be fully tested by configuring GCS credentials (Application Default Credentials), running a download command, and verifying PDFs appear in the local `data/documents/` directory.

**Acceptance Scenarios**:

1. **Given** a valid GCS configuration, **When** the operator runs download command, **Then** source documents (PDFs) are downloaded to the local `data/documents/` directory
2. **Given** a document already exists locally with the same name and size, **When** download runs, **Then** the system skips that file and reports "already exists"
3. **Given** GCS is unreachable, **When** download runs, **Then** the system reports a clear error with troubleshooting guidance
4. **Given** multiple documents exist in GCS, **When** the operator lists available files, **Then** all files are displayed with timestamps and sizes

---

### User Story 2 - Upload Comparison Report to GCS (Priority: P1)

As an ML Engineer, I want to upload evaluation comparison reports to GCS so that my team can review model performance results and share findings with stakeholders.

**Why this priority**: Report sharing enables team collaboration and decision-making. Stakeholders need access to evaluation results without requiring Phoenix access.

**Independent Test**: Can be tested by generating a comparison report, running upload command, and verifying the Markdown file appears in GCS `reports/` prefix.

**Acceptance Scenarios**:

1. **Given** a local comparison report (Markdown), **When** the operator runs upload command, **Then** the file is uploaded to GCS reports prefix with timestamped filename
2. **Given** a report with the same name exists in GCS, **When** upload runs, **Then** a new file is created with timestamp suffix (not overwritten)
3. **Given** upload completes successfully, **When** the operator checks GCS, **Then** report is visible and accessible to team members
4. **Given** upload fails mid-transfer, **When** retry runs, **Then** upload restarts cleanly without corrupted files

---

### User Story 3 - Single Command Evaluation Workflow (Priority: P1)

As a Developer, I want a single CLI command that downloads source documents, generates dataset, runs evaluation, and uploads comparison report so that I can run complete evaluation cycles without manual steps.

**Why this priority**: Reduces friction in the evaluation workflow from multiple manual commands to a single automated process.

**Independent Test**: Can be tested by running the unified command and verifying: documents downloaded, dataset generated, evaluation completed, results logged to Phoenix, comparison report uploaded to GCS.

**Acceptance Scenarios**:

1. **Given** valid GCS and Phoenix configuration, **When** the operator runs the unified evaluation command, **Then** documents are downloaded, dataset is generated, evaluation runs, results are logged to Phoenix, and comparison report is uploaded
2. **Given** evaluation completes, **When** the workflow finishes, **Then** a summary report shows metrics for each evaluator/metric type and is uploaded to GCS
3. **Given** one step fails (e.g., download), **When** failure occurs, **Then** subsequent steps are skipped and error is reported with recovery guidance

---

### User Story 4 - Compare Models on Same Dataset (Priority: P1)

As a Tech Lead, I want to run the same evaluation dataset against multiple LLM models so that I can make data-driven decisions about model selection.

**Why this priority**: Model comparison is the core value proposition - enables data-driven LLM selection for RAG generation.

**Independent Test**: Can be tested by running evaluation with 3 different models on the same 10-sample dataset and verifying comparison report shows metrics for each model.

**Acceptance Scenarios**:

1. **Given** a dataset and list of models (e.g., Gemini, GPT-4o, Claude), **When** model comparison runs, **Then** each model is evaluated on the same dataset
2. **Given** comparison completes, **When** results are viewed, **Then** a side-by-side comparison shows metrics per model
3. **Given** one model fails during comparison, **When** failure occurs, **Then** other models continue evaluation and failure is noted in report

---

### User Story 5 - Generate Model Comparison Report (Priority: P1)

As a Tech Lead, I want a formatted comparison report showing model performance differences so that I can share findings with stakeholders.

**Why this priority**: Reports enable communication and decision-making. Raw scores are less useful than formatted comparisons.

**Independent Test**: Can be tested by generating a comparison report after multi-model evaluation and verifying it contains tables, summaries, and recommendations.

**Acceptance Scenarios**:

1. **Given** completed multi-model evaluation results, **When** report generation runs, **Then** a Markdown report is created with comparison tables
2. **Given** report is generated, **When** viewed, **Then** it shows per-metric comparison, overall rankings, and cost estimates
3. **Given** statistically significant differences exist, **When** report is generated, **Then** significant differences are highlighted

---

### Edge Cases

- What happens when GCS authentication expires during a long operation? System uses Application Default Credentials which handle token refresh automatically.
- What happens when model comparison includes a model the user doesn't have access to? That model is skipped with warning; comparison continues with available models.
- What happens when dataset format doesn't match expected schema? Validation error reported with specific field issues; evaluation does not proceed.
- What happens when GCS bucket or prefix doesn't exist? Clear error message with instructions to create bucket or check path.
- What happens when no source documents exist in GCS? Clear message listing available prefixes; workflow exits gracefully.

## Requirements *(mandatory)*

### Functional Requirements

**GCS Dataset Management**

- **FR-001**: System MUST authenticate with GCS using Application Default Credentials (ADC) or service account key
- **FR-002**: System MUST download source documents (PDFs) from a configurable GCS bucket/prefix to local `data/documents/`
- **FR-003**: System MUST upload comparison reports (Markdown) to GCS reports prefix
- **FR-004**: System MUST support listing available source documents in GCS with metadata (timestamp, size)
- **FR-005**: System MUST skip download if local file matches remote version (size comparison)
- **FR-006**: System MUST store GCS configuration in environment variables (GCS_BUCKET, GCS_DOCUMENTS_PREFIX, GCS_REPORTS_PREFIX)

**Model Comparison Framework**

- **FR-007**: System MUST support running evaluations with multiple models in a single command
- **FR-008**: System MUST support model specification via configuration (list of LiteLLM model strings)
- **FR-009**: System MUST track per-model metrics separately during comparison runs
- **FR-010**: System MUST generate Markdown comparison reports with tables and summaries
- **FR-011**: Comparison reports MUST include: per-metric scores, overall rankings, latency comparison, and cost estimates where available

**Unified Workflow**

- **FR-012**: System MUST provide a CLI command that combines: download source documents, generate dataset, run evaluation (log to Phoenix), generate and upload comparison report to GCS
- **FR-013**: System MUST provide a Makefile target (`make eval-full`) that runs the complete workflow
- **FR-014**: System MUST support configuration file for workflow parameters (dataset name, models, metrics)
- **FR-015**: System MUST generate summary output after workflow completion

### Key Entities

- **SourceDocument**: A PDF or document file in GCS used for synthetic dataset generation (filename, size, last_modified)
- **GCSConfig**: Configuration for GCS authentication and bucket/prefix paths
- **ModelComparisonRun**: A multi-model evaluation run comparing RAG generation models (not evaluation judges); tracks answer quality results per generation model using a consistent evaluation judge
- **ComparisonReport**: Formatted output comparing model performance with metrics, rankings, and recommendations

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Source document download completes within 30 seconds per file up to 50MB
- **SC-002**: Comparison report upload completes within 30 seconds for files up to 10MB
- **SC-003**: Unified workflow (`make eval-full`) completes for 100-sample dataset in under 10 minutes
- **SC-004**: Model comparison runs complete for up to 5 models on the same dataset
- **SC-005**: Comparison reports are generated in under 10 seconds after evaluation completes
- **SC-006**: System correctly handles GCS credential refresh without user intervention during long operations
- **SC-007**: Evaluation results from model comparison appear correctly in Phoenix UI

## Assumptions

- GCS access is available via Google Cloud project with appropriate IAM permissions (Storage Object Viewer, Storage Object Creator)
- GCS bucket structure follows convention: `documents/` prefix for source PDFs, `reports/` prefix for comparison reports
- Existing Phoenix + RAGAS infrastructure from 001-rag-evaluation-pipeline is functional
- LiteLLM provides unified access to Gemini, GPT-4, and Claude models
- Cost estimates for model comparison are available via LiteLLM's cost tracking
- Users have valid API keys for each model they want to compare
- GCS operations are infrequent (max ~1 download/upload per day); simple retry logic sufficient

## Clarifications

### Session 2026-02-13

- Q: How should GCS API rate limits be handled? → A: Simple retry with exponential backoff (3 attempts max); low priority given infrequent usage (max 1 download/day)
- Q: What is being compared in model comparison framework? → A: RAG generation models (compare answer quality from different LLMs); evaluation judge model stays consistent
- Q: What should be uploaded to GCS after unified workflow completes? → A: Comparison report only (Markdown); raw evaluation results logged to Phoenix only
- Q: What content is stored in GCS? → A: Source documents (PDFs) for download, not JSONL datasets; JSONL generation happens locally from downloaded PDFs
- Q: Should agent metrics (ToolCallAccuracy, TrajectoryEfficiency) be included? → A: No - removed from scope. RAG pipeline has fixed flow (no dynamic tool selection). Existing RAGAS metrics sufficient for RAG quality. Agent metrics deferred to future feature if autonomous agent capabilities are added.

### Session 2026-02-16

- Q: Was the switch from OneDrive to GCS intentional? → A: Yes, GCS was chosen for better integration with existing Google Cloud infrastructure (Vertex AI, BigQuery). Specs updated to reflect this decision.

## Out of Scope

- GCS Console/web interface for dataset management (CLI only)
- Real-time model comparison during production requests
- Automated model switching based on comparison results
- Agent evaluation metrics (ToolCallAccuracy, AgentGoalAccuracy, TrajectoryEfficiency) - deferred to future feature when autonomous agent capabilities are added
- S3 or Azure Blob integration (GCS only)
- Cross-project GCS access (single project per configuration)
