"""Model comparison for RAG evaluation.

This module provides functionality to compare multiple RAG generation models
on the same dataset, tracking per-model metrics, costs, and latency.
"""

import asyncio
import os
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

import structlog
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    import httpx

from retrieval_agent.observability.decorators import with_trace_context
from retrieval_agent.observability.spans import create_span

logger = structlog.get_logger(__name__)


class SampleEvaluationResult(BaseModel):
    """Evaluation result for a single sample with a single model.

    Attributes:
        sample_id: Dataset sample ID.
        model_id: LiteLLM model string.
        question: Input question.
        answer: Model's generated answer.
        metrics: Metric name → score for this sample.
        cost_usd: Cost for this generation.
        latency_ms: Response latency in milliseconds.
        error: Error message if evaluation failed.
    """

    # Identity
    sample_id: str = Field(..., description="Dataset sample ID")
    model_id: str = Field(..., description="LiteLLM model string")

    # Response
    question: str = Field(..., description="Input question")
    answer: str = Field(default="", description="Model's generated answer")

    # Context (for evaluation)
    retrieved_contexts: list[str] = Field(
        default_factory=list, description="Retrieved document chunks"
    )
    reference_answer: str | None = Field(None, description="Ground truth answer")
    context_source: Literal["api", "dataset", "reference_fallback", "none"] = Field(
        default="none",
        description="Where retrieved_contexts came from: api (from RAG agent), dataset (from input data), reference_fallback (used reference_answer), none (no context)",
    )

    # Metrics
    metrics: dict[str, float] = Field(
        default_factory=dict,
        description="Metric name → score for this sample",
    )

    # Cost & latency
    cost_usd: float = Field(default=0.0, ge=0.0)
    latency_ms: float = Field(default=0.0, ge=0.0)
    tokens_used: int = Field(default=0, ge=0, description="Total tokens used")

    # Trace correlation
    trace_id: str | None = Field(None, description="Phoenix trace/span ID from agent response")

    # Error handling
    error: str | None = Field(None, description="Error message if evaluation failed")

    @property
    def succeeded(self) -> bool:
        """Check if the evaluation completed without errors."""
        return self.error is None


class ModelEvaluationResult(BaseModel):
    """Evaluation results for a single model.

    Contains aggregated metrics, costs, and per-sample results.

    Attributes:
        model_id: LiteLLM model string.
        metrics: Metric name → average score.
        total_cost_usd: Total cost in USD.
        avg_latency_ms: Average response latency.
        total_latency_ms: Total latency for all samples.
        error_count: Number of failed samples.
        total_samples: Total samples evaluated.
        sample_results: Per-sample evaluation results.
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
    total_latency_ms: float = Field(
        default=0.0, ge=0.0, description="Total latency for all samples"
    )

    # Token tracking
    total_tokens: int = Field(default=0, ge=0, description="Total tokens used")

    # Error tracking
    error_count: int = Field(default=0, ge=0, description="Number of failed samples")
    total_samples: int = Field(default=0, ge=0, description="Total samples evaluated")

    # Context source tracking (for diagnostic purposes)
    context_from_api: int = Field(default=0, ge=0, description="Samples with context from RAG API")
    context_from_dataset: int = Field(
        default=0, ge=0, description="Samples with context from input dataset"
    )
    context_from_reference: int = Field(
        default=0,
        ge=0,
        description="Samples using reference_answer as fallback context (WARNING: misleading faithfulness)",
    )
    context_none: int = Field(default=0, ge=0, description="Samples with no context available")

    # Per-sample results (optional, for detailed analysis)
    sample_results: list[SampleEvaluationResult] = Field(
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

    @property
    def context_retrieval_rate(self) -> float:
        """Percentage of samples with real context (API or dataset, not fallback)."""
        real_context = self.context_from_api + self.context_from_dataset
        return real_context / self.total_samples if self.total_samples > 0 else 0.0

    @property
    def has_context_quality_issues(self) -> bool:
        """True if a significant portion of samples used fallback context."""
        return self.context_from_reference > 0 or self.context_none > 0

    def aggregate_metrics(self) -> None:
        """Aggregate metrics from sample results."""
        if not self.sample_results:
            return

        # Collect all metric scores
        metric_scores: dict[str, list[float]] = {}
        total_cost = 0.0
        total_latency = 0.0
        total_tokens = 0
        error_count = 0

        # Context source counts
        ctx_api = 0
        ctx_dataset = 0
        ctx_reference = 0
        ctx_none = 0

        for sample in self.sample_results:
            if sample.error:
                error_count += 1
            else:
                for metric_name, score in sample.metrics.items():
                    if metric_name not in metric_scores:
                        metric_scores[metric_name] = []
                    metric_scores[metric_name].append(score)

            total_cost += sample.cost_usd
            total_latency += sample.latency_ms
            total_tokens += sample.tokens_used

            # Count context sources
            if sample.context_source == "api":
                ctx_api += 1
            elif sample.context_source == "dataset":
                ctx_dataset += 1
            elif sample.context_source == "reference_fallback":
                ctx_reference += 1
            else:
                ctx_none += 1

        # Calculate averages
        for metric_name, scores in metric_scores.items():
            self.metrics[metric_name] = sum(scores) / len(scores) if scores else 0.0

        self.total_cost_usd = total_cost
        self.total_latency_ms = total_latency
        self.total_tokens = total_tokens
        self.error_count = error_count
        self.total_samples = len(self.sample_results)

        # Context stats
        self.context_from_api = ctx_api
        self.context_from_dataset = ctx_dataset
        self.context_from_reference = ctx_reference
        self.context_none = ctx_none

        successful = self.total_samples - error_count
        self.avg_latency_ms = total_latency / successful if successful > 0 else 0.0


class ModelComparisonRun(BaseModel):
    """A multi-model evaluation run.

    Compares multiple RAG generation models on the same dataset
    using a consistent evaluation judge.

    Attributes:
        run_id: Unique run identifier.
        models: LiteLLM model strings to compare.
        judge_model: Model used for evaluation judgments.
        dataset_name: Phoenix dataset name or local JSONL path.
        results: Evaluation results per model.
        started_at: When the run started.
        completed_at: When the run completed.
        status: Current run status.
        error_message: Error message if run failed.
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
    metrics: list[str] = Field(
        default_factory=lambda: ["faithfulness", "answer_relevancy"],
        description="RAGAS metrics to compute",
    )

    # Results (populated after run)
    results: dict[str, ModelEvaluationResult] = Field(
        default_factory=dict,
        description="Evaluation results per model",
    )

    # Timing
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = Field(None)

    # Status
    status: Literal["pending", "running", "completed", "failed"] = Field(default="pending")
    error_message: str | None = Field(None)

    # Dataset info
    total_samples: int = Field(default=0, description="Total samples in dataset")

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

    def start(self) -> None:
        """Mark the run as started."""
        self.status = "running"
        self.started_at = datetime.now(UTC)

    def complete(self) -> None:
        """Mark the run as completed."""
        self.status = "completed"
        self.completed_at = datetime.now(UTC)

    def fail(self, error: str) -> None:
        """Mark the run as failed."""
        self.status = "failed"
        self.error_message = error
        self.completed_at = datetime.now(UTC)


async def evaluate_sample_with_model(
    sample: dict[str, Any],
    model_id: str,
    agent_url: str,
    sample_id: str,
    enabled_tools: list[str] | None = None,
    http_client: "httpx.AsyncClient | None" = None,
) -> SampleEvaluationResult:
    """Evaluate a single sample with a specific model.

    Args:
        sample: Dataset sample with question, reference_answer, etc.
        model_id: LiteLLM model string.
        agent_url: RAG agent endpoint URL.
        sample_id: Unique sample identifier.
        enabled_tools: List of tool names to enable (e.g., ["legal"]).

    Returns:
        SampleEvaluationResult with generated answer and metrics.
    """
    import httpx
    import litellm

    question = sample.get("question", sample.get("user_input", ""))
    # Support multiple field names used in different dataset formats
    reference_answer = (
        sample.get("reference_answer")
        or sample.get("expected_answer")
        or sample.get("reference")
        or ""
    )
    retrieved_contexts = sample.get("retrieved_contexts", [])

    result = SampleEvaluationResult(
        sample_id=sample_id,
        model_id=model_id,
        question=question,
        reference_answer=reference_answer,
        retrieved_contexts=retrieved_contexts,
    )

    start_time = time.time()

    try:
        # Build request payload
        request_json: dict[str, Any] = {
            "query": question,
            "model_override": model_id,
            # Use eval-indexer user to access documents indexed during evaluation setup
            "user_context": {
                "user_id": "eval-indexer",
                "department": "default",
                "role": "user",
            },
        }
        # Add tools if specified to enable retrieval
        if enabled_tools:
            request_json["tools"] = [{"name": t} for t in enabled_tools]

        # Call the RAG agent to get an answer
        # Reuse shared client if available, otherwise create one
        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=60.0)
        try:
            response = await client.post(
                f"{agent_url}/api/internal/query",
                json=request_json,
            )
            response.raise_for_status()
            data = response.json()
        finally:
            if owns_client:
                await client.aclose()

        # Capture Phoenix trace/span ID for annotation correlation
        result.trace_id = response.headers.get("X-Trace-ID")
        if not result.trace_id:
            logger.debug(
                "no_trace_id_in_response",
                sample_id=sample_id,
                model_id=model_id,
            )

        result.answer = data.get("answer", "")
        result.latency_ms = (time.time() - start_time) * 1000

        # Extract cost and token info from response if available.
        # Spec 022 follow-up: prefer the per-request total_cost_usd from
        # the agent's response metadata (covers gate + agent + judge +
        # tools, including Perplexity api_response cost and AKB-reported
        # cost). Falls back to legacy top-level keys for older agent
        # builds that didn't expose total_cost_usd, then to LiteLLM
        # text-based estimation as a last resort.
        meta = data.get("metadata") or {}
        if isinstance(meta, dict) and meta.get("total_cost_usd") is not None:
            result.cost_usd = float(meta["total_cost_usd"])
        elif "cost_usd" in data:
            result.cost_usd = float(data["cost_usd"])
        if isinstance(meta, dict) and meta.get("tokens_used") is not None:
            result.tokens_used = int(meta["tokens_used"])
        elif "tokens_used" in data:
            result.tokens_used = int(data["tokens_used"])

        # If no direct cost, estimate using litellm.completion_cost with prompt/completion strings
        # LiteLLM's completion_cost accepts model + prompt + completion strings
        if result.cost_usd == 0.0 and result.answer:
            try:
                result.cost_usd = await asyncio.to_thread(
                    litellm.completion_cost,
                    model=model_id,
                    prompt=question,
                    completion=result.answer,
                )
                logger.debug(
                    "cost_estimated_from_text",
                    model=model_id,
                    estimated_cost=result.cost_usd,
                )
            except Exception as e:
                # Cost estimation failed - this is fine, we just won't have cost data
                # Some models may not have pricing info in litellm
                logger.debug(
                    "cost_estimation_failed",
                    model=model_id,
                    error=str(e),
                )

        # Extract contexts from sources array in response
        # The agent returns sources[].content, not a "contexts" array
        # Only overwrite if we got actual content from the API
        if "sources" in data and data["sources"]:
            api_contexts = [
                source.get("content", "") for source in data["sources"] if source.get("content")
            ]
            if api_contexts:
                result.retrieved_contexts = api_contexts
                result.context_source = "api"
                logger.debug(
                    "context_from_api",
                    sample_id=sample_id,
                    context_count=len(api_contexts),
                )

        # If still no contexts, try to use context from the dataset sample
        # This allows evaluation to work when KB is not indexed
        if not result.retrieved_contexts:
            # Try various field names used in different dataset formats
            for ctx_field in ["context", "contexts", "context_references", "documents"]:
                ctx_value = sample.get(ctx_field)
                if ctx_value:
                    if isinstance(ctx_value, list):
                        result.retrieved_contexts = [
                            str(c.get("content", c) if isinstance(c, dict) else c)
                            for c in ctx_value
                            if c
                        ]
                    elif isinstance(ctx_value, str):
                        result.retrieved_contexts = [ctx_value]
                    if result.retrieved_contexts:
                        result.context_source = "dataset"
                        logger.debug(
                            "context_from_dataset",
                            sample_id=sample_id,
                            context_count=len(result.retrieved_contexts),
                            field=ctx_field,
                        )
                        break

        # Last resort: use expected_answer as synthetic context for faithfulness
        # This is a fallback when KB has no indexed documents
        # WARNING: This means faithfulness will measure answer vs reference, not retrieval quality
        if not result.retrieved_contexts and result.reference_answer:
            logger.warning(
                "using_reference_as_context",
                sample_id=sample_id,
                reason="No retrieved contexts available, using reference answer as synthetic context. "
                "Faithfulness scores will be misleading - they measure answer vs reference, not retrieval quality.",
            )
            result.retrieved_contexts = [result.reference_answer]
            result.context_source = "reference_fallback"

        # If still no context at all, mark as none
        if not result.retrieved_contexts:
            result.context_source = "none"
            logger.warning(
                "no_context_available",
                sample_id=sample_id,
                reason="No context from API, dataset, or reference. Faithfulness cannot be computed.",
            )

    except Exception as e:
        error_msg = f"{type(e).__name__}: {e}" if str(e) else repr(e)
        result.error = error_msg
        result.latency_ms = (time.time() - start_time) * 1000
        logger.warning(
            "sample_evaluation_failed",
            sample_id=sample_id,
            model_id=model_id,
            error=error_msg,
        )

    return result


async def evaluate_samples_with_metrics(
    samples: list[SampleEvaluationResult],
    metrics: list[str],
    judge_model: str,
    on_progress: Callable[[int, int], None] | None = None,
) -> list[SampleEvaluationResult]:
    """Evaluate samples with RAGAS metrics.

    Args:
        samples: Sample results with answers.
        metrics: Metric names to compute.
        judge_model: Model for evaluation judgments.
        on_progress: Optional callback for progress updates (completed, total).

    Returns:
        Updated samples with metric scores.
    """
    from typing import cast

    from retrieval_agent.core.types import is_failure, is_success
    from retrieval_agent.evaluation.metrics import MetricFactory, MetricType

    # Skip samples with errors
    valid_samples = [s for s in samples if s.error is None]

    if not valid_samples:
        return samples

    # Initialize factory with judge model
    factory = MetricFactory(model=judge_model)

    # Initialize metrics
    metric_instances = []
    for metric_name in metrics:
        try:
            metric = factory.create(cast(MetricType, metric_name))
            metric_instances.append((metric_name, metric))
        except Exception as e:
            logger.warning("metric_init_failed", metric=metric_name, error=str(e))

    # Progress tracking
    total_evaluations = len(valid_samples) * len(metric_instances)
    completed_evaluations = 0

    # Evaluate each sample
    for sample in valid_samples:
        from retrieval_agent.evaluation import RAGSample

        rag_sample = RAGSample(
            question=sample.question,
            answer=sample.answer,
            retrieved_contexts=sample.retrieved_contexts,
            reference_answer=sample.reference_answer,
        )

        for metric_name, metric in metric_instances:
            try:
                result = await metric.score(rag_sample)
                if is_success(result) and result.value.score is not None:
                    sample.metrics[metric_name] = result.value.score
                elif is_failure(result):
                    logger.warning(
                        "metric_evaluation_failed",
                        sample_id=sample.sample_id,
                        metric=metric_name,
                        error=result.error,
                    )
            except Exception as e:
                logger.warning(
                    "metric_evaluation_failed",
                    sample_id=sample.sample_id,
                    metric=metric_name,
                    error=str(e),
                )

            # Update progress after each metric evaluation
            completed_evaluations += 1
            if on_progress:
                on_progress(completed_evaluations, total_evaluations)

    return samples


async def run_model_comparison(
    dataset: list[dict[str, Any]],
    models: list[str],
    metrics: list[str],
    judge_model: str,
    agent_url: str = "http://localhost:8005",
    concurrency: int = 5,
    on_progress: Any = None,
    enabled_tools: list[str] | None = None,
) -> ModelComparisonRun:
    """Run model comparison on a dataset.

    Evaluates multiple models on the same dataset, computing metrics
    for each model and aggregating results.

    Args:
        dataset: List of samples with question, reference_answer, etc.
        models: LiteLLM model strings to compare.
        metrics: RAGAS metric names to compute.
        judge_model: Model for evaluation judgments.
        agent_url: RAG agent endpoint URL.
        concurrency: Max concurrent evaluations.
        on_progress: Optional callback for progress updates.
        enabled_tools: List of tool names to enable (e.g., ["legal"]).
            Required for RAG retrieval to work properly.

    Returns:
        ModelComparisonRun with results for all models.
    """
    run = ModelComparisonRun(
        models=models,
        judge_model=judge_model,
        dataset_name="inline",
        metrics=metrics,
        total_samples=len(dataset),
    )
    run.start()

    logger.info(
        "model_comparison_started",
        run_id=run.run_id,
        models=models,
        sample_count=len(dataset),
    )

    async with with_trace_context(tags=["evaluation:model-comparison"]):
        with create_span(
            name="model_comparison",
            attributes={
                "run_id": run.run_id,
                "model_count": len(models),
                "sample_count": len(dataset),
            },
        ) as root_span:
            try:
                import httpx

                async with httpx.AsyncClient(timeout=60.0) as shared_client:
                    for model_id in models:
                        logger.info("evaluating_model", model_id=model_id)

                        with create_span(
                            name="model_evaluation",
                            attributes={"model": model_id},
                        ) as model_span:
                            model_result = ModelEvaluationResult(model_id=model_id)

                            # Generate answers for all samples
                            sample_results = []
                            semaphore = asyncio.Semaphore(concurrency)

                            # Bind loop variables to avoid B023 lint error
                            async def evaluate_with_semaphore(
                                sample: dict,
                                idx: int,
                                sem: asyncio.Semaphore = semaphore,
                                mid: str = model_id,
                                tools: list[str] | None = enabled_tools,
                            ) -> SampleEvaluationResult:
                                async with sem:
                                    return await evaluate_sample_with_model(
                                        sample=sample,
                                        model_id=mid,
                                        agent_url=agent_url,
                                        sample_id=f"sample-{idx}",
                                        enabled_tools=tools,
                                        http_client=shared_client,
                                    )

                            tasks = [
                                evaluate_with_semaphore(sample, idx)
                                for idx, sample in enumerate(dataset)
                            ]

                            # Execute with progress tracking
                            for coro in asyncio.as_completed(tasks):
                                result = await coro
                                sample_results.append(result)

                                if on_progress:
                                    on_progress(
                                        model_id=model_id,
                                        phase="generation",
                                        completed=len(sample_results),
                                        total=len(dataset),
                                    )

                            # Evaluate with metrics (with progress tracking)
                            # Use batch evaluation for performance (10-20x faster)
                            use_batch = (
                                os.environ.get("USE_BATCH_EVALUATION", "true").lower() == "true"
                            )

                            # Create scoring progress callback with bound model_id
                            # (factory function to avoid late-binding closure issues)
                            def make_scoring_progress(
                                mid: str,
                            ) -> Callable[[int, int], None] | None:
                                if on_progress is None:
                                    return None

                                def callback(c: int, t: int) -> None:
                                    on_progress(
                                        model_id=mid,
                                        phase="metrics",
                                        completed=c,
                                        total=t,
                                    )

                                return callback

                            scoring_progress = make_scoring_progress(model_id)

                            if use_batch:
                                from retrieval_agent.evaluation.metrics.batch_evaluate import (
                                    batch_evaluate_samples,
                                )

                                # Read max_workers from env for tunability
                                max_workers = int(os.environ.get("EVAL_MAX_WORKERS", "8"))

                                sample_results = await batch_evaluate_samples(
                                    samples=sample_results,
                                    metrics=metrics,
                                    judge_model=judge_model,
                                    max_workers=max_workers,
                                    timeout=120,
                                    on_progress=scoring_progress,
                                )
                            else:
                                # Fallback to sequential evaluation
                                sample_results = await evaluate_samples_with_metrics(
                                    sample_results,
                                    metrics,
                                    judge_model,
                                    on_progress=scoring_progress,
                                )

                            model_result.sample_results = sample_results
                            model_result.aggregate_metrics()

                            run.results[model_id] = model_result
                            model_span.set_attribute("error_count", model_result.error_count)

                        logger.info(
                            "model_evaluation_complete",
                            model_id=model_id,
                            metrics=model_result.metrics,
                            cost_usd=model_result.total_cost_usd,
                            error_count=model_result.error_count,
                        )

                    run.complete()
                    root_span.set_attribute("duration_seconds", run.duration_seconds)

                    logger.info(
                        "model_comparison_complete",
                        run_id=run.run_id,
                        duration_seconds=run.duration_seconds,
                    )

            except Exception as e:
                run.fail(str(e))
                logger.error("model_comparison_failed", run_id=run.run_id, error=str(e))

    return run


async def log_comparison_to_phoenix(
    run: ModelComparisonRun,
    experiment_name: str | None = None,
) -> None:
    """Log comparison results to Phoenix as an experiment.

    Args:
        run: Completed ModelComparisonRun.
        experiment_name: Optional experiment name (defaults to run_id).
    """
    with create_span(
        name="log_comparison_to_phoenix",
        attributes={"run_id": run.run_id, "model_count": len(run.results)},
    ):
        try:
            from urllib.parse import urlparse

            from phoenix.client import Client

            raw_url = os.environ.get("OBSERVABILITY__ENDPOINT", "http://localhost:6006")
            parsed = urlparse(raw_url)
            phoenix_base = f"{parsed.scheme}://{parsed.netloc}"
            client = Client(base_url=phoenix_base)
            experiment_name = experiment_name or f"comparison-{run.run_id[:8]}"

            # Log results for each model
            for model_id, result in run.results.items():
                for sample in result.sample_results:
                    # Skip if no real Phoenix span ID was captured
                    if not sample.trace_id:
                        logger.warning(
                            "skipping_annotation_no_trace_id",
                            sample_id=sample.sample_id,
                            model_id=model_id,
                        )
                        continue

                    # Log as annotation using current Phoenix API
                    await asyncio.to_thread(
                        client.spans.add_span_annotation,
                        span_id=sample.trace_id,
                        annotation_name=f"comparison-{model_id}",
                        annotator_kind="LLM",
                        label="success" if sample.succeeded else "error",
                        score=sample.metrics.get("faithfulness", 0.0),
                        explanation=f"Model: {model_id}, Metrics: {sample.metrics}",
                        metadata={
                            "model_id": model_id,
                            "experiment": experiment_name,
                            "cost_usd": sample.cost_usd,
                            "latency_ms": sample.latency_ms,
                            "evaluated_at": datetime.now(UTC).isoformat(),
                        },
                    )

                    # Spec 022 follow-up — write a sibling annotation
                    # carrying cost_usd as the score so Phoenix UI can
                    # plot cost-per-model distribution in experiments view
                    # (the comparison- annotation above uses faithfulness
                    # as the score; cost lives in metadata which UI
                    # doesn't chart by default).
                    if sample.cost_usd > 0:
                        await asyncio.to_thread(
                            client.spans.add_span_annotation,
                            span_id=sample.trace_id,
                            annotation_name=f"cost-{model_id}",
                            annotator_kind="CODE",
                            score=sample.cost_usd,
                            label=experiment_name,
                            explanation=(
                                f"Total request cost in USD for {model_id} "
                                f"in experiment {experiment_name}."
                            ),
                            metadata={
                                "unit": "USD",
                                "model_id": model_id,
                                "experiment": experiment_name,
                                "latency_ms": sample.latency_ms,
                            },
                        )

            logger.info(
                "comparison_logged_to_phoenix",
                experiment_name=experiment_name,
                models=list(run.results.keys()),
            )

        except Exception as e:
            logger.warning("phoenix_logging_failed", error=str(e))
