"""Base class for Phoenix LLM-as-Judge evaluator wrappers.

Provides the common evaluate/validate/retry/trace logic. Subclasses only
need to specify metadata and implement two hooks:
  - _create_evaluator()       -> Phoenix evaluator instance
  - _prepare_eval_input()     -> dict fed to the evaluator
"""

import asyncio
import time
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from typing import Any

import structlog

from retrieval_agent.core.types import Failure, Result, Success
from retrieval_agent.evaluation.config import get_eval_settings
from retrieval_agent.evaluation.data_model import EvaluationResult, RAGSample
from retrieval_agent.evaluation.retry import RetryExhaustedError, with_retry
from retrieval_agent.observability.spans import create_span

logger = structlog.get_logger()


async def _evaluate_in_thread(evaluator_fn: Any, eval_input: Any) -> Any:
    """Run a Phoenix evaluator in a thread with OTel suppression key cleared.

    ``asyncio.to_thread`` copies the caller's context vars, including
    ``_SUPPRESS_INSTRUMENTATION_KEY``.  When set to ``True`` (inside
    ``suppress_tracing()``), ``openinference-instrumentation-litellm``
    returns an unawaited coroutine instead of the response, silently
    breaking the evaluator.  We clear the flag in the worker thread.

    See the identical fix in ``metrics/base.py`` for RAGAS metrics.
    """

    def _sync() -> Any:
        _otel_token = None
        try:
            from opentelemetry import context as _otel_ctx
            from opentelemetry.context import (
                _SUPPRESS_INSTRUMENTATION_KEY as _SUPPRESS_KEY,
            )

            _otel_token = _otel_ctx.attach(_otel_ctx.set_value(_SUPPRESS_KEY, False))
        except Exception:
            pass  # OTel unavailable — proceed without fix
        try:
            return evaluator_fn(eval_input)
        finally:
            if _otel_token is not None:
                try:
                    from opentelemetry import context as _otel_ctx

                    _otel_ctx.detach(_otel_token)
                except Exception:
                    pass

    return await asyncio.to_thread(_sync)


class BasePhoenixEvaluator(ABC):
    """Base class for Phoenix LLM-as-Judge evaluator wrappers.

    Subclasses must define class-level attributes and implement two methods:

    Attributes:
        name: Evaluator identifier (e.g. "hallucination").
        display_name: Human-readable name for results.
        score_interpretation: Description of what the score means.
        required_fields: Set of RAGSample fields required by this evaluator.
    """

    name: str
    display_name: str
    score_interpretation: str
    required_fields: set[str]

    def __init__(self, model: str | None = None):
        """Initialize with LLM model.

        Args:
            model: LLM model identifier (reads from evaluation config if not provided).
        """
        if model is None:
            model = get_eval_settings().pipeline.model
        self.model = model
        self._evaluator = None

    @abstractmethod
    def _create_evaluator(self) -> Any:
        """Create and return the Phoenix evaluator instance."""
        ...

    @abstractmethod
    def _prepare_eval_input(self, sample: RAGSample) -> dict[str, Any]:
        """Prepare input dict for the Phoenix evaluator."""
        ...

    def _get_evaluator(self) -> Any:
        """Lazy initialization of Phoenix evaluator."""
        if self._evaluator is None:
            self._evaluator = self._create_evaluator()
        return self._evaluator

    def _default_label(self, score: float) -> str | None:
        """Return a default label when the evaluator returns None.

        Override in subclasses that need domain-specific labels.
        """
        return None

    def validate_sample(self, sample: RAGSample) -> list[str]:
        """Validate sample has required fields.

        Returns:
            List of missing/invalid fields (empty if valid).
        """
        missing = []
        for field in self.required_fields:
            if not getattr(sample, field, None):
                missing.append(field)
        return missing

    @classmethod
    def requires_retrieved_contexts(cls) -> bool:
        """Whether this evaluator needs ``retrieved_contexts`` to score.

        Derived from ``required_fields`` so the online-eval pre-filter can
        gate evaluators without duplicating per-evaluator metadata.
        """
        return "retrieved_contexts" in cls.required_fields

    async def evaluate(self, sample: RAGSample) -> Result[EvaluationResult, str]:
        """Run evaluation on a single sample.

        Returns:
            Success with EvaluationResult or Failure with error message.
        """
        missing = self.validate_sample(sample)
        if missing:
            return Failure(f"Missing required fields: {missing}")

        start_time = time.perf_counter()

        try:
            evaluator = self._get_evaluator()
            eval_input = self._prepare_eval_input(sample)

            retry_cfg = get_eval_settings().pipeline.retry
            with create_span(
                name="phoenix_evaluator",
                attributes={
                    "evaluator_type": self.name,
                    "span_id": sample.source_span_id,
                },
            ) as span:
                result = await with_retry(
                    _evaluate_in_thread,
                    evaluator.evaluate,
                    eval_input,
                    max_attempts=retry_cfg.max_attempts,
                    initial_interval=retry_cfg.initial_interval_seconds,
                    backoff_factor=retry_cfg.backoff_factor,
                    max_interval=retry_cfg.max_interval_seconds,
                    jitter=retry_cfg.jitter,
                )

                latency_ms = (time.perf_counter() - start_time) * 1000

                # Phoenix evaluators return tuple: (label, score, explanation)
                if isinstance(result, tuple):
                    label, raw_score, explanation = result
                    score = float(raw_score) if raw_score is not None else 0.0
                    if label is None:
                        label = self._default_label(score)
                else:
                    # Fallback for object-based return (older versions)
                    score = float(result.score) if result.score is not None else 0.0
                    label = result.label if hasattr(result, "label") else self._default_label(score)
                    explanation = result.explanation if hasattr(result, "explanation") else None

                span.set_attribute("score", score)

            logger.info(
                "evaluator_complete",
                evaluator=self.name,
                span_id=sample.source_span_id,
                score=score,
                label=label,
                latency_ms=latency_ms,
            )

            return Success(
                EvaluationResult(
                    span_id=sample.source_span_id or "unknown",
                    evaluator_type=self.name,
                    display_name=self.display_name,
                    score_interpretation=self.score_interpretation,
                    score=score,
                    label=label,
                    explanation=explanation,
                    model_used=self.model,
                    evaluated_at=datetime.now(UTC),
                    latency_ms=latency_ms,
                )
            )

        except RetryExhaustedError as e:
            latency_ms = (time.perf_counter() - start_time) * 1000
            logger.error(
                "evaluator_retry_exhausted",
                evaluator=self.name,
                span_id=sample.source_span_id,
                attempts=len(e.errors),
                last_error=str(e.errors[-1]) if e.errors else "unknown",
                latency_ms=latency_ms,
            )
            return Failure(f"{self.display_name} evaluation failed after retries: {e}")

        except Exception as e:
            latency_ms = (time.perf_counter() - start_time) * 1000
            logger.error(
                "evaluator_failed",
                evaluator=self.name,
                span_id=sample.source_span_id,
                error=str(e),
                latency_ms=latency_ms,
            )
            return Failure(f"{self.display_name} evaluation failed: {e}")
