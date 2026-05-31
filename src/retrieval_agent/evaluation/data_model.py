"""Data models for the RAG evaluation pipeline.

This module defines Pydantic models for evaluation results, batches,
samples, and configuration.
"""

import os
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

import structlog
from pydantic import BaseModel, Field

logger = structlog.get_logger()

if TYPE_CHECKING:
    from ragas.dataset_schema import SingleTurnSample


# Type aliases
EvaluatorType = Literal["hallucination", "qa", "relevance"]
MetricType = Literal["faithfulness", "answer_relevancy", "context_precision", "context_recall"]


class EvaluationResult(BaseModel):
    """Result of running an evaluator on a single trace.

    Represents a single evaluation score from either a Phoenix LLM-as-Judge
    evaluator or a RAGAS metric.
    """

    # Identity
    span_id: str = Field(..., description="Phoenix span ID being evaluated")
    evaluator_type: str = Field(
        ..., description="Evaluator name (e.g., 'hallucination', 'faithfulness')"
    )

    # Display metadata
    display_name: str = Field(
        ..., description="Human-readable evaluator name (e.g., 'Factual Grounding')"
    )
    score_interpretation: str = Field(
        ..., description="What 1.0 and 0.0 mean (e.g., '1.0 = fully grounded, 0.0 = hallucinated')"
    )

    # Score
    score: float | None = Field(
        ..., ge=0.0, le=1.0, description="Evaluation score (0.0-1.0), None if failed"
    )
    label: str | None = Field(
        None, description="Categorical label (e.g., 'factual', 'hallucinated')"
    )
    explanation: str | None = Field(None, description="LLM's reasoning for the score")

    # Metadata
    model_used: str = Field(..., description="LLM model used for evaluation")
    evaluated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    latency_ms: float | None = Field(None, description="Evaluation latency in milliseconds")

    # Error handling
    error: str | None = Field(None, description="Error message if evaluation failed")

    @property
    def succeeded(self) -> bool:
        """Check if the evaluation completed without errors."""
        return self.error is None


class EvaluationBatch(BaseModel):
    """A batch of evaluations run together.

    Tracks metadata and statistics for a batch evaluation run.
    """

    # Identity
    batch_id: str = Field(
        default_factory=lambda: str(uuid.uuid4()), description="Unique batch identifier"
    )

    # Scope
    start_time: datetime = Field(..., description="Start of trace time window")
    end_time: datetime = Field(..., description="End of trace time window")
    project_name: str = Field(default="retrieval-agent", description="Phoenix project")

    # Configuration
    evaluator_types: list[str] = Field(..., description="Evaluators used in this batch")
    concurrency: int = Field(default=10, ge=1, le=50, description="Max concurrent evaluations")

    # Results
    total_traces: int = Field(default=0, description="Total traces processed")
    successful_evaluations: int = Field(
        default=0, description="Evaluations completed without error"
    )
    failed_evaluations: int = Field(default=0, description="Evaluations that failed")

    # Timing
    batch_started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    batch_completed_at: datetime | None = Field(None)

    @property
    def completion_rate(self) -> float:
        """Percentage of evaluations that succeeded."""
        total = self.successful_evaluations + self.failed_evaluations
        return self.successful_evaluations / total if total > 0 else 0.0

    @property
    def duration_seconds(self) -> float | None:
        """Duration of the batch run in seconds."""
        if self.batch_completed_at is None:
            return None
        return (self.batch_completed_at - self.batch_started_at).total_seconds()


class RAGSample(BaseModel):
    """A single RAG interaction sample for evaluation or testing.

    Contains the question, answer, and optionally retrieved contexts
    and ground truth for evaluation.
    """

    # Core fields (required)
    question: str = Field(..., min_length=1, description="User question/input")
    answer: str = Field(..., description="Generated answer/response")

    # Context (optional, needed for some evaluations)
    retrieved_contexts: list[str] = Field(
        default_factory=list, description="Retrieved document chunks"
    )

    # Ground truth (optional, needed for some metrics)
    reference_answer: str | None = Field(None, description="Expected correct answer")
    reference_contexts: list[str] | None = Field(None, description="Ground truth relevant contexts")

    # Metadata
    source_span_id: str | None = Field(None, description="Original Phoenix span ID if from traces")

    # Conversational-gate classification of the originating turn — set when
    # the sample is built from a graph run. Lets the online-eval scheduler
    # distinguish a substantive no-retrieval answer (hallucination-risky;
    # should be evaluated) from a pure greeting (noisy on relevance metrics;
    # should be skipped). ``None`` falls back to the conservative
    # "substantive" default in the eval scheduler.
    gate_classification: Literal["conversational", "substantive"] | None = Field(
        default=None,
        description=(
            "Conversational-gate verdict for the turn this sample came from "
            "(``conversational`` for pure greetings/pleasantries, "
            "``substantive`` for everything else). Drives no-tool eval gating."
        ),
    )

    def to_phoenix_eval_input(self) -> dict[str, str]:
        """Convert to Phoenix evaluator input format.

        Returns:
            Dict with 'input', 'output', and 'reference' keys.
            Phoenix evaluators use 'reference' for the context/ground truth.
        """
        return {
            "input": self.question,
            "output": self.answer,
            "reference": "\n\n".join(self.retrieved_contexts),
        }

    def to_ragas_sample(self) -> "SingleTurnSample":
        """Convert to RAGAS SingleTurnSample.

        Returns:
            RAGAS SingleTurnSample for metric computation.
        """
        from ragas.dataset_schema import SingleTurnSample

        return SingleTurnSample(
            user_input=self.question,
            response=self.answer,
            retrieved_contexts=self.retrieved_contexts,
            reference=self.reference_answer,
        )


def _get_pipeline_setting(attr: str, fallback: object) -> object:
    """Lazily read a pipeline setting from evaluation config.

    Uses lazy import to avoid circular dependency (data_model ← config).
    Falls back to environment variable or hardcoded default if config loading fails.
    """
    try:
        from retrieval_agent.evaluation.config import get_eval_settings

        return getattr(get_eval_settings().pipeline, attr)
    except (ImportError, AttributeError, FileNotFoundError, ValueError) as exc:
        logger.debug("pipeline_setting_fallback", attr=attr, error=str(exc))
        env_map = {"model": "LLM_MODEL", "embedding_model": "EMBEDDING_MODEL_EVALUATION"}
        env_key = env_map.get(attr)
        if env_key:
            return os.environ.get(env_key, fallback)
        return fallback


class EvaluationConfig(BaseModel):
    """Configuration for batch evaluation runs.

    Specifies time window, evaluators, metrics, and execution parameters.
    """

    # Scope
    time_window_hours: int = Field(default=24, ge=1, description="Hours of traces to evaluate")
    project_name: str = Field(default="retrieval-agent")

    # Evaluators
    phoenix_evaluators: list[EvaluatorType] = Field(default=["hallucination", "qa", "relevance"])
    ragas_metrics: list[MetricType] = Field(default=["faithfulness", "answer_relevancy"])

    # Performance
    concurrency: int = Field(default=10, ge=1, le=50)

    # LLM (LiteLLM format: provider/model)
    # Reads from centralized evaluation config (configs/evaluation.yaml → pipeline section)
    # Uses lazy import to avoid circular dependency (data_model ← config)
    model: str = Field(
        default_factory=lambda: _get_pipeline_setting("model", "vertex_ai/gemini-2.5-flash"),
        description="LLM model for evaluations (from evaluation config)",
    )
    embedding_model: str = Field(
        default_factory=lambda: _get_pipeline_setting(
            "embedding_model", "vertex_ai/gemini-embedding-001"
        ),
        description="Embedding model for AnswerRelevancy (from evaluation config)",
    )
    embedding_dimensions: int = Field(
        default_factory=lambda: _get_pipeline_setting("embedding_dimensions", 1536),
        description="Embedding dimensions (from evaluation config)",
    )
    # Temperature for evaluation LLMs (0.0 = deterministic, recommended for evals)
    temperature: float = Field(
        default=0.0, ge=0.0, le=1.0, description="Temperature for evaluation LLMs"
    )


class GoldenDatasetEntry(BaseModel):
    """A single test case in a golden dataset JSONL file.

    Fields:
        question: The test query.
        expected_tool_path: Expected tool type ("sql", "graph", "lra", "direct").
        reference_answer: Optional ground truth answer.
        tags: Classification tags (e.g., "rates", "senior").
        version: Dataset version identifier (e.g., "gold-v1").
    """

    question: str = Field(..., min_length=1)
    expected_tool_path: Literal["sql", "graph", "lra", "direct"]
    reference_answer: str | None = None
    tags: list[str] = Field(default_factory=list)
    version: str = Field(..., pattern=r"^gold-v\d+")


def load_golden_dataset(path: str) -> list[GoldenDatasetEntry]:
    """Load a golden dataset from a JSONL file.

    Invalid lines are skipped with a warning (not abort).

    Args:
        path: Path to the JSONL file.

    Returns:
        List of validated GoldenDatasetEntry objects.
    """
    import json as _json
    from pathlib import Path as _Path

    entries: list[GoldenDatasetEntry] = []
    file_path = _Path(path)
    if not file_path.exists():
        logger.error("golden_dataset_not_found", path=path)
        return entries

    with file_path.open(encoding="utf-8") as f:
        for line_num, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                data = _json.loads(line)
                entry = GoldenDatasetEntry(**data)
                entries.append(entry)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "golden_dataset_invalid_line",
                    line_number=line_num,
                    error=str(exc),
                )

    logger.info("golden_dataset_loaded", path=path, entry_count=len(entries))
    return entries
