# Implementation Plan: RAG Evaluation Pipeline Enhancements

**Branch**: `002-rag-eval-enhancements` | **Date**: 2026-02-13 | **Spec**: [spec.md](spec.md)
**Input**: Feature specification from `/specs/002-rag-eval-enhancements/spec.md`

## Summary

Add GCS document management, model comparison capabilities, and unified evaluation workflow to the existing RAG evaluation pipeline. This feature enables:
1. **GCS Integration**: Download source PDFs from GCS for synthetic dataset generation, upload comparison reports for team sharing
2. **Model Comparison**: Evaluate multiple RAG generation models on the same dataset, track per-model metrics
3. **Unified Workflow**: Single `make eval-full` command that orchestrates the complete evaluation cycle

## Technical Context

**Language/Version**: Python 3.13 (existing project uses `requires-python = ">=3.13"`)
**Primary Dependencies**:
- Google Cloud Storage SDK (`google-cloud-storage`) for GCS
- LiteLLM (existing) for multi-model access
- Phoenix + RAGAS (existing) for evaluation infrastructure
- Rich (existing) for CLI output

**Storage**: JSON Lines (.jsonl) files for silver/gold datasets; Phoenix for evaluation results
**Testing**: pytest with pytest-asyncio (existing infrastructure)
**Target Platform**: Linux/macOS CLI (consistent with existing scripts)
**Project Type**: Single project with src-layout (`src/retrieval_agent/`)
**Performance Goals**:
- SC-001: Download ≤30s per 50MB file
- SC-003: Full workflow ≤10 minutes for 100 samples
- SC-005: Report generation ≤10 seconds

**Constraints**:
- Must integrate with existing evaluation scripts (`generate_synthetic_dataset.py`, `curate_dataset_llm.py`, `upload_dataset_to_phoenix.py`, `run_experiment.py`)
- GCS operations are infrequent (max 1/day); simple retry logic sufficient
- Evaluation judge model stays consistent across model comparisons

**Scale/Scope**: Up to 5 models compared per run, 100-sample datasets

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | Status | Notes |
|-----------|--------|-------|
| Library-First | ✅ Pass | New modules go in `src/retrieval_agent/` (GCS client, model comparison) |
| CLI Interface | ✅ Pass | New CLI scripts in `scripts/`, Makefile target `make eval-full` |
| Test-First | ✅ Pass | Tests will be added for new modules in `tests/unit/` and `tests/integration/` |
| Integration Testing | ✅ Pass | GCS integration tests with mocked GCS API |
| Observability | ✅ Pass | Phoenix integration already exists; model comparison results logged to Phoenix |
| Simplicity | ✅ Pass | Simple retry logic (no complex rate limiting); sequential workflow |

*No constitution violations. Proceeding with Phase 0.*

## Project Structure

### Documentation (this feature)

```text
specs/002-rag-eval-enhancements/
├── spec.md              # Feature specification (complete)
├── plan.md              # This file
├── research.md          # Phase 0 output
├── data-model.md        # Phase 1 output
├── quickstart.md        # Phase 1 output
├── contracts/           # Phase 1 output (CLI interfaces)
└── tasks.md             # Phase 2 output (/speckit.tasks command)
```

### Source Code (repository root)

```text
src/retrieval_agent/
├── gcs/                    # NEW: GCS integration module
│   ├── __init__.py
│   ├── client.py                # Microsoft Graph API client
│   ├── config.py                # GCS configuration
│   └── operations.py            # Download/upload operations
│
├── evaluation/                  # EXISTING: Extend with model comparison
│   ├── model_comparison.py      # NEW: Multi-model evaluation runner
│   ├── comparison_report.py     # NEW: Report generation
│   └── ... (existing files)
│
└── datasets/                    # EXISTING: No changes needed
    └── ... (existing files)

scripts/
├── download_documents.py        # NEW: GCS document download CLI
├── upload_report.py             # NEW: GCS report upload CLI
├── run_model_comparison.py      # NEW: Model comparison CLI
├── eval_full.py                 # NEW: Unified workflow runner
└── ... (existing scripts)

tests/
├── unit/
│   ├── test_gcs_client.py  # NEW
│   └── test_model_comparison.py # NEW
└── integration/
    └── test_gcs_operations.py  # NEW (with mocked Graph API)
```

**Structure Decision**: Extends existing `src/retrieval_agent/` layout. New `gcs/` module for Microsoft Graph integration. Model comparison extends existing `evaluation/` module. New CLI scripts follow existing patterns in `scripts/`.

## Complexity Tracking

> No constitution violations to justify.

| Violation | Why Needed | Simpler Alternative Rejected Because |
|-----------|------------|-------------------------------------|
| N/A | - | - |
