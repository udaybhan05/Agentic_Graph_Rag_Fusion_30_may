# Research: RAG Evaluation Pipeline Enhancements

**Branch**: `002-rag-eval-enhancements` | **Date**: 2026-02-13

## Research Topics

### 1. GCS Python SDK Selection

**Decision**: Use `google-cloud-storage` (PyPI: `google-cloud-storage`)

**Rationale**:
- Official Google Cloud SDK with full feature support
- Actively maintained with strong community support
- Native async support via `google-cloud-storage[aio]`
- Seamless integration with other Google Cloud services (Vertex AI, BigQuery)
- Application Default Credentials (ADC) simplify authentication

**Alternatives Considered**:
| Option | Pros | Cons | Why Rejected |
|--------|------|------|--------------|
| `gcsfs` | Filesystem-like API | Extra abstraction layer | Overkill for simple file ops |
| `boto3` with GCS | Familiar S3-like API | Requires additional configuration | Not native GCS |
| Direct HTTP/httpx | Full control | Manual auth, more code | Reinvents the wheel |
| OneDrive | Microsoft ecosystem | Different cloud provider | Not aligned with existing Vertex AI infrastructure |

**Usage Pattern**:
```python
from google.cloud import storage

client = storage.Client()
bucket = client.bucket("my-bucket")

# Download
blob = bucket.blob("documents/source.pdf")
blob.download_to_filename("local.pdf")

# Upload
blob = bucket.blob("reports/comparison.md")
blob.upload_from_filename("report.md")
```

**Authentication**: Uses Application Default Credentials (ADC) - no explicit credentials needed when running locally with `gcloud auth application-default login`.

---

### 2. GCS Authentication Pattern

**Decision**: Use Application Default Credentials (ADC) for authentication

**Rationale**:
- Standard approach for Google Cloud services
- Works seamlessly with local development (`gcloud auth application-default login`)
- Works in GCP environments (GKE, Cloud Run, Compute Engine) via service account
- No explicit credentials needed in code
- Aligns with existing Vertex AI authentication

**Configuration** (from spec FR-006):
```bash
GCS_BUCKET=my-evaluation-bucket
GCS_DOCUMENTS_PREFIX=raw_evaluation_data/
GCS_REPORTS_PREFIX=evaluation/reports/
```

**Authentication Methods** (in order of precedence):
1. `GOOGLE_APPLICATION_CREDENTIALS` environment variable
2. User credentials from `gcloud auth application-default login`
3. GCP service account (when running in GCP)

**Code Pattern**:
```python
from google.cloud import storage

# ADC handles authentication automatically
client = storage.Client()
bucket = client.bucket(os.environ["GCS_BUCKET"])
```

**Alternatives Considered**:
| Option | Why Rejected |
|--------|--------------|
| Explicit service account key | Security risk, hard to rotate |
| OAuth2 web flow | Not suitable for CLI/automated workflows |
| Workload Identity Federation | Adds complexity for simple use case |

---

### 3. LiteLLM Cost Tracking

**Decision**: Use `litellm.completion_cost()` function for per-call cost calculation

**Rationale**:
- Built-in function, no custom callbacks needed
- Works with all LiteLLM-supported providers (Gemini, GPT-4, Claude)
- Returns USD cost based on token counts and model pricing

**Usage Pattern**:
```python
import litellm

response = litellm.completion(
    model="vertex_ai/gemini-2.5-flash",
    messages=[...],
)

# Calculate cost after the call
cost_usd = litellm.completion_cost(
    model=response.model,
    prompt=prompt,
    completion=response.choices[0].message.content,
)

# Or using response object directly
cost_usd = litellm.completion_cost(completion_response=response)
```

**Token Tracking**:
```python
# Token counts are in response.usage
tokens = {
    "prompt_tokens": response.usage.prompt_tokens,
    "completion_tokens": response.usage.completion_tokens,
    "total_tokens": response.usage.total_tokens,
}
```

**Alternatives Considered**:
| Option | Why Rejected |
|--------|--------------|
| Custom callbacks | More code, same result |
| Manual token counting | Error-prone, doesn't handle all models |
| External cost tracking service | Overkill for this use case |

---

### 4. Model Comparison Architecture

**Decision**: Sequential evaluation with aggregated metrics per model

**Rationale**:
- Simpler than parallel model execution
- Existing evaluation infrastructure handles single-model runs
- Easy to add error isolation per model (one model failure doesn't stop others)

**Architecture**:
```
ModelComparisonRun
├── models: ["vertex_ai/gemini-2.5-flash", "gpt-4o", "claude-3-5-sonnet"]
├── dataset: GoldenDataset (from Phoenix or local JSONL)
├── judge_model: "vertex_ai/gemini-2.5-pro" (consistent across comparisons)
└── results: {
      "gemini-2.5-flash": ModelEvaluationResult,
      "gpt-4o": ModelEvaluationResult,
      "claude-3-5-sonnet": ModelEvaluationResult
    }

ModelEvaluationResult
├── model_id: str
├── metrics: dict[str, float]  # e.g., {"faithfulness": 0.85, "answer_relevancy": 0.92}
├── total_cost_usd: float
├── total_latency_ms: float
├── error_rate: float
└── sample_results: list[SampleResult]
```

**Comparison Report Structure** (Markdown):
```markdown
# Model Comparison Report

## Summary
| Model | Avg Faithfulness | Avg Relevancy | Avg Latency | Total Cost |
|-------|-----------------|---------------|-------------|------------|
| Gemini 2.5 Flash | 0.85 | 0.92 | 1.2s | $0.05 |
| GPT-4o | 0.88 | 0.90 | 2.1s | $0.25 |

## Detailed Results
[Per-sample breakdown by model]

## Recommendations
[Statistical significance notes, cost/quality tradeoffs]
```

---

### 5. Unified Workflow Orchestration

**Decision**: Python script (`eval_full.py`) orchestrating existing scripts via subprocess

**Rationale**:
- Reuses existing scripts without modification
- Clear step-by-step logging
- Easy to add/remove steps
- Makefile target (`make eval-full`) provides single entry point

**Workflow Steps**:
```python
WORKFLOW_STEPS = [
    ("Download documents", "download_documents.py"),
    ("Generate dataset", "generate_synthetic_dataset.py"),  # existing
    ("Curate dataset", "curate_dataset_llm.py"),            # existing
    ("Upload to Phoenix", "upload_dataset_to_phoenix.py"),  # existing
    ("Run model comparison", "run_model_comparison.py"),     # new
    ("Upload report", "upload_report.py"),                   # new
]
```

**Error Handling**:
- Stop workflow on step failure (fail-fast)
- Log which step failed with recovery guidance
- Support `--skip-download` for local testing

**Alternatives Considered**:
| Option | Why Rejected |
|--------|--------------|
| Refactor all scripts into library | Large scope change, existing scripts work well |
| Airflow/Prefect DAG | Overkill for infrequent (~daily) runs |
| Shell script orchestration | Less error handling, harder to maintain |

---

### 6. File Change Detection (GCS)

**Decision**: Name + size comparison for duplicate detection

**Rationale**:
- Spec FR-005 says "skip download if local file matches remote version"
- Full checksum (MD5/CRC32) available from GCS metadata but adds API call overhead
- Name + size is sufficient for infrequent updates and catches most changes

**Implementation**:
```python
def should_download(blob, local_path: Path) -> bool:
    if not local_path.exists():
        return True

    local_size = local_path.stat().st_size
    remote_size = blob.size

    return local_size != remote_size
```

**Alternatives Considered**:
| Option | Why Rejected |
|--------|--------------|
| MD5 hash comparison | Requires extra API call, overkill for use case |
| CRC32C comparison | Same overhead as MD5 |
| Always re-download | Wastes bandwidth for unchanged files |

---

## Dependencies to Add

Add to `pyproject.toml` under `[project.optional-dependencies]`:

```toml
gcs = [
    "google-cloud-storage>=2.14.0",
]
```

This keeps GCS dependencies optional for users who don't need this feature.

---

## Summary of Decisions

| Topic | Decision | Key Reason |
|-------|----------|------------|
| Storage SDK | `google-cloud-storage` | Official SDK, ADC auth, Vertex AI alignment |
| Authentication | Application Default Credentials | Seamless local/cloud operation |
| Cost Tracking | `litellm.completion_cost()` | Built-in, works across providers |
| Model Comparison | Sequential with aggregated metrics | Simpler, error-isolated |
| Workflow | Python workflow runner + subprocess | Reuses existing scripts |
| File Detection | Name + size comparison | Fast, sufficient for use case |
