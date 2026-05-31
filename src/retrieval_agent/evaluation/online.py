"""Online evaluation — background quality scoring after each sync query.

Runs configured Phoenix evaluators and RAGAS metrics on the completed
query's RAGSample in the background (tracked via ``BackgroundTaskManager``).

All eval LLM calls are wrapped in ``suppress_tracing()`` so they never
appear in the agent's Phoenix project.
"""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

import structlog
from langchain_core.messages import BaseMessage, ToolMessage

from retrieval_agent.core.types import Failure, Result, Success
from retrieval_agent.evaluation.config import EvalSettings, OnlineEvalConfig, get_eval_settings
from retrieval_agent.evaluation.context_utils import extract_contexts
from retrieval_agent.evaluation.data_model import EvaluationResult, RAGSample
from retrieval_agent.observability.decorators import suppress_tracing

if TYPE_CHECKING:
    from retrieval_agent.evaluation.data_model import EvaluatorType, MetricType
    from retrieval_agent.evaluation.evaluators.base import BasePhoenixEvaluator
    from retrieval_agent.evaluation.metrics.base import BaseRagasMetric

logger = structlog.get_logger()


ResponseCategory = Literal[
    "tool_using",
    "no_tool_substantive",
    "no_tool_conversational",
]
"""Classification of a turn for the online-eval scheduler.

- ``tool_using``: at least one retrieval tool returned context — full eval set
  applies (hallucination, faithfulness, qa, relevance, answer_relevancy).
- ``no_tool_substantive``: no retrieved contexts but the conversational gate
  classified the turn as ``substantive`` (e.g. "what is TCP?", "explain X").
  These are the riskiest hallucination cases since the answer is pure-LLM
  with no grounding. Context-required evaluators still skip (no contexts
  to score against), but ``answer_relevancy`` is meaningful here.
- ``no_tool_conversational``: greeting / pleasantry. Skip every evaluator —
  hallucination/qa/etc need contexts (which don't exist) and
  ``answer_relevancy`` produces noisy 0.0 scores on "Hi!" → "Hello!".
"""


@dataclass(frozen=True)
class EvaluatorCoverageStats:
    """Per-evaluator outcome for one online-eval batch.

    Captured at scheduling time and folded into ``online_eval_complete`` so
    dashboards can distinguish "scheduled and completed" from "pre-filtered
    as not applicable" without reparsing per-sample skip warnings.
    """

    evaluator_name: str
    eligible: bool
    scheduled: bool
    completed: bool
    not_applicable_reason: str
    response_category: ResponseCategory


class _FactoryCache:
    """Thread-safe cache for evaluator and metric factory instances (FR-021).

    Avoids recreating expensive factory objects on every request while
    correctly handling concurrent access via an asyncio lock.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._eval_model: str | None = None
        self._evaluator_factory: Any = None
        self._metric_factory: Any = None
        self._initialized: bool = False

    async def get_factories(self, model: str | None) -> tuple[Any, Any]:
        """Return (EvaluatorFactory, MetricFactory), creating them if needed.

        Args:
            model: The eval model identifier. When it changes, factories
                are rebuilt.

        Returns:
            Tuple of (EvaluatorFactory, MetricFactory).
        """
        async with self._lock:
            if not self._initialized or model != self._eval_model:
                from retrieval_agent.evaluation.evaluators.factory import EvaluatorFactory
                from retrieval_agent.evaluation.metrics.factory import MetricFactory

                self._evaluator_factory = EvaluatorFactory(model=model)
                self._metric_factory = MetricFactory(model=model)
                self._eval_model = model
                self._initialized = True
            return self._evaluator_factory, self._metric_factory

    def reset(self) -> None:
        """Reset the cache — intended for testing only."""
        self._eval_model = None
        self._evaluator_factory = None
        self._metric_factory = None
        self._initialized = False


_factory_cache = _FactoryCache()


def _reset_factory_cache() -> None:
    """Reset the factory cache — intended for testing only."""
    _factory_cache.reset()


# Tools whose output should never be treated as retrieved context.
# Retrieval tools (domain search, graph search, personal RAG) are NOT listed
# here — their output feeds evaluators like hallucination and faithfulness.
_NON_RETRIEVAL_TOOLS: frozenset[str] = frozenset(
    {
        "date_time",
        "think",
        "summarize",
        "currency_converter",
        "mermaid_chart",
        "analyze_and_plan",
    }
)


def extract_rag_sample(
    query: str,
    answer: str,
    final_state: dict[str, Any],
    span_id: str | None,
) -> RAGSample:
    """Extract a RAGSample from the completed graph state.

    Retrieves contexts from ToolMessages in the message history.
    Structured retrieval output (JSON with ``content`` fields) is preferred.
    For retrieval tools that return plain text (e.g. ``emagine_graph``),
    the raw content is used as a fallback context.  Non-retrieval tool
    output (e.g. ``date_time``, ``think``) is always skipped to avoid
    polluting evaluator inputs.

    The conversational-gate classification is read from
    ``final_state["gate_classification"]`` so the eval scheduler can
    distinguish substantive no-retrieval answers (worth evaluating for
    hallucination via ``answer_relevancy``) from pure greetings (where
    every evaluator either lacks data or produces noise).
    """
    retrieved_contexts: list[str] = []
    messages: list[BaseMessage] = final_state.get("messages", [])
    for msg in messages:
        if isinstance(msg, ToolMessage):
            content = msg.content if isinstance(msg.content, str) else None
            if content:
                parsed = extract_contexts(content)
                if parsed:
                    retrieved_contexts.extend(parsed)
                elif content.strip() and getattr(msg, "name", None) not in _NON_RETRIEVAL_TOOLS:
                    # Plain-text fallback for retrieval tools whose output
                    # is not structured JSON (e.g. graph search results).
                    retrieved_contexts.append(content)

    raw_classification = final_state.get("gate_classification")
    gate_classification: Literal["conversational", "substantive"] | None = (
        raw_classification if raw_classification in ("conversational", "substantive") else None
    )

    return RAGSample(
        question=query,
        answer=answer,
        retrieved_contexts=retrieved_contexts,
        source_span_id=span_id,
        gate_classification=gate_classification,
    )


def _response_category(sample: RAGSample) -> ResponseCategory:
    """Derive the turn's eval category from the sample.

    Three-way classification:

    1. ``tool_using`` — retrieved contexts exist; full eval set applies.
    2. ``no_tool_substantive`` — no contexts AND the gate did not classify
       the turn as conversational. This is the hallucination-risky bucket
       (pure-LLM answer to a real question). ``answer_relevancy`` is
       meaningful here even though context-required evaluators skip.
    3. ``no_tool_conversational`` — no contexts AND gate classified as
       conversational. Skip everything to avoid noisy scores on greetings.

    The fallback when ``gate_classification`` is missing is
    ``no_tool_substantive`` — the riskier-default choice, on the principle
    that we'd rather record an extra eval on a greeting (occasional noise)
    than silently miss hallucination signal on a substantive turn.
    """
    if sample.retrieved_contexts:
        return "tool_using"
    if sample.gate_classification == "conversational":
        return "no_tool_conversational"
    return "no_tool_substantive"


def _filter_eligible_evaluators(
    evaluators: list[Any],
    sample: RAGSample,
    *,
    gate_enabled: bool,
) -> tuple[list[Any], list[EvaluatorCoverageStats]]:
    """Pre-filter evaluators whose ``required_fields`` cannot be satisfied.

    Returns a tuple of ``(scheduled, stats)``.  ``stats`` contains one entry
    per configured evaluator so callers can log coverage.  When
    ``gate_enabled`` is False every evaluator is scheduled and stats carry
    ``scheduled=True`` to match pre-018 behaviour.

    Safe to call with a mixed list of Phoenix evaluator and RAGAS metric
    instances; both expose ``name`` and ``requires_retrieved_contexts()``.
    """
    category = _response_category(sample)
    scheduled: list[Any] = []
    stats: list[EvaluatorCoverageStats] = []

    # Default category set: an evaluator/metric without an
    # ``applies_to_categories`` attribute applies everywhere.
    all_categories: frozenset[ResponseCategory] = frozenset(
        ("tool_using", "no_tool_substantive", "no_tool_conversational")
    )

    for ev in evaluators:
        name = getattr(ev, "name", type(ev).__name__)
        try:
            needs_contexts = bool(ev.requires_retrieved_contexts())
        except Exception:
            # Be conservative: unknown eligibility means we still schedule.
            needs_contexts = False
        applies_to: frozenset[ResponseCategory] = getattr(
            ev, "applies_to_categories", all_categories
        )

        if gate_enabled and needs_contexts and not sample.retrieved_contexts:
            stats.append(
                EvaluatorCoverageStats(
                    evaluator_name=name,
                    eligible=True,
                    scheduled=False,
                    completed=False,
                    not_applicable_reason="no_retrieved_contexts",
                    response_category=category,
                )
            )
            continue

        if gate_enabled and category not in applies_to:
            stats.append(
                EvaluatorCoverageStats(
                    evaluator_name=name,
                    eligible=True,
                    scheduled=False,
                    completed=False,
                    not_applicable_reason=f"not_applicable_to_{category}",
                    response_category=category,
                )
            )
            continue

        scheduled.append(ev)
        stats.append(
            EvaluatorCoverageStats(
                evaluator_name=name,
                eligible=True,
                scheduled=True,
                completed=False,
                not_applicable_reason="",
                response_category=category,
            )
        )

    return scheduled, stats


async def _log_cost_annotation(*, span_id: str, cost_usd: float) -> None:
    """Write a free-form ``cost_usd`` annotation on the request root span.

    Spec 022 follow-up — Phoenix UI's annotation correlation views can
    then plot ``cost_usd`` against eval scores (faithfulness, qa,
    relevance, answer_relevancy) recorded on the same span, giving a
    cost-vs-quality scatter without any additional DB joins.

    The annotation also carries a categorical ``cost_tier`` label so the
    Phoenix annotation distribution chart shows the cheap/normal/
    expensive/very_expensive split alongside score histograms.
    """
    try:
        from retrieval_agent.graph.cost_tracking import classify_cost_tier
        from retrieval_agent.observability.span_annotations import get_phoenix_client

        client = get_phoenix_client()
        if client is None:
            return
        tier = classify_cost_tier(cost_usd)
        await asyncio.to_thread(
            client.spans.add_span_annotation,
            span_id=span_id,
            annotation_name="cost_usd",
            annotator_kind="CODE",
            score=cost_usd,
            label=tier,
            explanation=f"Total request cost in USD ({tier} tier).",
            metadata={"unit": "USD", "tier": tier},
        )
    except Exception as exc:  # noqa: BLE001 — never break online eval
        logger.debug("cost_annotation_failed", error=str(exc), span_id=span_id)


async def run_online_evaluation(
    sample: RAGSample,
    config: OnlineEvalConfig,
    eval_settings: EvalSettings | None = None,
    *,
    total_cost_usd: float | None = None,
) -> None:
    """Run background evaluation on a completed query.

    - Checks sampling via ``random.random() < config.sample_rate``
    - Runs configured evaluators/metrics inside ``suppress_tracing()``
    - Bounds concurrency with ``asyncio.Semaphore(config.concurrency)``
    - Logs results via ``ResultLogger``
    - Never raises; all exceptions caught and logged
    - When ``config.gate_by_required_fields`` is True, pre-filters
      context-required evaluators on no-tool turns

    Args:
        total_cost_usd: Spec 022 follow-up — when supplied, also fires a
            ``cost_usd`` Phoenix span annotation alongside the eval scores.
            Phoenix UI can then correlate cost with eval metrics
            (faithfulness / answer_relevancy / qa) on the same span,
            enabling cost-vs-quality scatter plots.
    """
    try:
        # Sampling gate
        if random.random() >= config.sample_rate:  # noqa: S311
            logger.debug("online_eval_skipped", reason="sampling", span_id=sample.source_span_id)
            return

        settings = eval_settings or get_eval_settings()
        project_name = settings.eval_project_name
        phoenix_evaluators = settings.metrics.phoenix
        ragas_metrics = settings.metrics.ragas

        start = time.perf_counter()
        semaphore = asyncio.Semaphore(config.concurrency)
        response_category = _response_category(sample)
        gate_enabled = bool(config.gate_by_required_fields)

        with suppress_tracing():
            evaluator_factory, metric_factory = await _factory_cache.get_factories(config.model)
            evaluators: list[BasePhoenixEvaluator] = evaluator_factory.create_all(
                cast("list[EvaluatorType]", phoenix_evaluators)
            )
            metrics: list[BaseRagasMetric] = metric_factory.create_all(
                cast("list[MetricType]", ragas_metrics)
            )

            scheduled_evaluators, evaluator_stats = _filter_eligible_evaluators(
                list(evaluators), sample, gate_enabled=gate_enabled
            )
            scheduled_metrics, metric_stats = _filter_eligible_evaluators(
                list(metrics), sample, gate_enabled=gate_enabled
            )
            coverage_stats: list[EvaluatorCoverageStats] = [
                *evaluator_stats,
                *metric_stats,
            ]

            for stat in coverage_stats:
                if not stat.scheduled:
                    logger.info(
                        "online_eval_evaluator_skipped_not_applicable",
                        evaluator_name=stat.evaluator_name,
                        reason=stat.not_applicable_reason,
                        response_category=stat.response_category,
                        span_id=sample.source_span_id,
                    )

            async def _run_evaluator(
                ev: BasePhoenixEvaluator,
            ) -> Result[EvaluationResult, str]:
                async with semaphore:
                    return await ev.evaluate(sample)

            async def _run_metric(
                m: BaseRagasMetric,
            ) -> Result[EvaluationResult, str]:
                async with semaphore:
                    return await m.score(sample)

            scheduled_items: list[Any] = [*scheduled_evaluators, *scheduled_metrics]
            tasks = [_run_evaluator(e) for e in scheduled_evaluators] + [
                _run_metric(m) for m in scheduled_metrics
            ]
            raw_results = await asyncio.gather(*tasks, return_exceptions=True)

        # Collect successful results and fold completion back into coverage stats
        results: list[EvaluationResult] = []
        completed_names: set[str] = set()
        for ev_or_metric, r in zip(scheduled_items, raw_results, strict=False):
            name = getattr(ev_or_metric, "name", type(ev_or_metric).__name__)
            if isinstance(r, Exception):
                logger.warning("online_eval_item_failed", error=str(r), evaluator_name=name)
            elif isinstance(r, Failure):
                logger.warning("online_eval_item_skipped", reason=r.error, evaluator_name=name)
            elif isinstance(r, Success):
                results.append(r.value)
                completed_names.add(name)

        if completed_names:
            coverage_stats = [
                EvaluatorCoverageStats(
                    evaluator_name=stat.evaluator_name,
                    eligible=stat.eligible,
                    scheduled=stat.scheduled,
                    completed=stat.evaluator_name in completed_names,
                    not_applicable_reason=stat.not_applicable_reason,
                    response_category=stat.response_category,
                )
                for stat in coverage_stats
            ]

        # Log annotations to Phoenix (suppress tracing to keep eval spans separate)
        if results:
            from retrieval_agent.evaluation.result_logger import ResultLogger

            result_logger = ResultLogger(project_name=project_name)
            with suppress_tracing():
                await result_logger.log_results_batch(results, concurrency=config.concurrency)

        # Spec 022 follow-up — fire a separate cost_usd annotation alongside
        # the eval scores so Phoenix UI can correlate cost with quality
        # metrics (cost-vs-faithfulness scatter, cost-vs-grounding, etc.).
        # Bypasses EvaluationResult (which constrains score to 0..1) by
        # going to the Phoenix client directly. Defensive: never raises.
        if total_cost_usd is not None and sample.source_span_id:
            with suppress_tracing():
                await _log_cost_annotation(
                    span_id=sample.source_span_id,
                    cost_usd=float(total_cost_usd),
                )

        elapsed_ms = (time.perf_counter() - start) * 1000
        eligible_count = sum(1 for s in coverage_stats if s.eligible)
        scheduled_count = sum(1 for s in coverage_stats if s.scheduled)
        completed_count = sum(1 for s in coverage_stats if s.completed)
        logger.info(
            "online_eval_complete",
            span_id=sample.source_span_id,
            evaluator_count=len(results),  # retained for backward compat
            eligible_count=eligible_count,
            scheduled_count=scheduled_count,
            completed_count=completed_count,
            response_category=response_category,
            retrieved_contexts_count=len(sample.retrieved_contexts),
            gate_enabled=gate_enabled,
            scores={r.evaluator_type: r.score for r in results},
            latency_ms=round(elapsed_ms, 1),
        )

    except Exception as exc:
        logger.error(
            "online_eval_failed",
            span_id=sample.source_span_id,
            error=str(exc),
            exc_info=True,
        )
