"""Centralized evaluation configuration using Pydantic Settings.

Loads evaluation settings from configs/evaluation.yaml with environment
variable overrides. Follows the same pattern as core/config.py Settings.

Loading order (highest priority wins):
1. Environment variables / .env
2. configs/evaluation.yaml
3. Pydantic defaults
"""

import os
import re
from functools import lru_cache
from pathlib import Path

import structlog
import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = structlog.get_logger()


class RetryConfig(BaseModel):
    """Retry configuration for transient failures."""

    max_attempts: int = Field(default=3, ge=1, description="Maximum retry attempts")
    initial_interval_seconds: float = Field(
        default=1.0, gt=0, description="Initial backoff interval in seconds"
    )
    backoff_factor: float = Field(default=2.0, ge=1.0, description="Exponential backoff multiplier")
    max_interval_seconds: float = Field(
        default=30.0, gt=0, description="Maximum backoff interval in seconds"
    )
    jitter: bool = Field(default=True, description="Add randomization to backoff")


class TraceFetcherConfig(BaseModel):
    """Trace fetcher configuration for filtering and pagination."""

    default_limit: int = Field(default=1000, ge=1, description="Default trace fetch limit")
    span_fetch_multiplier: int = Field(
        default=10, ge=1, le=50, description="Fetch limit * multiplier spans to find child spans"
    )
    page_size: int = Field(default=100, ge=1, description="Page size for streaming pagination")
    min_answer_length: int = Field(
        default=10, ge=0, description="Minimum answer length (chars) to include trace"
    )
    required_span_kinds: list[str] = Field(
        default_factory=list, description="Only include these span kinds (empty = all kinds)"
    )
    exclude_status: list[str] = Field(
        default_factory=lambda: ["ERROR"], description="Exclude spans with these status codes"
    )
    health_check_patterns: list[str] = Field(
        default_factory=lambda: ["ping", "health", "healthcheck"],
        description="Input patterns to exclude as health checks",
    )


class PipelineConfig(BaseModel):
    """Core pipeline settings for evaluation."""

    model: str = Field(
        default="vertex_ai/gemini-2.5-flash",
        description="LLM model for evaluators (LiteLLM format)",
    )
    embedding_model: str = Field(
        default="vertex_ai/gemini-embedding-001", description="Embedding model for AnswerRelevancy"
    )
    embedding_dimensions: int = Field(default=1536, ge=1, description="Embedding dimensions")
    temperature: float = Field(
        default=0.0, ge=0.0, le=1.0, description="Temperature for evaluation LLMs"
    )
    concurrency: int = Field(default=10, ge=1, le=50, description="Max concurrent evaluations")
    timeout_seconds: int = Field(default=120, ge=1, description="Per-evaluation timeout in seconds")
    retry: RetryConfig = Field(default_factory=RetryConfig)
    trace_fetcher: TraceFetcherConfig = Field(default_factory=TraceFetcherConfig)


class GcsConfig(BaseModel):
    """GCS integration settings."""

    bucket: str = ""
    documents_prefix: str = "raw_evaluation_data/"
    reports_prefix: str = "evaluation/reports/"
    local_documents_path: str = "data/documents"
    local_reports_path: str = "data/reports"

    def is_configured(self) -> bool:
        """Check if GCS is properly configured."""
        return bool(self.bucket)


class DatasetConfig(BaseModel):
    """Dataset naming and curation settings."""

    default_name_pattern: str = "gold-dataset-{date}"
    target_samples: int = 100
    quality_threshold: float = 0.6


class ModelsConfig(BaseModel):
    """Model comparison settings."""

    generation: list[str] = Field(
        default_factory=lambda: ["vertex_ai/gemini-2.5-flash", "vertex_ai/gemini-2.5-pro"]
    )
    judge: str = "vertex_ai/gemini-2.5-pro"


class MetricsConfig(BaseModel):
    """Which metrics and evaluators to use."""

    ragas: list[str] = Field(default_factory=lambda: ["faithfulness", "answer_relevancy"])
    phoenix: list[str] = Field(default_factory=lambda: ["hallucination", "qa", "relevance"])


class ReportConfig(BaseModel):
    """Report generation settings."""

    include_samples: bool = True
    max_sample_display: int = 20
    include_recommendations: bool = True


class AcceptanceGatesConfig(BaseModel):
    """Acceptance thresholds for rollout gating."""

    golden_pass_ratio_min: float = Field(default=1.0, ge=0.0, le=1.0)
    lra_p95_latency_ms_max: int = Field(default=15000, ge=1)
    confidence_coverage_min: float = Field(default=0.8, ge=0.0, le=1.0)


class OnlineEvalConfig(BaseModel):
    """Background evaluation configuration for automatic quality scoring.

    When enabled, runs configured evaluators and RAGAS metrics on each
    query in the background (fire-and-forget).

    Override via env vars (read by EvalSettings with ``__`` delimiter)::

        ONLINE_EVAL__ENABLED=true
        ONLINE_EVAL__SAMPLE_RATE=0.5
    """

    enabled: bool = False
    sample_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    concurrency: int = Field(default=3, ge=1)
    model: str | None = None
    gate_by_required_fields: bool = False
    """When True, pre-filter evaluators whose ``required_fields`` cannot be
    satisfied by the sample (e.g. context-required evaluators on no-tool turns)
    so dashboard means are not biased toward the no-context evaluators and
    skip warnings stay actionable. When False, every evaluator is scheduled
    and skips emit per-sample warnings."""


def _substitute_env_vars(text: str) -> str:
    """Replace ``${VAR}`` and ``${VAR:default}`` with environment values."""

    def _replacer(match: re.Match[str]) -> str:
        var_name, default = match.group(1), match.group(2)
        value = os.environ.get(var_name)
        if value is not None:
            return value
        return default if default is not None else match.group(0)

    return re.sub(r"\$\{(\w+)(?::([^}]*))?\}", _replacer, text)


class EvalSettings(BaseSettings):
    """Centralized evaluation configuration.

    Loads from configs/evaluation.yaml with env var overrides.
    Environment variables use __ as nested delimiter (e.g. PIPELINE__CONCURRENCY=20).
    Common flat env var names are also mapped (e.g. LLM_MODEL → pipeline.model).
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_nested_delimiter="__",
        extra="ignore",
    )

    pipeline: PipelineConfig = Field(default_factory=PipelineConfig)
    gcs: GcsConfig = Field(default_factory=GcsConfig)
    dataset: DatasetConfig = Field(default_factory=DatasetConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    metrics: MetricsConfig = Field(default_factory=MetricsConfig)
    report: ReportConfig = Field(default_factory=ReportConfig)
    acceptance_gates: AcceptanceGatesConfig = Field(default_factory=AcceptanceGatesConfig)
    online_eval: OnlineEvalConfig = Field(default_factory=OnlineEvalConfig)
    eval_project_name: str = Field(
        default="retrieval-agent-eval",
        description="Phoenix project name for evaluation spans (batch and golden suite)",
    )

    @model_validator(mode="after")
    def _apply_flat_env_overrides(self) -> "EvalSettings":
        """Map common flat env var names into the nested settings tree."""
        flat_env_map: list[tuple[str, str, type | None]] = [
            ("LLM_MODEL", "pipeline.model", None),
            ("EMBEDDING_MODEL_EVALUATION", "pipeline.embedding_model", None),
            ("EMBEDDING_DIMENSIONS_EVALUATION", "pipeline.embedding_dimensions", int),
        ]

        for env_var, dotted_path, transform in flat_env_map:
            value = os.environ.get(env_var)
            if value is None:
                continue

            parts = dotted_path.split(".")
            obj = self
            for part in parts[:-1]:
                obj = getattr(obj, part)
            final_value = transform(value) if transform else value
            setattr(obj, parts[-1], final_value)

        return self

    @classmethod
    def from_yaml(cls, config_dir: Path | None = None) -> "EvalSettings":
        """Load settings from configs/evaluation.yaml.

        Args:
            config_dir: Directory containing evaluation.yaml.
                        If None, searches standard locations.

        Returns:
            Fully validated EvalSettings instance.
        """
        if config_dir is None:
            possible_dirs = [
                Path(__file__).parent.parent.parent.parent / "configs",
                Path.cwd() / "configs",
            ]
            for d in possible_dirs:
                if (d / "evaluation.yaml").is_file():
                    config_dir = d
                    break

        if config_dir is not None:
            yaml_path = config_dir / "evaluation.yaml"
            if yaml_path.is_file():
                with open(yaml_path, encoding="utf-8") as f:
                    raw_text = f.read()
                resolved_text = _substitute_env_vars(raw_text)
                data = yaml.safe_load(resolved_text) or {}
                logger.debug("eval_config_loaded", file=str(yaml_path), keys=list(data.keys()))
                return cls(**data)

        # No config file found — use defaults + env vars
        logger.debug("eval_config_using_defaults")
        return cls()


@lru_cache
def get_eval_settings() -> EvalSettings:
    """Get cached EvalSettings instance.

    Returns:
        Cached EvalSettings loaded from configs/evaluation.yaml with env var overrides.
    """
    return EvalSettings.from_yaml()


def clear_eval_settings_cache() -> None:
    """Clear the eval settings cache. Useful for testing."""
    get_eval_settings.cache_clear()
