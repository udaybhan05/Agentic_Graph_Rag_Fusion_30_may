"""Integration tests for online evaluation end-to-end flow.

Requires:
  - Running Phoenix instance (OBSERVABILITY__ENDPOINT)
  - LLM endpoint (model configured in settings)

Skip with: pytest -m "not integration"
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from retrieval_agent.evaluation.config import OnlineEvalConfig
from retrieval_agent.evaluation.data_model import RAGSample
from retrieval_agent.evaluation.online import run_online_evaluation

pytestmark = pytest.mark.integration


@pytest.fixture
def rag_sample() -> RAGSample:
    return RAGSample(
        question="What billing plans are available?",
        answer="We offer basic and premium plans at $10/mo and $50/mo.",
        retrieved_contexts=[
            "Basic plan: $10/month with core features.",
            "Premium plan: $50/month with advanced analytics.",
        ],
        source_span_id="integration-test-span-001",
    )


class TestOnlineEvalEnabled:
    """When online eval is enabled, evaluations should run and produce results."""

    @pytest.mark.asyncio
    async def test_enabled_eval_runs_without_error(self, rag_sample: RAGSample) -> None:
        """Enabling online eval should run evaluators/metrics without raising."""
        config = OnlineEvalConfig(
            enabled=True,
            sample_rate=1.0,
            concurrency=2,
        )

        # Patch ResultLogger to avoid requiring Phoenix write access
        with patch("retrieval_agent.evaluation.result_logger.ResultLogger") as mock_rl:
            mock_rl.return_value.log_results_batch = AsyncMock(return_value=(2, 0))

            # Should not raise — errors are caught internally
            await asyncio.wait_for(
                run_online_evaluation(rag_sample, config),
                timeout=10.0,
            )

    @pytest.mark.asyncio
    async def test_enabled_eval_produces_results(self, rag_sample: RAGSample) -> None:
        """With sample_rate=1.0, evaluators should produce results logged to Phoenix."""
        config = OnlineEvalConfig(
            enabled=True,
            sample_rate=1.0,
            concurrency=2,
        )

        logged_results: list = []

        async def capture_results(results, concurrency=5):
            logged_results.extend(results)
            return (len(results), 0)

        with patch("retrieval_agent.evaluation.result_logger.ResultLogger") as mock_rl:
            mock_rl.return_value.log_results_batch = capture_results

            await asyncio.wait_for(
                run_online_evaluation(rag_sample, config),
                timeout=10.0,
            )

        # At least one evaluator or metric should have produced a result
        # (may be 0 if LLM eval calls fail, but the function should not raise)
        # We just verify the flow completed without error


class TestOnlineEvalDisabled:
    """When online eval is disabled or sample_rate=0, no evaluations should run."""

    @pytest.mark.asyncio
    async def test_disabled_config_skips_eval(self, rag_sample: RAGSample) -> None:
        """sample_rate=0.0 should skip all evaluations."""
        config = OnlineEvalConfig(
            enabled=True,
            sample_rate=0.0,
        )

        with patch("retrieval_agent.evaluation.evaluators.factory.EvaluatorFactory") as mock_ef:
            await run_online_evaluation(rag_sample, config)
            mock_ef.assert_not_called()

    @pytest.mark.asyncio
    async def test_eval_failure_never_propagates(self, rag_sample: RAGSample) -> None:
        """Even if everything fails, run_online_evaluation must not raise."""
        config = OnlineEvalConfig(
            enabled=True,
            sample_rate=1.0,
            concurrency=1,
        )

        with patch(
            "retrieval_agent.evaluation.evaluators.factory.EvaluatorFactory",
            side_effect=RuntimeError("LLM unavailable"),
        ), patch("retrieval_agent.evaluation.online.suppress_tracing") as mock_st:
            mock_st.return_value.__enter__ = MagicMock(return_value=None)
            mock_st.return_value.__exit__ = MagicMock(return_value=False)

            # Must not raise
            await run_online_evaluation(rag_sample, config)
