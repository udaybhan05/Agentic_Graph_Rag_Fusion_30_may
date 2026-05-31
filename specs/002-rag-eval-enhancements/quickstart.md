# Quickstart: RAG Evaluation Pipeline Enhancements

**Branch**: `002-rag-eval-enhancements` | **Date**: 2026-02-13

## Prerequisites

Before using this feature, ensure you have:

1. **Existing evaluation infrastructure** from `001-rag-evaluation-pipeline`:
   - Phoenix running (`make phoenix-up`)
   - RAG agent running (`make agent-real`)
   - Valid LLM API keys (Vertex AI, OpenAI, or Anthropic)

2. **GCS access** (for document download/report upload):
   - Google Cloud project with Cloud Storage enabled
   - Service account or user credentials with `Storage Object Viewer` and `Storage Object Creator` roles

---

## 1. GCS Setup (One-time)

### Option A: Service Account (Recommended for Production)

1. Go to [Google Cloud Console](https://console.cloud.google.com) → IAM & Admin → Service Accounts
2. Click "Create Service Account"
3. Configure:
   - Name: `rag-evaluation-pipeline`
   - Description: "Service account for RAG evaluation document management"
4. Grant roles:
   - `Storage Object Viewer` (for reading documents)
   - `Storage Object Creator` (for uploading reports)
5. Create and download JSON key file
6. Set environment variable:
   ```bash
   export GOOGLE_APPLICATION_CREDENTIALS=/path/to/service-account-key.json
   ```

### Option B: User Credentials (Development)

```bash
# Authenticate with your Google account
gcloud auth application-default login

# This creates credentials at ~/.config/gcloud/application_default_credentials.json
```

### Create GCS Bucket Structure

In your GCS bucket, create the following prefix structure:
```
your-bucket/
├── raw_evaluation_data/    ← Place source PDFs here
└── evaluation/reports/     ← Comparison reports will be uploaded here
```

---

## 2. Environment Configuration

Add to your `.env` file:

```bash
# GCS Integration
GCS_BUCKET=your-gcs-bucket-name

# Optional: Custom path prefixes (defaults shown)
GCS_DOCUMENTS_PREFIX=raw_evaluation_data/
GCS_REPORTS_PREFIX=evaluation/reports/

# Model Comparison (optional, can override via CLI)
# Generation models to compare (comma-separated LiteLLM format)
COMPARISON_MODELS=vertex_ai/gemini-2.5-flash,gpt-4o,claude-3-5-sonnet

# Judge model for evaluations (stays consistent across comparisons)
JUDGE_MODEL=vertex_ai/gemini-2.5-pro
```

---

## 3. Install Dependencies

```bash
# Install with GCS support
uv sync --extra gcs --extra evaluation

# Or manually add to pyproject.toml:
# [project.optional-dependencies]
# gcs = ["google-cloud-storage>=2.14.0"]
```

---

## 4. Quick Test

### Test GCS Connection

```bash
# List available documents (doesn't download)
uv run python scripts/download_documents.py --list

# Expected output:
# Found 3 documents:
#   • knowledge-base.pdf (2.4 MB)
#   • faq-guide.pdf (1.1 MB)
#   • product-manual.pdf (5.2 MB)
```

### Test Document Download

```bash
# Download documents to data/documents/
uv run python scripts/download_documents.py

# Verify
ls -la data/documents/
```

### Test Model Comparison (Dry Run)

```bash
# Requires Phoenix dataset from previous evaluation
uv run python scripts/run_model_comparison.py \
    --dataset gold-dataset-2026-02-12 \
    --dry-run
```

---

## 5. Run Full Workflow

### Single Command

```bash
# Complete workflow: download → generate → curate → upload → compare → report
make eval-full
```

### Step-by-Step

```bash
# 1. Download source documents from GCS
uv run python scripts/download_documents.py

# 2. Generate synthetic dataset (existing script)
uv run python scripts/generate_synthetic_dataset.py \
    --documents data/documents/ \
    --output data/silver/generated.jsonl

# 3. Curate with LLM (existing script)
uv run python scripts/curate_dataset_llm.py \
    --silver data/silver/generated.jsonl \
    --gold data/gold/curated.jsonl

# 4. Upload to Phoenix (existing script)
uv run python scripts/upload_dataset_to_phoenix.py \
    --gold data/gold/curated.jsonl \
    --name gold-dataset-2026-02-13

# 5. Run model comparison (NEW)
uv run python scripts/run_model_comparison.py \
    --dataset gold-dataset-2026-02-13 \
    --models "vertex_ai/gemini-2.5-flash,gpt-4o,claude-3-5-sonnet"

# 6. Upload report to GCS (NEW)
uv run python scripts/upload_report.py \
    data/reports/comparison-report-2026-02-13.md
```

---

## 6. View Results

### Phoenix UI

```bash
# Open Phoenix
open http://localhost:6006

# Navigate to:
# - Datasets: View uploaded gold dataset
# - Experiments: View model comparison results
```

### GCS

Check `gs://your-bucket/evaluation/reports/` for the comparison report:

```bash
# List uploaded reports
gsutil ls gs://your-bucket/evaluation/reports/
```

### Local Report

```bash
# View generated report
cat data/reports/comparison-report-*.md
```

---

## Common Operations

### Compare Specific Models

```bash
# Compare only Gemini and GPT-4
uv run python scripts/run_model_comparison.py \
    --dataset gold-dataset-2026-02-13 \
    --models "vertex_ai/gemini-2.5-flash,gpt-4o"
```

### Skip GCS (Local Testing)

```bash
# Use existing local documents, skip upload
uv run python scripts/eval_full.py \
    --skip-download \
    --skip-upload
```

### Use Custom Configuration

```bash
# Create configs/evaluation.yaml with your settings
uv run python scripts/eval_full.py --config configs/evaluation.yaml
```

### Re-run Comparison on Existing Dataset

```bash
# Skip generation steps, just run comparison
uv run python scripts/run_model_comparison.py \
    --dataset gold-dataset-2026-02-13
```

---

## Troubleshooting

### GCS Authentication Error

```
Error: google.auth.exceptions.DefaultCredentialsError: Could not automatically determine credentials
```

**Fix**: Ensure Application Default Credentials are configured:
- For development: Run `gcloud auth application-default login`
- For production: Set `GOOGLE_APPLICATION_CREDENTIALS` to your service account key path

### Permission Denied

```
Error: 403 Forbidden: Access denied
```

**Fix**: Ensure your credentials have the required IAM roles:
- `Storage Object Viewer` for reading documents
- `Storage Object Creator` for uploading reports

### Bucket Not Found

```
Error: 404 The specified bucket does not exist
```

**Fix**: Verify `GCS_BUCKET` environment variable matches your actual bucket name.

### Model Not Found

```
Error: Model 'gpt-4o' not found
```

**Fix**: Verify API key is set (`OPENAI_API_KEY`) and model name is correct.

### Phoenix Connection Error

```
Error: Failed to connect to Phoenix
```

**Fix**: Start Phoenix with `make phoenix-up` and verify it's running on port 6006.

---

## Configuration Reference

### Environment Variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `GCS_BUCKET` | Yes* | - | GCS bucket name |
| `GCS_DOCUMENTS_PREFIX` | No | `raw_evaluation_data/` | Source documents prefix |
| `GCS_REPORTS_PREFIX` | No | `evaluation/reports/` | Reports destination prefix |
| `COMPARISON_MODELS` | No | (from config) | Default models to compare |
| `JUDGE_MODEL` | No | `vertex_ai/gemini-2.5-pro` | Evaluation judge model |
| `OBSERVABILITY__ENDPOINT` | No | `http://localhost:6006/v1/traces` | Phoenix URL |

*Required only for GCS features. Can be skipped with `--skip-download` and `--skip-upload`.

### Makefile Targets

| Target | Description |
|--------|-------------|
| `make eval-full` | Complete evaluation workflow |
| `make eval-download` | Download documents from GCS |
| `make eval-compare DATASET=name` | Run model comparison |
| `make eval-upload REPORT=path` | Upload report to GCS |
