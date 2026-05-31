# CLI Interfaces: RAG Evaluation Pipeline Enhancements

**Branch**: `002-rag-eval-enhancements` | **Date**: 2026-02-13

## Overview

This feature adds 4 new CLI scripts and 1 Makefile target. All scripts follow existing patterns:
- Located in `scripts/` directory
- Use `argparse` for argument parsing
- Use `rich` for formatted console output
- Support `--help` for usage documentation
- Exit with code 0 on success, non-zero on failure

---

## 1. Download Documents (`scripts/download_documents.py`)

Downloads source documents (PDFs) from GCS to local `data/documents/` directory.

### Usage

```bash
# Download all documents from default GCS prefix
uv run python scripts/download_documents.py

# List available documents without downloading
uv run python scripts/download_documents.py --list

# Download to custom local path
uv run python scripts/download_documents.py --output data/custom-docs/

# Download from specific GCS prefix
uv run python scripts/download_documents.py --prefix "custom/prefix/"

# Force re-download (ignore existing files)
uv run python scripts/download_documents.py --force
```

### Arguments

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `--output` | `str` | `data/documents/` | Local directory for downloaded files |
| `--prefix` | `str` | `$GCS_DOCUMENTS_PREFIX` | GCS path prefix |
| `--list` | flag | - | List available files without downloading |
| `--force` | flag | - | Re-download even if local file exists |

### Output Format

```
GCS Document Download

Bucket: my-bucket
Prefix: raw_evaluation_data/
Local:  data/documents/

Found 3 documents:
  • knowledge-base-v1.pdf (2.4 MB, 2026-02-10)
  • faq-guide.pdf (1.1 MB, 2026-02-12)
  • product-manual.pdf (5.2 MB, 2026-02-13)

Downloading 2 files (1 already exists)...
  ✓ faq-guide.pdf (1.1 MB)
  ✓ product-manual.pdf (5.2 MB)
  ⊘ knowledge-base-v1.pdf (already exists)

Downloaded 2 files (8.7 MB) in 4.2s
```

### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Success (all files downloaded or already exist) |
| 1 | Configuration error (missing credentials) |
| 2 | GCS connection error |
| 3 | Download error (partial failure) |

---

## 2. Upload Report (`scripts/upload_report.py`)

Uploads comparison reports (Markdown) to GCS reports prefix.

### Usage

```bash
# Upload specific report
uv run python scripts/upload_report.py data/reports/comparison-report.md

# Upload with custom GCS destination
uv run python scripts/upload_report.py report.md --prefix "custom/reports/"

# Dry run (show what would be uploaded)
uv run python scripts/upload_report.py report.md --dry-run
```

### Arguments

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `file` | positional | required | Local report file path |
| `--prefix` | `str` | `$GCS_REPORTS_PREFIX` | GCS destination prefix |
| `--dry-run` | flag | - | Show what would be uploaded |

### Output Format

```
GCS Report Upload

Local:  data/reports/comparison-report-2026-02-13.md
Bucket: my-bucket
Prefix: evaluation/reports/

Uploading... ✓

Uploaded successfully (45 KB) in 1.2s
GCS URL: gs://my-bucket/evaluation/reports/comparison-report-2026-02-13.md
```

### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Success |
| 1 | Configuration error |
| 2 | Local file not found |
| 3 | Upload failed |

---

## 3. Run Model Comparison (`scripts/run_model_comparison.py`)

Runs evaluation on multiple models with the same dataset.

### Usage

```bash
# Compare default models on Phoenix dataset
uv run python scripts/run_model_comparison.py --dataset gold-dataset-2026-02-13

# Compare specific models
uv run python scripts/run_model_comparison.py \
    --dataset gold-dataset-2026-02-13 \
    --models "vertex_ai/gemini-2.5-flash,gpt-4o,claude-3-5-sonnet"

# Use local JSONL dataset
uv run python scripts/run_model_comparison.py \
    --dataset data/gold/curated.jsonl

# Dry run (show configuration without running)
uv run python scripts/run_model_comparison.py --dataset test --dry-run

# Generate report without uploading
uv run python scripts/run_model_comparison.py \
    --dataset gold-dataset-2026-02-13 \
    --no-upload

# Use specific judge model
uv run python scripts/run_model_comparison.py \
    --dataset gold-dataset-2026-02-13 \
    --judge-model vertex_ai/gemini-2.5-pro
```

### Arguments

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `--dataset` | `str` | required | Phoenix dataset name or local JSONL path |
| `--models` | `str` | from config | Comma-separated LiteLLM model strings |
| `--judge-model` | `str` | `vertex_ai/gemini-2.5-pro` | Model for evaluation judgments |
| `--metrics` | `str` | `faithfulness,answer_relevancy` | RAGAS metrics to compute |
| `--output` | `str` | `data/reports/` | Output directory for report |
| `--no-upload` | flag | - | Skip GCS upload |
| `--dry-run` | flag | - | Show configuration only |
| `--concurrency` | `int` | `5` | Max concurrent evaluations |

### Output Format

```
Model Comparison

Dataset: gold-dataset-2026-02-13 (100 samples)
Models:  gemini-2.5-flash, gpt-4o, claude-3-5-sonnet
Judge:   vertex_ai/gemini-2.5-pro
Metrics: faithfulness, answer_relevancy

Running evaluations...

  gemini-2.5-flash [████████████████████] 100/100 ✓
  gpt-4o           [████████████████████] 100/100 ✓
  claude-3-5-sonnet[████████████████████] 100/100 ✓

┌────────────────────┬─────────────┬──────────────┬─────────┬──────────┐
│ Model              │ Faithfulness│ Relevancy    │ Latency │ Cost     │
├────────────────────┼─────────────┼──────────────┼─────────┼──────────┤
│ gemini-2.5-flash   │ 0.85        │ 0.92         │ 1.2s    │ $0.05    │
│ gpt-4o             │ 0.88        │ 0.90         │ 2.1s    │ $0.25    │
│ claude-3-5-sonnet  │ 0.87        │ 0.91         │ 1.8s    │ $0.18    │
└────────────────────┴─────────────┴──────────────┴─────────┴──────────┘

Report saved: data/reports/comparison-report-2026-02-13-143022.md
Results logged to Phoenix: http://localhost:6006/experiments

Completed in 8m 23s
```

### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Success (all models evaluated) |
| 1 | Configuration error |
| 2 | Dataset not found |
| 3 | All models failed |
| 4 | Partial failure (some models failed, report generated) |

---

## 4. Unified Workflow (`scripts/eval_full.py`)

Orchestrates the complete evaluation workflow as a single command.

### Usage

```bash
# Run complete workflow with defaults
uv run python scripts/eval_full.py

# Skip document download (use existing local docs)
uv run python scripts/eval_full.py --skip-download

# Specify models for comparison
uv run python scripts/eval_full.py --models "vertex_ai/gemini-2.5-flash,gpt-4o"

# Use specific dataset name
uv run python scripts/eval_full.py --dataset-name gold-eval-2026-02

# Dry run (show workflow steps)
uv run python scripts/eval_full.py --dry-run
```

### Arguments

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `--skip-download` | flag | - | Skip GCS document download |
| `--skip-generate` | flag | - | Skip synthetic dataset generation |
| `--skip-curate` | flag | - | Skip LLM curation |
| `--skip-upload` | flag | - | Skip report upload to GCS |
| `--models` | `str` | from config | Comma-separated models for comparison |
| `--dataset-name` | `str` | auto-generated | Phoenix dataset name |
| `--samples` | `int` | `100` | Number of samples to generate |
| `--dry-run` | flag | - | Show workflow without executing |

### Workflow Steps

```
Full Evaluation Workflow

Step 1/6: Download documents from GCS
          ✓ Downloaded 3 files (8.7 MB)

Step 2/6: Generate synthetic dataset
          ✓ Generated 120 samples → data/silver/generated.jsonl

Step 3/6: Curate dataset with LLM
          ✓ Approved 100/120 samples → data/gold/curated.jsonl

Step 4/6: Upload dataset to Phoenix
          ✓ Uploaded as 'gold-dataset-2026-02-13'

Step 5/6: Run model comparison
          ✓ Compared 3 models, report saved

Step 6/6: Upload report to GCS
          ✓ Uploaded comparison-report-2026-02-13.md

═══════════════════════════════════════════════════════════════

Workflow complete! (12m 34s)

Summary:
  Documents:  3 files from GCS
  Dataset:    100 samples (gold-dataset-2026-02-13)
  Models:     gemini-2.5-flash, gpt-4o, claude-3-5-sonnet
  Report:     Evaluation/Reports/comparison-report-2026-02-13.md

Phoenix:  http://localhost:6006/experiments
GCS:     gs://your-bucket/evaluation/reports/
```

### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Success |
| 1 | Configuration error |
| 10 | Step 1 failed (download) |
| 20 | Step 2 failed (generate) |
| 30 | Step 3 failed (curate) |
| 40 | Step 4 failed (Phoenix upload) |
| 50 | Step 5 failed (model comparison) |
| 60 | Step 6 failed (report upload) |

---

## 5. Makefile Target

### `make eval-full`

Wrapper for the unified workflow script.

```makefile
.PHONY: eval-full

eval-full:  ## Run complete evaluation workflow (FR-013)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Full Evaluation Workflow$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo "    $(MUTED)Download$(NC)  GCS → data/documents/"
	@echo "    $(MUTED)Generate$(NC)  Synthetic dataset"
	@echo "    $(MUTED)Curate$(NC)    LLM-assisted curation"
	@echo "    $(MUTED)Phoenix$(NC)   Upload dataset"
	@echo "    $(MUTED)Compare$(NC)   Multi-model evaluation"
	@echo "    $(MUTED)Report$(NC)    Upload to GCS"
	@echo ""
	uv run python scripts/eval_full.py
```

### Additional Targets

```makefile
eval-download:  ## Download documents from GCS
	uv run python scripts/download_documents.py

eval-compare:  ## Run model comparison (requires dataset in Phoenix)
	uv run python scripts/run_model_comparison.py --dataset $(DATASET)

eval-upload:  ## Upload report to GCS
	uv run python scripts/upload_report.py $(REPORT)
```

---

## Configuration File Support (FR-014)

All scripts support a YAML configuration file for default values.

### Location

`configs/evaluation.yaml`

### Schema

```yaml
# Evaluation pipeline configuration

gcs:
  bucket: "${GCS_BUCKET}"
  documents_prefix: "raw_evaluation_data/"
  reports_prefix: "evaluation/reports/"
  local_documents_path: "data/documents"
  local_reports_path: "data/reports"

dataset:
  default_name_pattern: "gold-dataset-{date}"
  target_samples: 100
  quality_threshold: 0.6

models:
  generation:
    - "vertex_ai/gemini-2.5-flash"
    - "gpt-4o"
    - "claude-3-5-sonnet"
  judge: "vertex_ai/gemini-2.5-pro"

metrics:
  - "faithfulness"
  - "answer_relevancy"

performance:
  concurrency: 5
```

### Usage

```bash
# Use custom config
uv run python scripts/eval_full.py --config configs/my-config.yaml

# Override specific values
uv run python scripts/eval_full.py --config configs/evaluation.yaml --models "gpt-4o"
```

---

## Environment Variables

All scripts respect these environment variables:

| Variable | Used By | Description |
|----------|---------|-------------|
| `GCS_BUCKET` | download, upload | GCS bucket name (required) |
| `GCS_DOCUMENTS_PREFIX` | download | Source documents prefix |
| `GCS_REPORTS_PREFIX` | upload | Reports destination prefix |
| `LLM_MODEL` | compare | Default generation model |
| `OBSERVABILITY__ENDPOINT` | compare, full | Phoenix server URL |

**Authentication**: Uses Google Cloud Application Default Credentials. Run `gcloud auth application-default login` for local development.
