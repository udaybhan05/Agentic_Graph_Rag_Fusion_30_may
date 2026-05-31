"""Unit tests for eval_full workflow orchestration and evaluation metrics."""

import asyncio
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

ragas = pytest.importorskip("ragas", reason="requires 'evaluation' extras (ragas)")


@pytest.fixture(autouse=True)
def _scripts_on_path():
    """Ensure scripts/ is on sys.path for eval_full imports."""
    scripts_dir = str(Path(__file__).parent.parent.parent / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    return
    # Don't remove - other tests may depend on it within the session


class TestWorkflowSteps:
    """Tests for workflow step definitions."""

    def test_all_steps_have_required_fields(self) -> None:
        """Test all workflow steps have required fields."""
        from eval_full import WORKFLOW_STEPS

        for step in WORKFLOW_STEPS:
            assert step.name, "Step must have a name"
            assert step.description, "Step must have a description"
            assert step.script, "Step must have a script"
            assert step.exit_code_base > 0, "Step must have non-zero exit code base"
            assert step.skip_flag, "Step must have a skip flag"

    def test_exit_codes_are_unique(self) -> None:
        """Test each step has a unique exit code base."""
        from eval_full import WORKFLOW_STEPS

        exit_codes = [step.exit_code_base for step in WORKFLOW_STEPS]
        assert len(exit_codes) == len(set(exit_codes)), "Exit codes must be unique"


class TestRunStep:
    """Tests for run_step function."""

    def test_dry_run_returns_command(self) -> None:
        """Test dry run returns the command that would be executed."""
        from eval_full import WorkflowStep, run_step

        step = WorkflowStep(
            name="Test Step",
            description="Test",
            script="scripts/test.py",
            args=["--arg1", "value"],
            exit_code_base=10,
            skip_flag="skip_test",
        )

        success, message = run_step(step, dry_run=True)

        assert success is True
        assert "Would run:" in message
        assert "scripts/test.py" in message
        assert "--arg1" in message

    @patch("subprocess.run")
    def test_successful_step_returns_true(self, mock_run: MagicMock) -> None:
        """Test successful step execution returns True."""
        from eval_full import WorkflowStep, run_step

        mock_run.return_value = MagicMock(returncode=0, stdout="Success", stderr="")

        step = WorkflowStep(
            name="Test",
            description="Test",
            script="scripts/test.py",
            args=[],
            exit_code_base=10,
            skip_flag="skip_test",
        )

        # Use stream_output=False to test the subprocess.run path
        success, message = run_step(step, stream_output=False)

        assert success is True
        assert "Completed successfully" in message

    @patch("subprocess.run")
    def test_failed_step_returns_false(self, mock_run: MagicMock) -> None:
        """Test failed step execution returns False with error."""
        from eval_full import WorkflowStep, run_step

        mock_run.return_value = MagicMock(returncode=1, stdout="", stderr="Error message")

        step = WorkflowStep(
            name="Test",
            description="Test",
            script="scripts/test.py",
            args=[],
            exit_code_base=10,
            skip_flag="skip_test",
        )

        # Use stream_output=False to test the subprocess.run path
        success, message = run_step(step, stream_output=False)

        assert success is False
        assert "Failed:" in message
        assert "Error message" in message

    @patch("subprocess.run")
    def test_timeout_returns_false(self, mock_run: MagicMock) -> None:
        """Test timeout returns False."""
        from eval_full import WorkflowStep, run_step

        mock_run.side_effect = subprocess.TimeoutExpired("cmd", 600)

        step = WorkflowStep(
            name="Test",
            description="Test",
            script="scripts/test.py",
            args=[],
            exit_code_base=10,
            skip_flag="skip_test",
        )

        # Use stream_output=False to test the subprocess.run path
        success, message = run_step(step, stream_output=False)

        assert success is False
        assert "Timeout" in message


class TestHelperFunctions:
    """Tests for helper functions."""

    @patch.dict("os.environ", {"COMPARISON_MODELS": "model1,model2"})
    def test_get_default_models_from_env(self) -> None:
        """Test models are read from environment."""
        from eval_full import get_default_models

        result = get_default_models()
        assert result == "model1,model2"

    @patch.dict("os.environ", {}, clear=True)
    def test_get_default_models_fallback(self) -> None:
        """Test fallback models when env not set."""
        # Need to reload module to pick up cleared env
        import importlib

        import eval_full

        importlib.reload(eval_full)

        result = eval_full.get_default_models()
        assert "gemini" in result or "gpt" in result or "claude" in result

    def test_get_dataset_name_format(self) -> None:
        """Test dataset name includes date."""
        from eval_full import get_dataset_name

        result = get_dataset_name()
        assert result.startswith("gold-dataset-")
        # Format: gold-dataset-YYYY-MM-DD
        assert len(result) == len("gold-dataset-2026-02-13")


class TestModelAvailabilityCheck:
    """Tests for check_model_availability function."""

    def _import_function(self):
        """Import check_model_availability from run_model_comparison script."""
        from run_model_comparison import check_model_availability

        return check_model_availability

    @patch.dict("os.environ", {"GOOGLE_CLOUD_PROJECT": "test-project"}, clear=True)
    def test_vertex_ai_available(self) -> None:
        """Test Vertex AI model available when GCP project is set."""
        check = self._import_function()
        available, skipped = check(["vertex_ai/gemini-2.5-flash"])
        assert available == ["vertex_ai/gemini-2.5-flash"]
        assert skipped == []

    @patch.dict("os.environ", {}, clear=True)
    def test_vertex_ai_unavailable(self) -> None:
        """Test Vertex AI model unavailable without GCP project."""
        check = self._import_function()
        available, skipped = check(["vertex_ai/gemini-2.5-flash"])
        assert available == []
        assert len(skipped) == 1
        assert skipped[0][0] == "vertex_ai/gemini-2.5-flash"
        assert "GOOGLE_CLOUD_PROJECT" in skipped[0][1]

    @patch.dict("os.environ", {"OPENAI_API_KEY": "sk-test"}, clear=True)
    def test_openai_available(self) -> None:
        """Test OpenAI model available when API key is set."""
        check = self._import_function()
        available, skipped = check(["gpt-4o"])
        assert available == ["gpt-4o"]
        assert skipped == []

    @patch.dict("os.environ", {}, clear=True)
    def test_openai_unavailable(self) -> None:
        """Test OpenAI model unavailable without API key."""
        check = self._import_function()
        available, skipped = check(["gpt-4o"])
        assert available == []
        assert len(skipped) == 1
        assert "OPENAI_API_KEY" in skipped[0][1]

    @patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-ant-test"}, clear=True)
    def test_anthropic_available(self) -> None:
        """Test Anthropic model available when API key is set."""
        check = self._import_function()
        available, skipped = check(["claude-3-5-sonnet"])
        assert available == ["claude-3-5-sonnet"]
        assert skipped == []

    @patch.dict("os.environ", {}, clear=True)
    def test_anthropic_unavailable(self) -> None:
        """Test Anthropic model unavailable without API key."""
        check = self._import_function()
        available, skipped = check(["claude-3-5-sonnet"])
        assert available == []
        assert len(skipped) == 1
        assert "ANTHROPIC_API_KEY" in skipped[0][1]

    @patch.dict(
        "os.environ",
        {"GOOGLE_CLOUD_PROJECT": "proj", "OPENAI_API_KEY": "sk-test"},
        clear=True,
    )
    def test_mixed_availability(self) -> None:
        """Test mixed model availability."""
        check = self._import_function()
        available, skipped = check(
            [
                "vertex_ai/gemini-2.5-flash",
                "gpt-4o",
                "claude-3-5-sonnet",
            ]
        )
        assert "vertex_ai/gemini-2.5-flash" in available
        assert "gpt-4o" in available
        assert len(skipped) == 1
        assert skipped[0][0] == "claude-3-5-sonnet"

    @patch.dict("os.environ", {}, clear=True)
    def test_unknown_provider_included(self) -> None:
        """Test unknown provider models are included by default."""
        check = self._import_function()
        available, skipped = check(["some-custom-model"])
        assert available == ["some-custom-model"]
        assert skipped == []

    @patch.dict("os.environ", {}, clear=True)
    def test_all_unavailable(self) -> None:
        """Test all models unavailable."""
        check = self._import_function()
        available, skipped = check(
            [
                "vertex_ai/gemini-2.5-flash",
                "gpt-4o",
                "claude-3-5-sonnet",
            ]
        )
        assert available == []
        assert len(skipped) == 3


class TestMetricResultScoreExtraction:
    """Tests for hardened RAGAS MetricResult score extraction (T004/T005)."""

    def _make_sample(self, with_contexts: bool = True):
        """Create a test RAGSample."""
        from retrieval_agent.evaluation.data_model import RAGSample

        return RAGSample(
            question="What is the billing plan?",
            answer="The enterprise plan costs $100/month.",
            retrieved_contexts=["Enterprise plan: $100/month"] if with_contexts else [],
            source_span_id="test-span-001",
        )

    @pytest.mark.asyncio
    @patch("retrieval_agent.evaluation.metrics.base.get_eval_settings")
    @patch("retrieval_agent.evaluation.metrics.base.create_span")
    @patch("retrieval_agent.evaluation.metrics.base.with_retry")
    async def test_metric_result_with_value_attribute(
        self, mock_retry, mock_span, mock_settings
    ) -> None:
        """Test MetricResult with .value attribute returns correct score."""
        from retrieval_agent.evaluation.metrics.faithfulness import FaithfulnessMetric

        # Create a MetricResult-like object with .value
        metric_result = MagicMock()
        metric_result.value = 0.85
        metric_result.reason = "Most claims are supported"

        mock_retry.return_value = metric_result
        mock_span.return_value.__enter__ = MagicMock()
        mock_span.return_value.__exit__ = MagicMock(return_value=False)
        mock_settings.return_value.pipeline.retry = MagicMock(
            max_attempts=1,
            initial_interval_seconds=0.1,
            backoff_factor=1.0,
            max_interval_seconds=1.0,
            jitter=False,
        )

        metric = FaithfulnessMetric(model="test-model")
        metric._metric = MagicMock()  # Skip actual RAGAS metric creation

        result = await metric.score(self._make_sample())

        from retrieval_agent.core.types import is_success

        assert is_success(result)
        assert result.value.score == 0.85

    @pytest.mark.asyncio
    @patch("retrieval_agent.evaluation.metrics.base.get_eval_settings")
    @patch("retrieval_agent.evaluation.metrics.base.create_span")
    @patch("retrieval_agent.evaluation.metrics.base.with_retry")
    async def test_metric_result_float_fallback(self, mock_retry, mock_span, mock_settings) -> None:
        """Test object without .value falls back to float()."""
        from retrieval_agent.evaluation.metrics.faithfulness import FaithfulnessMetric

        # Create a simple object without .value but supporting float()
        class FloatableResult:
            def __float__(self):
                return 0.72

        metric_result = FloatableResult()

        mock_retry.return_value = metric_result
        mock_span.return_value.__enter__ = MagicMock()
        mock_span.return_value.__exit__ = MagicMock(return_value=False)
        mock_settings.return_value.pipeline.retry = MagicMock(
            max_attempts=1,
            initial_interval_seconds=0.1,
            backoff_factor=1.0,
            max_interval_seconds=1.0,
            jitter=False,
        )

        metric = FaithfulnessMetric(model="test-model")
        metric._metric = MagicMock()

        result = await metric.score(self._make_sample())

        from retrieval_agent.core.types import is_success

        assert is_success(result)
        assert result.value.score == 0.72

    @pytest.mark.asyncio
    @patch("retrieval_agent.evaluation.metrics.base.get_eval_settings")
    @patch("retrieval_agent.evaluation.metrics.base.create_span")
    @patch("retrieval_agent.evaluation.metrics.base.with_retry")
    async def test_score_clamped_to_0_1_range(self, mock_retry, mock_span, mock_settings) -> None:
        """Test score is clamped to 0.0-1.0 range."""
        from retrieval_agent.evaluation.metrics.faithfulness import FaithfulnessMetric

        # Value exceeding 1.0
        metric_result = MagicMock()
        metric_result.value = 1.5
        metric_result.reason = None

        mock_retry.return_value = metric_result
        mock_span.return_value.__enter__ = MagicMock()
        mock_span.return_value.__exit__ = MagicMock(return_value=False)
        mock_settings.return_value.pipeline.retry = MagicMock(
            max_attempts=1,
            initial_interval_seconds=0.1,
            backoff_factor=1.0,
            max_interval_seconds=1.0,
            jitter=False,
        )

        metric = FaithfulnessMetric(model="test-model")
        metric._metric = MagicMock()

        result = await metric.score(self._make_sample())

        from retrieval_agent.core.types import is_success

        assert is_success(result)
        assert result.value.score == 1.0

    @pytest.mark.asyncio
    @patch("retrieval_agent.evaluation.metrics.base.get_eval_settings")
    @patch("retrieval_agent.evaluation.metrics.base.create_span")
    @patch("retrieval_agent.evaluation.metrics.base.with_retry")
    async def test_unconvertible_result_returns_failure(
        self, mock_retry, mock_span, mock_settings
    ) -> None:
        """Test MetricResult that cannot be converted to float returns Failure."""
        from retrieval_agent.evaluation.metrics.faithfulness import FaithfulnessMetric

        # Object that raises on float() and has no .value
        class UnconvertibleResult:
            def __float__(self):
                raise TypeError("not a number")

        metric_result = UnconvertibleResult()

        mock_retry.return_value = metric_result
        mock_span.return_value.__enter__ = MagicMock()
        mock_span.return_value.__exit__ = MagicMock(return_value=False)
        mock_settings.return_value.pipeline.retry = MagicMock(
            max_attempts=1,
            initial_interval_seconds=0.1,
            backoff_factor=1.0,
            max_interval_seconds=1.0,
            jitter=False,
        )

        metric = FaithfulnessMetric(model="test-model")
        metric._metric = MagicMock()

        result = await metric.score(self._make_sample())

        from retrieval_agent.core.types import is_failure

        assert is_failure(result)
        assert "failed" in result.error.lower()

    def test_faithfulness_requires_contexts(self) -> None:
        """Test faithfulness validation rejects sample without contexts."""
        from retrieval_agent.evaluation.metrics.faithfulness import FaithfulnessMetric

        metric = FaithfulnessMetric(model="test-model")
        sample = self._make_sample(with_contexts=False)

        result = asyncio.get_event_loop().run_until_complete(metric.score(sample))

        from retrieval_agent.core.types import is_failure

        assert is_failure(result)
        assert "missing" in result.error.lower()


class TestSampleEvaluationResultTraceId:
    """Tests for SampleEvaluationResult.trace_id field (T009b)."""

    def test_trace_id_defaults_to_none(self) -> None:
        """Test trace_id is None by default (backward-compatible)."""
        from retrieval_agent.evaluation.model_comparison import SampleEvaluationResult

        result = SampleEvaluationResult(
            sample_id="sample-0",
            model_id="test-model",
            question="test?",
        )
        assert result.trace_id is None

    def test_trace_id_can_be_set(self) -> None:
        """Test trace_id can be set to a span ID string."""
        from retrieval_agent.evaluation.model_comparison import SampleEvaluationResult

        result = SampleEvaluationResult(
            sample_id="sample-0",
            model_id="test-model",
            question="test?",
            trace_id="abc123def456",
        )
        assert result.trace_id == "abc123def456"
