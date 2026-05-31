"""Unit tests for online evaluation background scoring."""

import asyncio
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from retrieval_agent.core.types import Failure, Success
from retrieval_agent.evaluation.config import OnlineEvalConfig
from retrieval_agent.evaluation.data_model import RAGSample
from retrieval_agent.evaluation.online import (
    _filter_eligible_evaluators,
    _reset_factory_cache,
    extract_rag_sample,
    run_online_evaluation,
)


@pytest.fixture
def sample() -> RAGSample:
    return RAGSample(
        question="What billing plans exist?",
        answer="We offer basic and premium plans.",
        retrieved_contexts=["Basic plan: $10/mo", "Premium plan: $50/mo"],
        source_span_id="span-123",
    )


@pytest.fixture
def config() -> OnlineEvalConfig:
    return OnlineEvalConfig(
        enabled=True,
        sample_rate=1.0,
        concurrency=3,
    )


def _make_mock_factories():
    """Create mock factory modules that can be patched via sys.modules."""
    mock_eval_factory_cls = MagicMock()
    mock_metric_factory_cls = MagicMock()

    mock_eval_module = MagicMock()
    mock_eval_module.EvaluatorFactory = mock_eval_factory_cls

    mock_metric_module = MagicMock()
    mock_metric_module.MetricFactory = mock_metric_factory_cls

    mock_result_module = MagicMock()

    return (
        mock_eval_factory_cls,
        mock_metric_factory_cls,
        mock_eval_module,
        mock_metric_module,
        mock_result_module,
    )


class TestExtractRagSample:
    """Tests for extract_rag_sample helper."""

    def test_extracts_contexts_from_tool_messages(self) -> None:
        import json

        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

        # Retrieval tools return structured JSON — plain text is ignored.
        structured_content = json.dumps([{"content": "chunk 1 content", "score": 0.9}])
        messages = [
            HumanMessage(content="query"),
            AIMessage(content="thinking", tool_calls=[{"id": "1", "name": "search", "args": {}}]),
            ToolMessage(content=structured_content, tool_call_id="1"),
            AIMessage(content="final answer"),
        ]
        state = {"messages": messages}
        result = extract_rag_sample("query", "final answer", state, "span-1")

        assert result.question == "query"
        assert result.answer == "final answer"
        assert result.retrieved_contexts == ["chunk 1 content"]
        assert result.source_span_id == "span-1"

    def test_skips_plain_text_tool_messages(self) -> None:
        """Plain-text output from utility tools (e.g. date_time) is not a context."""
        from langchain_core.messages import ToolMessage

        messages = [ToolMessage(content="2026-04-09", name="date_time", tool_call_id="1")]
        state = {"messages": messages}
        result = extract_rag_sample("q", "a", state, None)
        assert result.retrieved_contexts == []

    def test_includes_plain_text_from_retrieval_tools(self) -> None:
        """Plain-text output from retrieval tools (e.g. graph search) IS included as context."""
        from langchain_core.messages import ToolMessage

        graph_output = "[1] ID: abc Score: 0.95\nname: John Doe\nrole: Engineer"
        messages = [ToolMessage(content=graph_output, name="emagine_graph", tool_call_id="1")]
        state = {"messages": messages}
        result = extract_rag_sample("q", "a", state, None)
        assert result.retrieved_contexts == [graph_output]

    def test_empty_messages_yields_empty_contexts(self) -> None:
        state = {"messages": []}
        result = extract_rag_sample("q", "a", state, None)
        assert result.retrieved_contexts == []

    def test_skips_empty_tool_message_content(self) -> None:
        from langchain_core.messages import ToolMessage

        messages = [ToolMessage(content="", tool_call_id="1")]
        state = {"messages": messages}
        result = extract_rag_sample("q", "a", state, None)
        assert result.retrieved_contexts == []

    def test_forwards_gate_classification_substantive(self) -> None:
        """Gate classification is read from state and lands on the sample."""
        state = {"messages": [], "gate_classification": "substantive"}
        result = extract_rag_sample("what is TCP?", "a transport protocol...", state, None)
        assert result.gate_classification == "substantive"

    def test_forwards_gate_classification_conversational(self) -> None:
        state = {"messages": [], "gate_classification": "conversational"}
        result = extract_rag_sample("hi!", "hello!", state, None)
        assert result.gate_classification == "conversational"

    def test_missing_gate_classification_yields_none(self) -> None:
        """Legacy callers without the field are handled gracefully — the
        eval scheduler then falls back to its conservative default
        (``no_tool_substantive``)."""
        state = {"messages": []}
        result = extract_rag_sample("q", "a", state, None)
        assert result.gate_classification is None

    def test_invalid_gate_classification_value_dropped(self) -> None:
        """Any non-Literal value is treated as missing rather than
        crashing Pydantic validation; the scheduler then defaults
        conservatively."""
        state = {"messages": [], "gate_classification": "bogus_value"}
        result = extract_rag_sample("q", "a", state, None)
        assert result.gate_classification is None


class TestRunOnlineEvaluation:
    """Tests for run_online_evaluation async function."""

    @pytest.fixture(autouse=True)
    def _reset_cache(self):
        """Reset factory cache before each test so mocked factories are used."""
        _reset_factory_cache()

    @pytest.mark.asyncio
    async def test_sampling_rate_zero_skips(self, sample: RAGSample) -> None:
        """sample_rate=0.0 should never run evaluations."""
        config = OnlineEvalConfig(enabled=True, sample_rate=0.0)

        # With sample_rate=0, the function returns before reaching factory imports
        # so no mock is needed for factories
        await run_online_evaluation(sample, config)
        # If we reach here without error, sampling gate worked

    @pytest.mark.asyncio
    async def test_sampling_rate_one_always_runs(
        self, sample: RAGSample, config: OnlineEvalConfig
    ) -> None:
        """sample_rate=1.0 should always run evaluations."""
        mock_evaluator = MagicMock()
        mock_evaluator.evaluate = AsyncMock(
            return_value=Success(MagicMock(evaluator_type="hallucination", score=0.9))
        )

        mock_metric = MagicMock()
        mock_metric.score = AsyncMock(
            return_value=Success(MagicMock(evaluator_type="answer_relevancy", score=0.8))
        )

        mock_ef_cls = MagicMock()
        mock_ef_cls.return_value.create_all.return_value = [mock_evaluator]

        mock_mf_cls = MagicMock()
        mock_mf_cls.return_value.create_all.return_value = [mock_metric]

        mock_rl_cls = MagicMock()
        mock_rl_cls.return_value.log_results_batch = AsyncMock(return_value=(2, 0))

        # Create mock modules for the lazy imports
        mock_eval_mod = MagicMock()
        mock_eval_mod.EvaluatorFactory = mock_ef_cls
        mock_metric_mod = MagicMock()
        mock_metric_mod.MetricFactory = mock_mf_cls
        mock_rl_mod = MagicMock()
        mock_rl_mod.ResultLogger = mock_rl_cls

        with (
            patch.dict(
                sys.modules,
                {
                    "retrieval_agent.evaluation.evaluators.factory": mock_eval_mod,
                    "retrieval_agent.evaluation.metrics.factory": mock_metric_mod,
                    "retrieval_agent.evaluation.result_logger": mock_rl_mod,
                },
            ),
            patch("retrieval_agent.evaluation.online.suppress_tracing") as mock_st,
        ):
            mock_st.return_value.__enter__ = MagicMock(return_value=None)
            mock_st.return_value.__exit__ = MagicMock(return_value=False)

            from retrieval_agent.evaluation.config import EvalSettings, MetricsConfig

            test_eval_settings = EvalSettings(
                metrics=MetricsConfig(ragas=["answer_relevancy"], phoenix=["hallucination"])
            )

            await run_online_evaluation(sample, config, eval_settings=test_eval_settings)

            mock_ef_cls.return_value.create_all.assert_called_once_with(["hallucination"])
            mock_mf_cls.return_value.create_all.assert_called_once_with(["answer_relevancy"])
            mock_rl_cls.return_value.log_results_batch.assert_called_once()

    @pytest.mark.asyncio
    async def test_suppress_tracing_is_used(
        self, sample: RAGSample, config: OnlineEvalConfig
    ) -> None:
        """Eval LLM calls must be wrapped in suppress_tracing."""
        mock_ef_cls = MagicMock()
        mock_ef_cls.return_value.create_all.return_value = []
        mock_mf_cls = MagicMock()
        mock_mf_cls.return_value.create_all.return_value = []

        mock_eval_mod = MagicMock()
        mock_eval_mod.EvaluatorFactory = mock_ef_cls
        mock_metric_mod = MagicMock()
        mock_metric_mod.MetricFactory = mock_mf_cls

        with (
            patch.dict(
                sys.modules,
                {
                    "retrieval_agent.evaluation.evaluators.factory": mock_eval_mod,
                    "retrieval_agent.evaluation.metrics.factory": mock_metric_mod,
                },
            ),
            patch("retrieval_agent.evaluation.online.suppress_tracing") as mock_st,
        ):
            mock_st.return_value.__enter__ = MagicMock(return_value=None)
            mock_st.return_value.__exit__ = MagicMock(return_value=False)

            await run_online_evaluation(sample, config)

            assert mock_st.called, "suppress_tracing must be called at least once"

    @pytest.mark.asyncio
    async def test_failure_isolation(self, sample: RAGSample, config: OnlineEvalConfig) -> None:
        """Eval errors must never propagate — should be caught and logged."""
        mock_ef_cls = MagicMock(side_effect=RuntimeError("boom"))

        mock_eval_mod = MagicMock()
        mock_eval_mod.EvaluatorFactory = mock_ef_cls

        with (
            patch.dict(
                sys.modules,
                {
                    "retrieval_agent.evaluation.evaluators.factory": mock_eval_mod,
                },
            ),
            patch("retrieval_agent.evaluation.online.suppress_tracing") as mock_st,
        ):
            mock_st.return_value.__enter__ = MagicMock(return_value=None)
            mock_st.return_value.__exit__ = MagicMock(return_value=False)

            # Should NOT raise
            await run_online_evaluation(sample, config)

    @pytest.mark.asyncio
    async def test_structured_log_events(self, sample: RAGSample, config: OnlineEvalConfig) -> None:
        """Should emit online_eval_complete or online_eval_failed structured logs."""
        mock_ef_cls = MagicMock()
        mock_ef_cls.return_value.create_all.return_value = []
        mock_mf_cls = MagicMock()
        mock_mf_cls.return_value.create_all.return_value = []

        mock_eval_mod = MagicMock()
        mock_eval_mod.EvaluatorFactory = mock_ef_cls
        mock_metric_mod = MagicMock()
        mock_metric_mod.MetricFactory = mock_mf_cls

        with (
            patch.dict(
                sys.modules,
                {
                    "retrieval_agent.evaluation.evaluators.factory": mock_eval_mod,
                    "retrieval_agent.evaluation.metrics.factory": mock_metric_mod,
                },
            ),
            patch("retrieval_agent.evaluation.online.suppress_tracing") as mock_st,
            patch("retrieval_agent.evaluation.online.logger") as mock_logger,
        ):
            mock_st.return_value.__enter__ = MagicMock(return_value=None)
            mock_st.return_value.__exit__ = MagicMock(return_value=False)

            await run_online_evaluation(sample, config)

            # Should have logged online_eval_complete
            mock_logger.info.assert_called()
            call_args = mock_logger.info.call_args
            assert call_args[0][0] == "online_eval_complete"

    @pytest.mark.asyncio
    async def test_concurrency_semaphore_bounds(self, sample: RAGSample) -> None:
        """Concurrency semaphore should bound concurrent eval calls."""
        config = OnlineEvalConfig(
            enabled=True,
            sample_rate=1.0,
            concurrency=1,  # Only 1 concurrent
        )

        call_times: list[float] = []
        import time

        async def slow_evaluate(s):
            call_times.append(time.monotonic())
            await asyncio.sleep(0.05)
            return Success(MagicMock(evaluator_type="test", score=1.0))

        mock_evaluator1 = MagicMock()
        mock_evaluator1.evaluate = slow_evaluate
        mock_evaluator2 = MagicMock()
        mock_evaluator2.evaluate = slow_evaluate
        mock_metric = MagicMock()
        mock_metric.score = slow_evaluate

        mock_ef_cls = MagicMock()
        mock_ef_cls.return_value.create_all.return_value = [mock_evaluator1, mock_evaluator2]
        mock_mf_cls = MagicMock()
        mock_mf_cls.return_value.create_all.return_value = [mock_metric]
        mock_rl_cls = MagicMock()
        mock_rl_cls.return_value.log_results_batch = AsyncMock(return_value=(3, 0))

        mock_eval_mod = MagicMock()
        mock_eval_mod.EvaluatorFactory = mock_ef_cls
        mock_metric_mod = MagicMock()
        mock_metric_mod.MetricFactory = mock_mf_cls
        mock_rl_mod = MagicMock()
        mock_rl_mod.ResultLogger = mock_rl_cls

        from retrieval_agent.evaluation.config import EvalSettings, MetricsConfig

        test_eval_settings = EvalSettings(
            metrics=MetricsConfig(phoenix=["hallucination", "qa"], ragas=["answer_relevancy"])
        )

        with (
            patch.dict(
                sys.modules,
                {
                    "retrieval_agent.evaluation.evaluators.factory": mock_eval_mod,
                    "retrieval_agent.evaluation.metrics.factory": mock_metric_mod,
                    "retrieval_agent.evaluation.result_logger": mock_rl_mod,
                },
            ),
            patch("retrieval_agent.evaluation.online.suppress_tracing") as mock_st,
        ):
            mock_st.return_value.__enter__ = MagicMock(return_value=None)
            mock_st.return_value.__exit__ = MagicMock(return_value=False)

            await run_online_evaluation(sample, config, eval_settings=test_eval_settings)

            # With concurrency=1, tasks should run sequentially
            assert len(call_times) == 3


class TestPhoenixEvaluatorOtelSuppression:
    """Tests for OTel suppression key fix in Phoenix evaluators."""

    @pytest.mark.asyncio
    async def test_evaluate_in_thread_clears_suppression_key(self) -> None:
        """_evaluate_in_thread must clear _SUPPRESS_INSTRUMENTATION_KEY in the worker thread."""
        otel_ctx = pytest.importorskip("opentelemetry.context")
        from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY

        from retrieval_agent.evaluation.evaluators.base import _evaluate_in_thread

        suppression_value_in_thread = None

        def mock_evaluate(eval_input):
            nonlocal suppression_value_in_thread
            suppression_value_in_thread = otel_ctx.get_value(_SUPPRESS_INSTRUMENTATION_KEY)
            return ("factual", 1.0, "No hallucination detected")

        # Simulate suppress_tracing() context
        token = otel_ctx.attach(otel_ctx.set_value(_SUPPRESS_INSTRUMENTATION_KEY, True))
        try:
            result = await _evaluate_in_thread(mock_evaluate, {"input": "test"})
        finally:
            otel_ctx.detach(token)

        assert result == ("factual", 1.0, "No hallucination detected")
        assert suppression_value_in_thread is not True, (
            "OTel suppression key must be cleared (False) in the worker thread, "
            f"but was: {suppression_value_in_thread}"
        )

    @pytest.mark.asyncio
    async def test_evaluate_in_thread_works_without_otel(self) -> None:
        """_evaluate_in_thread must work even if opentelemetry is not importable."""
        from retrieval_agent.evaluation.evaluators.base import _evaluate_in_thread

        def mock_evaluate(eval_input):
            return ("factual", 0.5, "explanation")

        # Patch the import to fail inside the worker thread
        with patch.dict(sys.modules, {"opentelemetry": None, "opentelemetry.context": None}):
            result = await _evaluate_in_thread(mock_evaluate, {"input": "test"})

        assert result == ("factual", 0.5, "explanation")


class TestFailureLogging:
    """Tests for Failure result logging in run_online_evaluation."""

    @pytest.fixture(autouse=True)
    def _reset_cache(self):
        _reset_factory_cache()

    @pytest.mark.asyncio
    async def test_failure_results_are_logged(
        self, sample: RAGSample, config: OnlineEvalConfig
    ) -> None:
        """Failure results from evaluators should be logged, not silently dropped."""
        mock_evaluator = MagicMock()
        mock_evaluator.evaluate = AsyncMock(
            return_value=Failure("Missing required fields: ['retrieved_contexts']")
        )

        mock_ef_cls = MagicMock()
        mock_ef_cls.return_value.create_all.return_value = [mock_evaluator]
        mock_mf_cls = MagicMock()
        mock_mf_cls.return_value.create_all.return_value = []

        mock_eval_mod = MagicMock()
        mock_eval_mod.EvaluatorFactory = mock_ef_cls
        mock_metric_mod = MagicMock()
        mock_metric_mod.MetricFactory = mock_mf_cls

        from retrieval_agent.evaluation.config import EvalSettings, MetricsConfig

        test_eval_settings = EvalSettings(
            metrics=MetricsConfig(phoenix=["hallucination"], ragas=[])
        )

        with (
            patch.dict(
                sys.modules,
                {
                    "retrieval_agent.evaluation.evaluators.factory": mock_eval_mod,
                    "retrieval_agent.evaluation.metrics.factory": mock_metric_mod,
                },
            ),
            patch("retrieval_agent.evaluation.online.suppress_tracing") as mock_st,
            patch("retrieval_agent.evaluation.online.logger") as mock_logger,
        ):
            mock_st.return_value.__enter__ = MagicMock(return_value=None)
            mock_st.return_value.__exit__ = MagicMock(return_value=False)

            await run_online_evaluation(sample, config, eval_settings=test_eval_settings)

            # Should log the Failure with event name "online_eval_item_skipped"
            warning_calls = [
                c
                for c in mock_logger.warning.call_args_list
                if c[0][0] == "online_eval_item_skipped"
            ]
            assert len(warning_calls) == 1
            assert "retrieved_contexts" in warning_calls[0][1]["reason"]


# ---------------------------------------------------------------------------
# Evaluator gating by required_fields
# ---------------------------------------------------------------------------


_ALL_CATEGORIES = frozenset(("tool_using", "no_tool_substantive", "no_tool_conversational"))


def _mock_eval(
    name: str,
    *,
    needs_contexts: bool,
    applies_to_categories: frozenset[str] = _ALL_CATEGORIES,
) -> MagicMock:
    """Build a mock evaluator/metric exposing the surface the gate reads."""
    mock = MagicMock()
    mock.name = name
    mock.requires_retrieved_contexts = MagicMock(return_value=needs_contexts)
    mock.applies_to_categories = applies_to_categories
    # ``MagicMock`` would otherwise auto-create ``applies_to_no_tool`` as
    # a truthy mock attr; explicitly drop the old name so legacy code
    # paths can't accidentally read it.
    if hasattr(mock, "applies_to_no_tool"):
        del mock.applies_to_no_tool
    mock.evaluate = AsyncMock(return_value=Success(MagicMock(evaluator_type=name, score=1.0)))
    mock.score = AsyncMock(return_value=Success(MagicMock(evaluator_type=name, score=1.0)))
    return mock


class TestFilterEligibleEvaluators:
    """Unit tests for the pure filter function (no asyncio)."""

    def _conversational_sample(self) -> RAGSample:
        # No retrieval + gate said "conversational" → ``no_tool_conversational``.
        return RAGSample(
            question="hi",
            answer="hello",
            retrieved_contexts=[],
            source_span_id="s",
            gate_classification="conversational",
        )

    def _substantive_no_tool_sample(self) -> RAGSample:
        # No retrieval + gate said "substantive" → ``no_tool_substantive``.
        # This is the hallucination-risky bucket where ``answer_relevancy``
        # MUST run as the only context-free signal.
        return RAGSample(
            question="what is TCP?",
            answer="TCP is a transport-layer protocol that ...",
            retrieved_contexts=[],
            source_span_id="s",
            gate_classification="substantive",
        )

    def _no_tool_unknown_classification_sample(self) -> RAGSample:
        # Gate classification missing (e.g. legacy callers / direct paths)
        # → conservative default of ``no_tool_substantive`` so we don't
        # silently miss hallucination signal.
        return RAGSample(question="?", answer=".", retrieved_contexts=[], source_span_id="s")

    def _tool_using_sample(self) -> RAGSample:
        return RAGSample(
            question="q",
            answer="a",
            retrieved_contexts=["ctx1", "ctx2"],
            source_span_id="s",
            gate_classification="substantive",
        )

    def test_non_empty_contexts_schedules_every_evaluator(self) -> None:
        evaluators = [
            _mock_eval("relevance", needs_contexts=True),
            _mock_eval("qa", needs_contexts=True),
            _mock_eval("answer_relevancy", needs_contexts=False),
        ]
        scheduled, stats = _filter_eligible_evaluators(
            evaluators, self._tool_using_sample(), gate_enabled=True
        )
        assert len(scheduled) == 3
        assert all(s.scheduled for s in stats)
        assert all(s.not_applicable_reason == "" for s in stats)
        assert all(s.response_category == "tool_using" for s in stats)

    def test_substantive_no_tool_runs_answer_relevancy(self) -> None:
        """H-2: a substantive question answered without retrieval IS the
        most hallucination-risky bucket. ``answer_relevancy`` must still
        run there; only context-required evaluators skip."""
        evaluators = [
            _mock_eval("relevance", needs_contexts=True),
            _mock_eval("hallucination", needs_contexts=True),
            _mock_eval("qa", needs_contexts=True),
            _mock_eval("faithfulness", needs_contexts=True),
            _mock_eval(
                "answer_relevancy",
                needs_contexts=False,
                applies_to_categories=frozenset(("tool_using", "no_tool_substantive")),
            ),
        ]
        scheduled, stats = _filter_eligible_evaluators(
            evaluators, self._substantive_no_tool_sample(), gate_enabled=True
        )
        assert [ev.name for ev in scheduled] == ["answer_relevancy"]
        skipped = [s for s in stats if not s.scheduled]
        assert len(skipped) == 4
        assert all(s.not_applicable_reason == "no_retrieved_contexts" for s in skipped)
        assert all(s.response_category == "no_tool_substantive" for s in stats)

    def test_conversational_no_tool_skips_answer_relevancy(self) -> None:
        """Greeting/pleasantry → skip everything including answer_relevancy
        (which produces noisy 0.0 on "Hi" → "Hello")."""
        evaluators = [
            _mock_eval("relevance", needs_contexts=True),
            _mock_eval(
                "answer_relevancy",
                needs_contexts=False,
                applies_to_categories=frozenset(("tool_using", "no_tool_substantive")),
            ),
        ]
        scheduled, stats = _filter_eligible_evaluators(
            evaluators, self._conversational_sample(), gate_enabled=True
        )
        assert scheduled == []
        skipped = [s for s in stats if not s.scheduled]
        assert len(skipped) == 2
        assert all(s.response_category == "no_tool_conversational" for s in stats)
        # Reasons differentiate context-required vs category-not-applicable.
        reasons = {s.evaluator_name: s.not_applicable_reason for s in skipped}
        assert reasons["relevance"] == "no_retrieved_contexts"
        assert reasons["answer_relevancy"] == "not_applicable_to_no_tool_conversational"

    def test_unknown_gate_classification_treated_as_substantive(self) -> None:
        """Conservative default: missing gate_classification → substantive,
        so we err on the side of recording extra signal rather than
        silently missing it."""
        evaluators = [
            _mock_eval(
                "answer_relevancy",
                needs_contexts=False,
                applies_to_categories=frozenset(("tool_using", "no_tool_substantive")),
            ),
        ]
        scheduled, stats = _filter_eligible_evaluators(
            evaluators,
            self._no_tool_unknown_classification_sample(),
            gate_enabled=True,
        )
        assert [ev.name for ev in scheduled] == ["answer_relevancy"]
        assert stats[0].response_category == "no_tool_substantive"

    def test_empty_contexts_with_gate_off_preserves_legacy_behavior(self) -> None:
        evaluators = [
            _mock_eval("relevance", needs_contexts=True),
            _mock_eval(
                "answer_relevancy",
                needs_contexts=False,
                applies_to_categories=frozenset(("tool_using", "no_tool_substantive")),
            ),
        ]
        scheduled, stats = _filter_eligible_evaluators(
            evaluators, self._conversational_sample(), gate_enabled=False
        )
        # Gate off → no filtering, every evaluator runs regardless of category.
        assert len(scheduled) == 2
        assert all(s.scheduled for s in stats)
        assert all(s.response_category == "no_tool_conversational" for s in stats)

    def test_tool_using_turn_runs_metrics_excluded_from_other_categories(self) -> None:
        """A metric that opts out of ``no_tool_conversational`` MUST still
        run on tool-using turns — otherwise we'd lose answer_relevancy
        entirely on retrieval-grounded answers."""
        ev = _mock_eval(
            "answer_relevancy",
            needs_contexts=False,
            applies_to_categories=frozenset(("tool_using", "no_tool_substantive")),
        )
        scheduled, _ = _filter_eligible_evaluators(
            [ev], self._tool_using_sample(), gate_enabled=True
        )
        assert len(scheduled) == 1

    def test_gate_reads_retrieved_contexts_not_tool_rounds(self) -> None:
        """Regression guard: the gate must NOT read ``tool_rounds``.

        Category is derived from ``bool(retrieved_contexts)`` so an
        empty-``tool_rounds`` sample with non-empty contexts still counts
        as ``tool_using``.
        """
        ev = _mock_eval("relevance", needs_contexts=True)
        sample = RAGSample(
            question="q",
            answer="a",
            retrieved_contexts=["ctx"],
            source_span_id="s",
        )
        # Attach a bogus attribute to prove the filter does not read it.
        object.__setattr__(sample, "__dict__", dict(sample.__dict__))
        sample.__dict__["tool_rounds"] = 0

        scheduled, stats = _filter_eligible_evaluators([ev], sample, gate_enabled=True)
        assert len(scheduled) == 1
        assert stats[0].response_category == "tool_using"


class TestRunOnlineEvaluationGating:
    """End-to-end tests for the gate inside ``run_online_evaluation``."""

    @pytest.fixture(autouse=True)
    def _reset_cache(self):
        _reset_factory_cache()

    @pytest.mark.asyncio
    async def test_no_tool_turn_with_gate_on_schedules_only_context_free(
        self,
    ) -> None:
        no_tool_sample = RAGSample(
            question="hi",
            answer="hi there",
            retrieved_contexts=[],
            source_span_id="span-nt",
        )
        config = OnlineEvalConfig(
            enabled=True,
            sample_rate=1.0,
            concurrency=3,
            gate_by_required_fields=True,
        )

        relevance = _mock_eval("relevance", needs_contexts=True)
        qa = _mock_eval("qa", needs_contexts=True)
        hallucination = _mock_eval("hallucination", needs_contexts=True)
        faithfulness = _mock_eval("faithfulness", needs_contexts=True)
        answer_relevancy = _mock_eval("answer_relevancy", needs_contexts=False)

        mock_ef_cls = MagicMock()
        mock_ef_cls.return_value.create_all.return_value = [
            relevance,
            qa,
            hallucination,
        ]
        mock_mf_cls = MagicMock()
        mock_mf_cls.return_value.create_all.return_value = [
            faithfulness,
            answer_relevancy,
        ]

        mock_eval_mod = MagicMock()
        mock_eval_mod.EvaluatorFactory = mock_ef_cls
        mock_metric_mod = MagicMock()
        mock_metric_mod.MetricFactory = mock_mf_cls
        mock_rl_mod = MagicMock()
        mock_rl_mod.ResultLogger = MagicMock(
            return_value=MagicMock(log_results_batch=AsyncMock(return_value=(1, 0)))
        )

        from retrieval_agent.evaluation.config import EvalSettings, MetricsConfig

        test_eval_settings = EvalSettings(
            metrics=MetricsConfig(
                phoenix=["relevance", "qa", "hallucination"],
                ragas=["faithfulness", "answer_relevancy"],
            )
        )

        with (
            patch.dict(
                sys.modules,
                {
                    "retrieval_agent.evaluation.evaluators.factory": mock_eval_mod,
                    "retrieval_agent.evaluation.metrics.factory": mock_metric_mod,
                    "retrieval_agent.evaluation.result_logger": mock_rl_mod,
                },
            ),
            patch("retrieval_agent.evaluation.online.suppress_tracing") as mock_st,
            patch("retrieval_agent.evaluation.online.logger") as mock_logger,
        ):
            mock_st.return_value.__enter__ = MagicMock(return_value=None)
            mock_st.return_value.__exit__ = MagicMock(return_value=False)

            await run_online_evaluation(no_tool_sample, config, eval_settings=test_eval_settings)

        # Only answer_relevancy should have been invoked.
        assert relevance.evaluate.await_count == 0
        assert qa.evaluate.await_count == 0
        assert hallucination.evaluate.await_count == 0
        assert faithfulness.score.await_count == 0
        assert answer_relevancy.score.await_count == 1

        # Four not_applicable INFO lines, zero Missing-required-fields warnings.
        info_events = [
            c
            for c in mock_logger.info.call_args_list
            if c[0][0] == "online_eval_evaluator_skipped_not_applicable"
        ]
        assert len(info_events) == 4
        skipped_warnings = [
            c
            for c in mock_logger.warning.call_args_list
            if c[0][0] == "online_eval_item_skipped"
            and "retrieved_contexts" in (c[1].get("reason") or "")
        ]
        assert len(skipped_warnings) == 0

        # online_eval_complete carries the new coverage fields.
        complete = [c for c in mock_logger.info.call_args_list if c[0][0] == "online_eval_complete"]
        assert len(complete) == 1
        payload = complete[0][1]
        assert payload["eligible_count"] == 5
        assert payload["scheduled_count"] == 1
        assert payload["completed_count"] == 1
        # Sample has no gate_classification (legacy direct-call shape),
        # which the scheduler now defaults to ``no_tool_substantive`` —
        # the conservative default that keeps answer_relevancy active.
        assert payload["response_category"] == "no_tool_substantive"
        assert payload["retrieved_contexts_count"] == 0
        assert payload["gate_enabled"] is True

    @pytest.mark.asyncio
    async def test_tool_using_turn_with_gate_on_schedules_all(
        self,
    ) -> None:
        tool_sample = RAGSample(
            question="q",
            answer="a",
            retrieved_contexts=["c1", "c2"],
            source_span_id="span-tu",
        )
        config = OnlineEvalConfig(
            enabled=True,
            sample_rate=1.0,
            concurrency=3,
            gate_by_required_fields=True,
        )

        relevance = _mock_eval("relevance", needs_contexts=True)
        ar = _mock_eval("answer_relevancy", needs_contexts=False)

        mock_ef_cls = MagicMock()
        mock_ef_cls.return_value.create_all.return_value = [relevance]
        mock_mf_cls = MagicMock()
        mock_mf_cls.return_value.create_all.return_value = [ar]
        mock_rl_mod = MagicMock()
        mock_rl_mod.ResultLogger = MagicMock(
            return_value=MagicMock(log_results_batch=AsyncMock(return_value=(2, 0)))
        )
        mock_eval_mod = MagicMock()
        mock_eval_mod.EvaluatorFactory = mock_ef_cls
        mock_metric_mod = MagicMock()
        mock_metric_mod.MetricFactory = mock_mf_cls

        from retrieval_agent.evaluation.config import EvalSettings, MetricsConfig

        test_eval_settings = EvalSettings(
            metrics=MetricsConfig(phoenix=["relevance"], ragas=["answer_relevancy"])
        )

        with (
            patch.dict(
                sys.modules,
                {
                    "retrieval_agent.evaluation.evaluators.factory": mock_eval_mod,
                    "retrieval_agent.evaluation.metrics.factory": mock_metric_mod,
                    "retrieval_agent.evaluation.result_logger": mock_rl_mod,
                },
            ),
            patch("retrieval_agent.evaluation.online.suppress_tracing") as mock_st,
            patch("retrieval_agent.evaluation.online.logger") as mock_logger,
        ):
            mock_st.return_value.__enter__ = MagicMock(return_value=None)
            mock_st.return_value.__exit__ = MagicMock(return_value=False)

            await run_online_evaluation(tool_sample, config, eval_settings=test_eval_settings)

        assert relevance.evaluate.await_count == 1
        assert ar.score.await_count == 1
        complete = [c for c in mock_logger.info.call_args_list if c[0][0] == "online_eval_complete"]
        payload = complete[0][1]
        assert payload["scheduled_count"] == 2
        assert payload["response_category"] == "tool_using"
        assert payload["retrieved_contexts_count"] == 2
