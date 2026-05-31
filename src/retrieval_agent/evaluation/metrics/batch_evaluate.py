"""Batch evaluation using RAGAS v0.4 collections metrics with abatch_score().

This module provides high-performance batch evaluation by using RAGAS's modern
metric API (ragas.metrics.collections) with abatch_score() for parallel scoring.

Performance characteristics:
- Uses abatch_score() which runs asyncio.gather internally
- Chunked concurrency to respect API rate limits
- Per-metric evaluation with proper input shapes
- Real-time progress tracking via callback

Usage:
    samples = [SampleEvaluationResult(...), ...]  # With answers already generated
    results = await batch_evaluate_samples(
        samples=samples,
        metrics=["faithfulness", "answer_relevancy"],
        judge_model="vertex_ai/gemini-2.5-pro",
        max_workers=8,  # Start low to avoid rate limiting, increase if stable
        timeout=120,
    )
"""

import os
import time
from collections.abc import Callable

import structlog
from ragas.metrics.collections import AnswerRelevancy, Faithfulness

from retrieval_agent.evaluation.model_comparison import SampleEvaluationResult

logger = structlog.get_logger(__name__)


def _get_embedding_adapter():
    """Create embedding adapter for RAGAS AnswerRelevancy metric.

    Returns:
        LiteLLMEmbeddings if successful, None if embedding setup fails.
        Returns None to allow graceful degradation - answer_relevancy will be skipped.
    """
    from ragas.embeddings import LiteLLMEmbeddings

    embedding_model = os.environ.get("EMBEDDING_MODEL_EVALUATION", "vertex_ai/gemini-embedding-001")

    try:
        adapter = LiteLLMEmbeddings(model=embedding_model)

        # Only run health check if explicitly enabled (avoids billable API call)
        if os.environ.get("RAGAS_EMBEDDING_HEALTH_CHECK", "").lower() == "true":
            # Test that embedding works with a simple query
            # This catches auth errors, model not found, etc. early
            test_embedding = adapter.embed_text("test embedding connectivity")
            if not test_embedding or len(test_embedding) == 0:
                logger.error(
                    "embedding_adapter_empty_result",
                    model=embedding_model,
                    reason="Embedding returned empty result - check model configuration",
                )
                return None

            logger.debug(
                "embedding_adapter_initialized",
                model=embedding_model,
                test_embedding_length=len(test_embedding),
            )
        else:
            logger.debug(
                "embedding_adapter_initialized",
                model=embedding_model,
                health_check="skipped",
            )

        return adapter

    except Exception as e:
        logger.error(
            "embedding_adapter_failed",
            model=embedding_model,
            error=str(e),
            reason="Failed to initialize embedding adapter. answer_relevancy metric will be skipped.",
        )
        return None


async def batch_evaluate_samples(
    samples: list[SampleEvaluationResult],
    metrics: list[str],
    judge_model: str,
    max_workers: int = 8,
    timeout: int = 120,
    on_progress: Callable[[int, int], None] | None = None,
) -> list[SampleEvaluationResult]:
    """Evaluate all samples using RAGAS v0.4 collections abatch_score().

    Uses the modern RAGAS metrics API (ragas.metrics.collections) which provides
    abatch_score() for parallel evaluation via asyncio.gather. Inputs are chunked
    into batches of max_workers to respect API rate limits.

    Args:
        samples: Samples with answers already generated.
        metrics: Metric names (e.g., ["faithfulness", "answer_relevancy"]).
        judge_model: LLM for evaluation (e.g., "vertex_ai/gemini-2.5-pro").
        max_workers: Chunk size for concurrent LLM calls (default: 8).
        timeout: Unused (kept for API compat). Rate limiting is handled by chunking.
        on_progress: Optional callback (completed, total) for progress updates.

    Returns:
        Samples with metrics populated in their metrics dict.

    Example:
        >>> samples = [SampleEvaluationResult(
        ...     sample_id="1",
        ...     model_id="gpt-5.2",
        ...     question="What is RAG?",
        ...     answer="RAG stands for...",
        ...     retrieved_contexts=["Context about RAG..."],
        ... )]
        >>> results = await batch_evaluate_samples(
        ...     samples=samples,
        ...     metrics=["faithfulness"],
        ...     judge_model="vertex_ai/gemini-2.5-pro",
        ... )
        >>> results[0].metrics["faithfulness"]
        0.85
    """
    start_time = time.perf_counter()

    # Filter to valid samples only (no errors, has answer)
    valid_samples = [s for s in samples if s.error is None and s.answer]
    valid_indices = [i for i, s in enumerate(samples) if s.error is None and s.answer]

    if not valid_samples:
        logger.warning("batch_evaluate_no_valid_samples")
        return samples

    logger.info(
        "batch_evaluate_starting",
        total_samples=len(samples),
        valid_samples=len(valid_samples),
        metrics=metrics,
        max_workers=max_workers,
        timeout=timeout,
    )

    # Create LLM using RAGAS v0.4 llm_factory with litellm adapter
    import instructor
    import litellm
    from ragas.llms import llm_factory

    client = instructor.from_litellm(litellm.acompletion)
    wrapped_llm = llm_factory(
        judge_model,
        provider="litellm",
        client=client,
        adapter="litellm",
        temperature=0,
    )

    # Build metric instances (name, instance) pairs
    metric_instances: list[tuple[str, Faithfulness | AnswerRelevancy]] = []
    skipped_metrics = []
    for metric_name in metrics:
        if metric_name == "faithfulness":
            metric_instances.append(("faithfulness", Faithfulness(llm=wrapped_llm)))
        elif metric_name == "answer_relevancy":
            embeddings = _get_embedding_adapter()
            if embeddings is None:
                logger.warning(
                    "answer_relevancy_skipped",
                    reason="Embedding adapter failed to initialize. Skipping answer_relevancy metric.",
                )
                skipped_metrics.append(metric_name)
            else:
                metric_instances.append(
                    ("answer_relevancy", AnswerRelevancy(llm=wrapped_llm, embeddings=embeddings))
                )
        else:
            logger.warning("batch_evaluate_unknown_metric", metric=metric_name)

    if not metric_instances:
        logger.warning(
            "batch_evaluate_no_metrics",
            skipped_metrics=skipped_metrics,
            reason="No metrics could be initialized. Check embedding and LLM configuration.",
        )
        return samples

    if skipped_metrics:
        logger.info(
            "batch_evaluate_partial_metrics",
            active_metrics=[name for name, _ in metric_instances],
            skipped_metrics=skipped_metrics,
        )

    # Calculate total evaluation tasks (samples x metrics) for progress tracking
    total_tasks = len(valid_samples) * len(metric_instances)
    completed_tasks = 0

    logger.info(
        "batch_evaluate_running",
        dataset_size=len(valid_samples),
        metric_count=len(metric_instances),
        total_tasks=total_tasks,
    )

    try:
        # Evaluate each metric across all samples using abatch_score()
        for metric_name, metric_instance in metric_instances:
            # Build input dicts — shape differs per metric
            inputs = []
            for s in valid_samples:
                input_dict: dict = {"user_input": s.question, "response": s.answer}
                if metric_name == "faithfulness":
                    input_dict["retrieved_contexts"] = (
                        s.retrieved_contexts if s.retrieved_contexts else []
                    )
                inputs.append(input_dict)

            # Process in chunks to respect API rate limits
            # (abatch_score uses raw asyncio.gather with no throttling)
            all_results = []
            for chunk_start in range(0, len(inputs), max_workers):
                chunk = inputs[chunk_start : chunk_start + max_workers]
                chunk_results = await metric_instance.abatch_score(chunk)
                all_results.extend(chunk_results)

                completed_tasks += len(chunk)
                if on_progress:
                    on_progress(completed_tasks, total_tasks)

            # Map results back to original samples
            for result_idx, sample_idx in enumerate(valid_indices):
                metric_result = all_results[result_idx]
                score = (
                    metric_result.value if hasattr(metric_result, "value") else float(metric_result)
                )

                # Handle NaN values (NaN != NaN is True)
                is_nan = isinstance(score, float) and score != score
                if score is not None and not is_nan:
                    samples[sample_idx].metrics[metric_name] = float(score)
                    if float(score) == 0.0 and metric_name == "answer_relevancy":
                        logger.warning(
                            "suspicious_zero_score",
                            sample_id=samples[sample_idx].sample_id,
                            metric=metric_name,
                            reason="answer_relevancy=0.0 may indicate embedding failure, not actual poor relevance",
                        )
                else:
                    logger.warning(
                        "batch_evaluate_nan_score",
                        sample_id=samples[sample_idx].sample_id,
                        metric=metric_name,
                        reason="Score was NaN or None - metric computation may have failed",
                    )

            logger.info(
                "batch_evaluate_metric_complete",
                metric=metric_name,
                scored_samples=sum(
                    1 for r in all_results if hasattr(r, "value") and r.value is not None
                ),
            )

        elapsed_ms = (time.perf_counter() - start_time) * 1000
        logger.info(
            "batch_evaluate_complete",
            total_samples=len(valid_samples),
            elapsed_ms=elapsed_ms,
            avg_ms_per_sample=elapsed_ms / len(valid_samples) if valid_samples else 0,
        )

    except Exception as e:
        logger.error(
            "batch_evaluate_failed",
            error=str(e),
            samples_affected=len(valid_samples),
        )
        # Mark all valid samples with error
        for idx in valid_indices:
            if samples[idx].error is None:
                samples[idx].error = f"Batch evaluation failed: {e}"

    return samples


async def batch_evaluate_with_fallback(
    samples: list[SampleEvaluationResult],
    metrics: list[str],
    judge_model: str,
    max_workers: int = 8,
    timeout: int = 120,
    on_progress: Callable[[int, int], None] | None = None,
) -> list[SampleEvaluationResult]:
    """Evaluate samples with batch API, falling back to sequential on failure.

    This function tries the fast batch evaluation first, and if it fails
    completely, falls back to the sequential evaluation method.

    Args:
        samples: Samples with answers already generated.
        metrics: Metric names.
        judge_model: LLM for evaluation.
        max_workers: Max concurrent LLM calls.
        timeout: Per-call timeout in seconds.
        on_progress: Optional progress callback.

    Returns:
        Samples with metrics populated.
    """
    try:
        return await batch_evaluate_samples(
            samples=samples,
            metrics=metrics,
            judge_model=judge_model,
            max_workers=max_workers,
            timeout=timeout,
            on_progress=on_progress,
        )
    except Exception as e:
        logger.warning(
            "batch_evaluate_fallback_to_sequential",
            error=str(e),
        )

        # Fall back to sequential evaluation
        from retrieval_agent.evaluation.model_comparison import evaluate_samples_with_metrics

        return await evaluate_samples_with_metrics(
            samples=samples,
            metrics=metrics,
            judge_model=judge_model,
            on_progress=on_progress,
        )
