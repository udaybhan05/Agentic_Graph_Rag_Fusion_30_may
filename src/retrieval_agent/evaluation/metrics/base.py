"""Base class for RAGAS metric wrappers.

Provides the common score/validate/retry/trace logic. Subclasses only
need to specify metadata and implement two hooks:
  - _create_metric()          -> RAGAS metric instance
  - _build_score_kwargs()     -> kwargs dict for metric.ascore()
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


class BaseRagasMetric(ABC):
    """Base class for RAGAS metric wrappers.

    Subclasses must define class-level attributes and implement two methods:

    Attributes:
        name: Metric identifier (e.g. "faithfulness").
        display_name: Human-readable name for results.
        score_interpretation: Description of what the score means.
        required_fields: Set of RAGSample fields required by this metric.
        requires_reference: Whether ground truth reference is needed.
    """

    name: str
    display_name: str
    score_interpretation: str
    required_fields: set[str]
    requires_reference: bool

    def __init__(self, model: str | None = None):
        """Initialize with LLM model.

        Args:
            model: LLM model identifier (reads from evaluation config if not provided).
        """
        if model is None:
            model = get_eval_settings().pipeline.model
        self.model = model
        self._metric = None

    @abstractmethod
    def _create_metric(self) -> Any:
        """Create and return the RAGAS metric instance."""
        ...

    @abstractmethod
    def _build_score_kwargs(self, sample: RAGSample) -> dict[str, Any]:
        """Build kwargs dict for metric.ascore()."""
        ...

    def _get_metric(self) -> Any:
        """Lazy initialization of RAGAS metric."""
        if self._metric is None:
            self._metric = self._create_metric()
        return self._metric

    def _extract_score(self, result: Any) -> float:
        """Extract float score from RAGAS result.

        Default uses .value attribute with float() fallback.
        Override for metrics that use a different extraction pattern.

        Raises:
            ValueError: If the score cannot be extracted or converted to float.
        """
        raw = getattr(result, "value", None)
        if raw is None:
            try:
                raw = float(result)
            except (ValueError, TypeError) as exc:
                raise ValueError(
                    f"Cannot extract score from {type(result).__name__}: {result!r}"
                ) from exc
        try:
            return max(0.0, min(1.0, float(raw)))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Cannot convert score to float: {raw!r}") from exc

    def validate_sample(self, sample: RAGSample) -> list[str]:
        """Validate sample has required fields.

        Returns:
            List of missing/invalid fields (empty if valid).
        """
        missing = []
        for field in self.required_fields:
            val = getattr(sample, field, None)
            if not val:
                label = field
                if field == "reference_answer":
                    label = "reference_answer (ground truth required)"
                missing.append(label)
        return missing

    #: ResponseCategory bucket(s) on which this metric is meaningful. The
    #: online-eval scheduler reads this set and skips the metric when the
    #: turn's category is absent from it.
    #:
    #: Default = all three categories ({tool_using, no_tool_substantive,
    #: no_tool_conversational}). Metrics that produce noise on a specific
    #: bucket (notably ``answer_relevancy`` on pure greetings, where
    #: "Hi!" → "Hello!" scores ~0.0) narrow this set. Critically, a
    #: substantive turn that happened to skip retrieval still ends up in
    #: ``no_tool_substantive`` and IS evaluated — that's where
    #: hallucination risk is highest and where the previous
    #: ``applies_to_no_tool=False`` gate silently dropped all signal.
    applies_to_categories: frozenset[str] = frozenset(
        ("tool_using", "no_tool_substantive", "no_tool_conversational")
    )

    @classmethod
    def requires_retrieved_contexts(cls) -> bool:
        """Whether this metric needs ``retrieved_contexts`` to score.

        Derived from ``required_fields`` so the online-eval pre-filter can
        gate metrics without duplicating per-metric metadata.
        """
        return "retrieved_contexts" in cls.required_fields

    async def score(self, sample: RAGSample) -> Result[EvaluationResult, str]:
        """Compute metric score for sample.

        Returns:
            Success with EvaluationResult (score in 0.0-1.0) or Failure.
        """
        missing = self.validate_sample(sample)
        if missing:
            return Failure(f"Missing required fields: {missing}")

        start_time = time.perf_counter()

        try:
            metric = self._get_metric()
            score_kwargs = self._build_score_kwargs(sample)

            retry_cfg = get_eval_settings().pipeline.retry
            with create_span(
                name="ragas_metric",
                attributes={
                    "metric_type": self.name,
                    "span_id": sample.source_span_id,
                },
            ) as span:
                # RAGAS uses async generators internally. When called from a
                # running event loop via asyncio.gather(), cleanup calls
                # .throw(CancelledError) on them, which RAGAS doesn't handle →
                # RuntimeError: generator didn't stop after throw().
                #
                # Root cause: RAGAS completes successfully but leaves async
                # generators uncollected. During event loop shutdown,
                # shutdown_asyncgens() closes them via athrow(GeneratorExit)
                # and RAGAS generators don't handle it → RuntimeError that
                # propagates out of asyncio.run(), discarding the result.
                #
                # Fix: run in an isolated thread, manually call
                # shutdown_asyncgens() and suppress the RAGAS-specific
                # RuntimeError so the result is not lost.
                async def _isolated_ascore(**kwargs: Any) -> Any:
                    """Run RAGAS ``metric.ascore()`` in an isolated thread/event loop.

                    Works around two bugs:

                    1. **RAGAS async generator cleanup** — RAGAS leaves async
                       generators uncollected; ``shutdown_asyncgens()`` triggers
                       unhandled ``GeneratorExit`` → ``RuntimeError``.
                    2. **OTel suppression key leak** — ``asyncio.to_thread``
                       copies the caller's context vars including
                       ``_SUPPRESS_INSTRUMENTATION_KEY``.  When set,
                       ``openinference-instrumentation-litellm`` returns an
                       unawaited coroutine instead of the response.  We clear
                       the flag in the worker thread.
                    """

                    def _sync() -> Any:
                        import asyncio as _aio

                        loop = _aio.new_event_loop()
                        # set_event_loop so any asyncio.get_event_loop() calls
                        # inside LiteLLM find our isolated loop.
                        _aio.set_event_loop(loop)
                        # asyncio.to_thread copies the caller's contextvars,
                        # including OTel's _SUPPRESS_INSTRUMENTATION_KEY which
                        # is set to True inside Phoenix-traced spans.
                        # openinference-instrumentation-litellm has a bug: on
                        # the suppressed path it returns the original coroutine
                        # *without* awaiting it, so RAGAS gets a coroutine
                        # object instead of EmbeddingResponse.
                        # Fix: clear the suppression flag in this thread.
                        _otel_token = None
                        try:
                            from opentelemetry import context as _otel_ctx
                            from opentelemetry.context import (
                                _SUPPRESS_INSTRUMENTATION_KEY as _SUPPRESS_KEY,
                            )

                            _otel_token = _otel_ctx.attach(
                                _otel_ctx.set_value(_SUPPRESS_KEY, False)
                            )
                        except Exception:
                            pass  # OTel unavailable — proceed without fix
                        try:
                            return loop.run_until_complete(metric.ascore(**kwargs))
                        finally:
                            if _otel_token is not None:
                                try:
                                    from opentelemetry import context as _otel_ctx

                                    _otel_ctx.detach(_otel_token)
                                except Exception:
                                    pass
                            try:
                                loop.run_until_complete(loop.shutdown_asyncgens())
                            except RuntimeError:
                                pass  # RAGAS generators don't handle GeneratorExit
                            loop.close()
                            _aio.set_event_loop(None)  # Clean up thread-local loop

                    return await asyncio.to_thread(_sync)

                result = await with_retry(
                    _isolated_ascore,
                    **score_kwargs,
                    max_attempts=retry_cfg.max_attempts,
                    initial_interval=retry_cfg.initial_interval_seconds,
                    backoff_factor=retry_cfg.backoff_factor,
                    max_interval=retry_cfg.max_interval_seconds,
                    jitter=retry_cfg.jitter,
                )

                latency_ms = (time.perf_counter() - start_time) * 1000

                score_val = self._extract_score(result)
                span.set_attribute("score", score_val)

            explanation = getattr(result, "reason", None)

            logger.info(
                "metric_score_complete",
                metric=self.name,
                span_id=sample.source_span_id,
                score=score_val,
                latency_ms=latency_ms,
            )

            return Success(
                EvaluationResult(
                    span_id=sample.source_span_id or "unknown",
                    evaluator_type=self.name,
                    display_name=self.display_name,
                    score_interpretation=self.score_interpretation,
                    score=score_val,
                    label=None,
                    explanation=explanation,
                    model_used=self.model,
                    evaluated_at=datetime.now(UTC),
                    latency_ms=latency_ms,
                )
            )

        except RetryExhaustedError as e:
            latency_ms = (time.perf_counter() - start_time) * 1000
            logger.error(
                "metric_score_retry_exhausted",
                metric=self.name,
                span_id=sample.source_span_id,
                attempts=len(e.errors),
                last_error=str(e.errors[-1]) if e.errors else "unknown",
                latency_ms=latency_ms,
            )
            return Failure(f"{self.display_name} scoring failed after retries: {e}")

        except Exception as e:
            latency_ms = (time.perf_counter() - start_time) * 1000
            logger.error(
                "metric_score_failed",
                metric=self.name,
                span_id=sample.source_span_id,
                error=str(e),
                exc_info=True,
                latency_ms=latency_ms,
            )
            return Failure(f"{self.display_name} scoring failed: {e}")
