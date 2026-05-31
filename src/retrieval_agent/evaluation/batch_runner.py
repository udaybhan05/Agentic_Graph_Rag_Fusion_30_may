"""Async batch evaluation orchestrator.

This module provides the BatchRunner class for orchestrating batch
evaluation of RAG traces using Phoenix evaluators and RAGAS metrics.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import structlog

from retrieval_agent.core.types import is_success
from retrieval_agent.evaluation.data_model import (
    EvaluationBatch,
    EvaluationConfig,
    EvaluationResult,
    RAGSample,
)
from retrieval_agent.evaluation.evaluators import EvaluatorFactory
from retrieval_agent.evaluation.metrics import MetricFactory
from retrieval_agent.evaluation.result_logger import ResultLogger
from retrieval_agent.evaluation.trace_fetcher import TraceFetcher
from retrieval_agent.observability.decorators import with_trace_context
from retrieval_agent.observability.spans import create_span

logger = structlog.get_logger()

# Mapping from evaluator/metric name to human-readable display name and score interpretation.
# Used for failed results where the evaluator/metric itself didn't produce a result.
_DISPLAY_META: dict[str, tuple[str, str]] = {
    "hallucination": ("Factual Grounding", "1.0 = fully grounded, 0.0 = hallucinated"),
    "qa": ("Answer Correctness", "1.0 = correct answer, 0.0 = incorrect"),
    "relevance": ("Answer Relevance", "1.0 = fully relevant, 0.0 = irrelevant"),
    "faithfulness": ("Faithfulness", "1.0 = faithful to context, 0.0 = unfaithful"),
    "answer_relevancy": ("Answer Relevancy", "1.0 = highly relevant, 0.0 = irrelevant"),
    "context_precision": (
        "Context Precision",
        "1.0 = all context relevant, 0.0 = no relevant context",
    ),
    "context_recall": ("Context Recall", "1.0 = all relevant info found, 0.0 = none found"),
}


def _get_display_meta(name: str) -> tuple[str, str]:
    """Get display_name and score_interpretation for an evaluator/metric name."""
    if name in _DISPLAY_META:
        return _DISPLAY_META[name]
    # Fallback: title-case the name
    return (name.replace("_", " ").title(), "1.0 = best, 0.0 = worst")


async def run_with_concurrency[T](
    tasks: list[Callable[[], Awaitable[T]]],
    max_concurrent: int = 10,
) -> list[T | Exception]:
    """Run async tasks with bounded concurrency.

    Uses asyncio.Semaphore to limit the number of concurrent executions,
    preventing resource exhaustion and rate limiting issues.

    Args:
        tasks: List of async callables (zero-argument coroutine functions).
        max_concurrent: Maximum concurrent executions.

    Returns:
        List of results or exceptions (same order as tasks).

    Note:
        Exceptions are captured, not raised. Check results for
        Exception instances to handle failures.
    """
    semaphore = asyncio.Semaphore(max_concurrent)

    async def bounded_task(task: Callable[[], Awaitable[T]]) -> T | Exception:
        async with semaphore:
            try:
                return await task()
            except Exception as e:
                return e

    return await asyncio.gather(*[bounded_task(t) for t in tasks])


class BatchRunner:
    """Orchestrate batch evaluation of RAG traces.

    Coordinates fetching traces from Phoenix, running evaluators,
    and logging results back to Phoenix.
    """

    def __init__(self, config: EvaluationConfig):
        """Initialize batch runner.

        Args:
            config: Evaluation configuration specifying time window,
                    evaluators, metrics, and execution parameters.
        """
        self.config = config
        self.trace_fetcher = TraceFetcher(project_name=config.project_name)
        self.result_logger = ResultLogger(project_name=config.project_name)
        self.evaluator_factory = EvaluatorFactory(model=config.model)
        self.metric_factory = MetricFactory(
            model=config.model,
            embedding_model=config.embedding_model,
            embedding_dimensions=config.embedding_dimensions,
        )

    async def run(self) -> EvaluationBatch:
        """Execute batch evaluation.

        Process:
            1. Calculate time window from config
            2. Fetch traces from Phoenix
            3. Create evaluators from config
            4. Run evaluations with bounded concurrency
            5. Log results back to Phoenix
            6. Return batch summary

        Returns:
            EvaluationBatch with statistics.

        Note:
            Continues processing even if individual evaluations fail.
            Errors are logged but don't stop the batch.
        """
        # Calculate time window
        end_time = datetime.now(UTC)
        start_time = end_time - timedelta(hours=self.config.time_window_hours)

        # Combine evaluator and metric types for tracking
        all_evaluator_types = list(self.config.phoenix_evaluators) + list(self.config.ragas_metrics)

        # Initialize batch tracking
        batch = EvaluationBatch(
            start_time=start_time,
            end_time=end_time,
            project_name=self.config.project_name,
            evaluator_types=all_evaluator_types,
            concurrency=self.config.concurrency,
            batch_started_at=datetime.now(UTC),
        )

        logger.info(
            "batch_evaluation_starting",
            start_time=start_time.isoformat(),
            end_time=end_time.isoformat(),
            evaluators=self.config.phoenix_evaluators,
            metrics=self.config.ragas_metrics,
            concurrency=self.config.concurrency,
        )

        async with with_trace_context(tags=["evaluation:batch"]):
            with create_span(
                name="batch_evaluation",
                attributes={
                    "batch.trace_count": 0,
                    "batch.evaluator_types": ",".join(all_evaluator_types),
                    "batch.concurrency": self.config.concurrency,
                },
            ) as root_span:
                try:
                    # Fetch traces
                    with create_span(name="fetch_traces") as fetch_span:
                        samples = await self.trace_fetcher.fetch_traces(start_time, end_time)
                        batch.total_traces = len(samples)
                        fetch_span.set_attribute("trace_count", len(samples))

                    root_span.set_attribute("batch.trace_count", len(samples))

                    if not samples:
                        logger.info("no_traces_to_evaluate")
                        batch.batch_completed_at = datetime.now(UTC)
                        return batch

                    # Run evaluations
                    with create_span(
                        name="evaluate_samples",
                        attributes={"sample_count": len(samples)},
                    ) as eval_span:
                        results = await self.run_on_samples(samples)
                        eval_span.set_attribute("result_count", len(results))

                    # Count successes and failures
                    batch.successful_evaluations = sum(1 for r in results if r.succeeded)
                    batch.failed_evaluations = sum(1 for r in results if not r.succeeded)

                    root_span.set_attribute(
                        "batch.successful_evaluations", batch.successful_evaluations
                    )
                    root_span.set_attribute("batch.failed_evaluations", batch.failed_evaluations)

                    # Log results back to Phoenix
                    successful_results = [r for r in results if r.succeeded]
                    if successful_results:
                        with create_span(
                            name="log_results",
                            attributes={"result_count": len(successful_results)},
                        ):
                            logged, failed = await self.result_logger.log_results_batch(
                                successful_results, concurrency=self.config.concurrency
                            )
                        logger.info(
                            "results_logged_to_phoenix",
                            logged=logged,
                            failed=failed,
                        )

                except Exception as e:
                    logger.error("batch_evaluation_failed", error=str(e))
                    raise

                finally:
                    batch.batch_completed_at = datetime.now(UTC)

        logger.info(
            "batch_evaluation_complete",
            total_traces=batch.total_traces,
            successful=batch.successful_evaluations,
            failed=batch.failed_evaluations,
            completion_rate=f"{batch.completion_rate:.1%}",
            duration_seconds=batch.duration_seconds,
        )

        return batch

    async def run_on_samples(
        self,
        samples: list[RAGSample],
    ) -> list[EvaluationResult]:
        """Run evaluation on provided samples.

        Runs both Phoenix evaluators and RAGAS metrics as configured.
        Useful for testing or when samples are already loaded.

        Args:
            samples: Pre-loaded samples to evaluate.

        Returns:
            List of evaluation results (includes both successes and failures).
        """
        # Create Phoenix evaluators
        evaluators = []
        if self.config.phoenix_evaluators:
            evaluators = self.evaluator_factory.create_all(list(self.config.phoenix_evaluators))

        # Create RAGAS metrics
        metrics = []
        if self.config.ragas_metrics:
            metrics = self.metric_factory.create_all(list(self.config.ragas_metrics))

        # Build list of evaluation tasks
        tasks: list[Callable[[], Awaitable[EvaluationResult]]] = []
        skipped: dict[str, int] = {}

        for sample in samples:
            # Add Phoenix evaluator tasks
            for evaluator in evaluators:
                # Validate sample has required fields for this evaluator
                missing = evaluator.validate_sample(sample)
                if missing:
                    logger.info(
                        "skipping_evaluation",
                        span_id=sample.source_span_id,
                        evaluator=evaluator.name,
                        missing_fields=missing,
                    )
                    skipped[evaluator.name] = skipped.get(evaluator.name, 0) + 1
                    continue

                # Create closure for this sample/evaluator pair
                async def evaluate_task(
                    s: RAGSample = sample,
                    e=evaluator,
                ) -> EvaluationResult:
                    result = await e.evaluate(s)
                    if is_success(result):
                        return result.value
                    else:
                        # Create failed result with None score to distinguish from genuine 0.0
                        dn, si = _get_display_meta(e.name)
                        return EvaluationResult(
                            span_id=s.source_span_id or "unknown",
                            evaluator_type=e.name,
                            display_name=dn,
                            score_interpretation=si,
                            score=None,
                            model_used=self.config.model,
                            error=result.error,
                        )

                tasks.append(evaluate_task)

            # Add RAGAS metric tasks
            for metric in metrics:
                # Validate sample has required fields for this metric
                missing = metric.validate_sample(sample)
                if missing:
                    logger.info(
                        "skipping_metric",
                        span_id=sample.source_span_id,
                        metric=metric.name,
                        missing_fields=missing,
                    )
                    skipped[metric.name] = skipped.get(metric.name, 0) + 1
                    continue

                # Create closure for this sample/metric pair
                async def metric_task(
                    s: RAGSample = sample,
                    m=metric,
                ) -> EvaluationResult:
                    result = await m.score(s)
                    if is_success(result):
                        return result.value
                    else:
                        # Create failed result with None score to distinguish from genuine 0.0
                        dn, si = _get_display_meta(m.name)
                        return EvaluationResult(
                            span_id=s.source_span_id or "unknown",
                            evaluator_type=m.name,
                            display_name=dn,
                            score_interpretation=si,
                            score=None,
                            model_used=self.config.model,
                            error=result.error,
                        )

                tasks.append(metric_task)

        if skipped:
            logger.info(
                "evaluation_samples_skipped",
                skipped_counts=skipped,
                total_skipped=sum(skipped.values()),
            )

        logger.info(
            "running_evaluations",
            total_samples=len(samples),
            total_tasks=len(tasks),
            evaluators=[e.name for e in evaluators],
            metrics=[m.name for m in metrics],
        )

        # Run with bounded concurrency
        raw_results = await run_with_concurrency(tasks, self.config.concurrency)

        # Process results
        results: list[EvaluationResult] = []
        for raw in raw_results:
            if isinstance(raw, Exception):
                logger.error("evaluation_task_exception", error=str(raw))
            elif isinstance(raw, EvaluationResult):
                results.append(raw)

        return results
