# Data Model: RAG Evaluation Pipeline Enhancements

**Branch**: `002-rag-eval-enhancements` | **Date**: 2026-02-13

## Entity Relationship Diagram

```
┌─────────────────────┐
│   GCSConfig         │
├─────────────────────┤
│ bucket              │
│ documents_prefix    │
│ reports_prefix      │
└─────────────────────┘
         │
         │ configures
         ▼
┌─────────────────────┐       downloads      ┌─────────────────────┐
│   GCSClient    │──────────────────────▶│   SourceDocument    │
├─────────────────────┤                       ├─────────────────────┤
│ download_documents()│                       │ filename            │
│ upload_report()     │                       │ size_bytes          │
│ list_documents()    │                       │ last_modified       │
└─────────────────────┘                       │ local_path          │
         │                                    └─────────────────────┘
         │ uploads                                     │
         ▼                                            │ used by
┌─────────────────────┐                               ▼
│  ComparisonReport   │◀──────────────────────────────┐
├─────────────────────┤                               │
│ title               │       ┌─────────────────────┐ │
│ generated_at        │       │ ModelComparisonRun  │─┘
│ models_compared     │◀──────├─────────────────────┤
│ summary_table       │       │ run_id              │
│ detailed_results    │       │ models              │
│ recommendations     │       │ dataset_name        │
│ markdown_content    │       │ judge_model         │
└─────────────────────┘       │ results             │
                              │ started_at          │
                              │ completed_at        │
                              └─────────────────────┘
                                       │
                                       │ contains
                                       ▼
                              ┌─────────────────────┐
                              │ ModelEvaluationResult│
                              ├─────────────────────┤
                              │ model_id            │
                              │ metrics             │
                              │ total_cost_usd      │
                              │ avg_latency_ms      │
                              │ error_count         │
                              │ sample_results      │
                              └─────────────────────┘
```

## Entities

### GCSConfig

Configuration for Google Cloud Storage integration.

**Location**: `src/retrieval_agent/gcs/config.py`

```python
class GCSConfig(BaseModel):
    """Configuration for GCS integration.

    Authentication uses Application Default Credentials (ADC).
    No explicit credentials needed - relies on gcloud auth.
    """

    # GCS settings (from env vars)
    bucket: str = Field(
        default_factory=lambda: os.environ.get("GCS_BUCKET", ""),
        description="GCS bucket name",
    )
    documents_prefix: str = Field(
        default_factory=lambda: os.environ.get("GCS_DOCUMENTS_PREFIX", "raw_evaluation_data/"),
        description="Path prefix for source documents",
    )
    reports_prefix: str = Field(
        default_factory=lambda: os.environ.get("GCS_REPORTS_PREFIX", "evaluation/reports/"),
        description="Path prefix for reports",
    )

    # Local paths
    local_documents_path: Path = Field(
        default=Path("data/documents"),
        description="Local directory for downloaded documents",
    )
    local_reports_path: Path = Field(
        default=Path("data/reports"),
        description="Local directory for generated reports",
    )

    @model_validator(mode="after")
    def validate_bucket(self) -> Self:
        """Validate that bucket is configured."""
        if not self.bucket:
            raise ValueError("GCS_BUCKET environment variable must be set")
        return self

    def is_configured(self) -> bool:
        """Check if GCS is fully configured."""
        return bool(self.bucket)
```

**Environment Variables**:
| Variable | Required | Description |
|----------|----------|-------------|
| `GCS_BUCKET` | Yes | GCS bucket name |
| `GCS_DOCUMENTS_PREFIX` | No | Source documents prefix (default: `raw_evaluation_data/`) |
| `GCS_REPORTS_PREFIX` | No | Reports prefix (default: `evaluation/reports/`) |

**Authentication**: Uses Google Cloud Application Default Credentials (ADC). Run `gcloud auth application-default login` or set `GOOGLE_APPLICATION_CREDENTIALS` environment variable.

---

### SourceDocument

A PDF or document file in GCS used for synthetic dataset generation.

**Location**: `src/retrieval_agent/gcs/operations.py`

```python
class SourceDocument(BaseModel):
    """Metadata for a source document in GCS.

    Represents a PDF file that will be used for synthetic dataset generation.
    """

    # Identity
    filename: str = Field(..., description="Document filename (e.g., 'knowledge-base.pdf')")
    item_id: str = Field(..., description="GCS item ID")

    # Metadata
    size_bytes: int = Field(..., ge=0, description="File size in bytes")
    last_modified: datetime = Field(..., description="Last modification timestamp (UTC)")

    # Local state
    local_path: Path | None = Field(None, description="Local file path after download")
    downloaded_at: datetime | None = Field(None, description="When file was downloaded")

    @property
    def size_mb(self) -> float:
        """File size in megabytes."""
        return self.size_bytes / (1024 * 1024)

    @property
    def is_downloaded(self) -> bool:
        """Check if file exists locally."""
        return self.local_path is not None and self.local_path.exists()

    def needs_download(self, local_path: Path) -> bool:
        """Check if file should be downloaded (doesn't exist or size mismatch).

        Implements FR-005: skip download if local file matches remote.
        """
        if not local_path.exists():
            return True
        return local_path.stat().st_size != self.size_bytes
```

---

### ModelComparisonRun

A multi-model evaluation run comparing RAG generation models.

**Location**: `src/retrieval_agent/evaluation/model_comparison.py`

```python
class ModelComparisonRun(BaseModel):
    """A multi-model evaluation run.

    Compares multiple RAG generation models on the same dataset
    using a consistent evaluation judge.
    """

    # Identity
    run_id: str = Field(
        default_factory=lambda: str(uuid.uuid4()),
        description="Unique run identifier",
    )

    # Configuration
    models: list[str] = Field(
        ...,
        min_length=1,
        max_length=5,  # SC-004: up to 5 models
        description="LiteLLM model strings to compare",
    )
    judge_model: str = Field(
        default="vertex_ai/gemini-2.5-pro",
        description="Model used for evaluation judgments (stays consistent)",
    )
    dataset_name: str = Field(..., description="Phoenix dataset name or local JSONL path")

    # Results (populated after run)
    results: dict[str, "ModelEvaluationResult"] = Field(
        default_factory=dict,
        description="Evaluation results per model",
    )

    # Timing
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = Field(None)

    # Status
    status: Literal["pending", "running", "completed", "failed"] = Field(default="pending")
    error_message: str | None = Field(None)

    @property
    def duration_seconds(self) -> float | None:
        """Run duration in seconds."""
        if self.completed_at is None:
            return None
        return (self.completed_at - self.started_at).total_seconds()

    @property
    def successful_models(self) -> list[str]:
        """Models that completed without errors."""
        return [m for m, r in self.results.items() if r.error_count == 0]

    @property
    def failed_models(self) -> list[str]:
        """Models that had errors during evaluation."""
        return [m for m, r in self.results.items() if r.error_count > 0]


class ModelEvaluationResult(BaseModel):
    """Evaluation results for a single model.

    Contains aggregated metrics, costs, and per-sample results.
    """

    # Identity
    model_id: str = Field(..., description="LiteLLM model string")

    # Aggregated metrics
    metrics: dict[str, float] = Field(
        default_factory=dict,
        description="Metric name → average score (e.g., {'faithfulness': 0.85})",
    )

    # Cost tracking (FR-011)
    total_cost_usd: float = Field(default=0.0, ge=0.0, description="Total cost in USD")

    # Latency tracking (FR-011)
    avg_latency_ms: float = Field(default=0.0, ge=0.0, description="Average response latency")
    total_latency_ms: float = Field(default=0.0, ge=0.0, description="Total latency for all samples")

    # Error tracking
    error_count: int = Field(default=0, ge=0, description="Number of failed samples")
    total_samples: int = Field(default=0, ge=0, description="Total samples evaluated")

    # Per-sample results (optional, for detailed analysis)
    sample_results: list["SampleEvaluationResult"] = Field(
        default_factory=list,
        description="Per-sample evaluation results",
    )

    @property
    def error_rate(self) -> float:
        """Percentage of samples that failed."""
        return self.error_count / self.total_samples if self.total_samples > 0 else 0.0

    @property
    def success_rate(self) -> float:
        """Percentage of samples that succeeded."""
        return 1.0 - self.error_rate


class SampleEvaluationResult(BaseModel):
    """Evaluation result for a single sample with a single model."""

    # Identity
    sample_id: str = Field(..., description="Dataset sample ID")
    model_id: str = Field(..., description="LiteLLM model string")

    # Response
    question: str = Field(..., description="Input question")
    answer: str = Field(..., description="Model's generated answer")

    # Metrics
    metrics: dict[str, float] = Field(
        default_factory=dict,
        description="Metric name → score for this sample",
    )

    # Cost & latency
    cost_usd: float = Field(default=0.0, ge=0.0)
    latency_ms: float = Field(default=0.0, ge=0.0)

    # Error handling
    error: str | None = Field(None, description="Error message if evaluation failed")
```

---

### ComparisonReport

Formatted output comparing model performance.

**Location**: `src/retrieval_agent/evaluation/comparison_report.py`

```python
class ComparisonReport(BaseModel):
    """A formatted comparison report for stakeholder sharing.

    Generated from ModelComparisonRun results.
    """

    # Identity
    title: str = Field(..., description="Report title")
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    # Source
    comparison_run_id: str = Field(..., description="Source ModelComparisonRun ID")
    dataset_name: str = Field(..., description="Dataset used for comparison")

    # Content (FR-011)
    models_compared: list[str] = Field(..., description="Models in the comparison")
    summary_table: str = Field(..., description="Markdown table with summary metrics")
    detailed_results: str = Field(..., description="Per-sample breakdown section")
    recommendations: str = Field(default="", description="Analysis and recommendations")

    # Full content
    markdown_content: str = Field(..., description="Complete Markdown report content")

    # Metadata
    total_samples: int = Field(default=0, ge=0)
    judge_model: str = Field(..., description="Model used for evaluation judgments")

    @classmethod
    def from_comparison_run(cls, run: ModelComparisonRun) -> "ComparisonReport":
        """Generate report from a completed comparison run.

        Args:
            run: Completed ModelComparisonRun with results.

        Returns:
            ComparisonReport with formatted Markdown content.
        """
        # Implementation generates markdown_content from run.results
        ...

    def get_filename(self) -> str:
        """Generate timestamped filename for upload.

        Returns:
            Filename like 'comparison-report-2026-02-13-143022.md'
        """
        timestamp = self.generated_at.strftime("%Y-%m-%d-%H%M%S")
        return f"comparison-report-{timestamp}.md"

    def save(self, path: Path) -> Path:
        """Save report to local file.

        Args:
            path: Directory to save report in.

        Returns:
            Path to saved report file.
        """
        filepath = path / self.get_filename()
        filepath.write_text(self.markdown_content)
        return filepath
```

---

## Validation Rules

### GCSConfig
- `bucket` must be non-empty
- `documents_prefix` and `reports_prefix` must be valid GCS path prefixes
- Authentication handled via Application Default Credentials

### SourceDocument
- `filename` must end with supported extension (`.pdf`, `.docx`, etc.)
- `size_bytes` must be positive
- `last_modified` must be in the past

### ModelComparisonRun
- `models` list must have 1-5 entries (SC-004)
- `judge_model` must be a valid LiteLLM model string
- `dataset_name` must reference existing Phoenix dataset or local file

### ModelEvaluationResult
- All metric scores must be in range [0.0, 1.0]
- `total_samples` must be >= `error_count`

### ComparisonReport
- `markdown_content` must be non-empty
- `models_compared` must match source run

---

## State Transitions

### ModelComparisonRun Status

```
┌─────────┐     start()    ┌─────────┐    success()   ┌───────────┐
│ pending │───────────────▶│ running │───────────────▶│ completed │
└─────────┘                └─────────┘                └───────────┘
                                │
                                │ error()
                                ▼
                           ┌─────────┐
                           │ failed  │
                           └─────────┘
```

### SourceDocument Download State

```
           needs_download()?
                  │
         ┌───────┴───────┐
         │ Yes           │ No
         ▼               ▼
   ┌──────────┐    ┌──────────┐
   │ download │    │ skip     │
   │ from     │    │ (exists) │
   │ GCS │    └──────────┘
   └──────────┘
         │
         │ success
         ▼
   ┌──────────────┐
   │ local_path   │
   │ populated    │
   └──────────────┘
```

---

## Integration with Existing Models

This feature extends the existing `evaluation/` module. Key integration points:

| New Entity | Integrates With | How |
|------------|-----------------|-----|
| `ModelComparisonRun` | `EvaluationConfig` | Reuses evaluator/metric configuration |
| `ModelEvaluationResult` | `EvaluationResult` | Uses same metric types and score ranges |
| `SampleEvaluationResult` | `RAGSample` | Converts dataset samples to evaluation format |
| `ComparisonReport` | `EvaluationBatch` | Can reference batch results for historical comparison |
