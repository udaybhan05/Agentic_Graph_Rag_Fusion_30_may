"""Unit tests for model comparison functionality."""

from datetime import UTC, datetime

import pytest

ragas = pytest.importorskip("ragas", reason="requires 'evaluation' extras (ragas)")

from retrieval_agent.evaluation.model_comparison import (  # noqa: E402
    ModelComparisonRun,
    ModelEvaluationResult,
    SampleEvaluationResult,
)


class TestSampleEvaluationResult:
    """Tests for SampleEvaluationResult model."""

    def test_succeeded_true_when_no_error(self) -> None:
        """Test succeeded returns True when error is None."""
        result = SampleEvaluationResult(
            sample_id="sample-1",
            model_id="gpt-4o",
            question="What is the answer?",
            answer="The answer is 42.",
            metrics={"faithfulness": 0.9},
        )
        assert result.succeeded is True

    def test_succeeded_false_when_error(self) -> None:
        """Test succeeded returns False when error is present."""
        result = SampleEvaluationResult(
            sample_id="sample-1",
            model_id="gpt-4o",
            question="What is the answer?",
            error="Connection timeout",
        )
        assert result.succeeded is False

    def test_default_values(self) -> None:
        """Test default values are set correctly."""
        result = SampleEvaluationResult(
            sample_id="sample-1",
            model_id="gpt-4o",
            question="Test question",
        )
        assert result.answer == ""
        assert result.metrics == {}
        assert result.cost_usd == 0.0
        assert result.latency_ms == 0.0
        assert result.error is None


class TestModelEvaluationResult:
    """Tests for ModelEvaluationResult model."""

    def test_error_rate_calculation(self) -> None:
        """Test error_rate is calculated correctly."""
        result = ModelEvaluationResult(
            model_id="gpt-4o",
            error_count=2,
            total_samples=10,
        )
        assert result.error_rate == 0.2

    def test_error_rate_zero_when_no_errors(self) -> None:
        """Test error_rate is 0 when no errors."""
        result = ModelEvaluationResult(
            model_id="gpt-4o",
            error_count=0,
            total_samples=10,
        )
        assert result.error_rate == 0.0

    def test_error_rate_zero_when_no_samples(self) -> None:
        """Test error_rate is 0 when no samples."""
        result = ModelEvaluationResult(
            model_id="gpt-4o",
            error_count=0,
            total_samples=0,
        )
        assert result.error_rate == 0.0

    def test_success_rate_calculation(self) -> None:
        """Test success_rate is calculated correctly."""
        result = ModelEvaluationResult(
            model_id="gpt-4o",
            error_count=3,
            total_samples=10,
        )
        assert result.success_rate == 0.7

    def test_aggregate_metrics_from_samples(self) -> None:
        """Test metrics are aggregated from sample results."""
        result = ModelEvaluationResult(
            model_id="gpt-4o",
            sample_results=[
                SampleEvaluationResult(
                    sample_id="1",
                    model_id="gpt-4o",
                    question="Q1",
                    answer="A1",
                    metrics={"faithfulness": 0.8, "relevancy": 0.9},
                    cost_usd=0.01,
                    latency_ms=100,
                ),
                SampleEvaluationResult(
                    sample_id="2",
                    model_id="gpt-4o",
                    question="Q2",
                    answer="A2",
                    metrics={"faithfulness": 0.9, "relevancy": 0.8},
                    cost_usd=0.02,
                    latency_ms=150,
                ),
            ],
        )

        result.aggregate_metrics()

        assert result.metrics["faithfulness"] == pytest.approx(0.85)
        assert result.metrics["relevancy"] == pytest.approx(0.85)
        assert result.total_cost_usd == pytest.approx(0.03)
        assert result.total_latency_ms == pytest.approx(250)
        assert result.avg_latency_ms == pytest.approx(125)
        assert result.total_samples == 2
        assert result.error_count == 0

    def test_aggregate_metrics_with_errors(self) -> None:
        """Test aggregation handles errored samples correctly."""
        result = ModelEvaluationResult(
            model_id="gpt-4o",
            sample_results=[
                SampleEvaluationResult(
                    sample_id="1",
                    model_id="gpt-4o",
                    question="Q1",
                    answer="A1",
                    metrics={"faithfulness": 0.8},
                    cost_usd=0.01,
                    latency_ms=100,
                ),
                SampleEvaluationResult(
                    sample_id="2",
                    model_id="gpt-4o",
                    question="Q2",
                    error="API error",
                    latency_ms=50,
                ),
            ],
        )

        result.aggregate_metrics()

        # Only successful sample contributes to metric average
        assert result.metrics["faithfulness"] == pytest.approx(0.8)
        assert result.error_count == 1
        assert result.total_samples == 2
        # Avg latency includes all samples but divides by successful count
        # total_latency = 100 + 50 = 150, successful = 1, avg = 150
        assert result.avg_latency_ms == pytest.approx(150)


class TestModelComparisonRun:
    """Tests for ModelComparisonRun model."""

    def test_models_validation_min_length(self) -> None:
        """Test models list must have at least 1 model."""
        with pytest.raises(ValueError, match="at least"):
            ModelComparisonRun(models=[], dataset_name="test")

    def test_models_validation_max_length(self) -> None:
        """Test models list cannot exceed 5 models (SC-004)."""
        with pytest.raises(ValueError, match="at most"):
            ModelComparisonRun(
                models=["m1", "m2", "m3", "m4", "m5", "m6"],
                dataset_name="test",
            )

    def test_duration_none_when_not_completed(self) -> None:
        """Test duration_seconds is None when run not completed."""
        run = ModelComparisonRun(models=["gpt-4o"], dataset_name="test")
        assert run.duration_seconds is None

    def test_duration_calculated_when_completed(self) -> None:
        """Test duration_seconds is calculated when run completed."""
        run = ModelComparisonRun(models=["gpt-4o"], dataset_name="test")
        run.started_at = datetime(2026, 2, 13, 10, 0, 0, tzinfo=UTC)
        run.completed_at = datetime(2026, 2, 13, 10, 5, 30, tzinfo=UTC)

        assert run.duration_seconds == 330.0

    def test_successful_models_filter(self) -> None:
        """Test successful_models returns only error-free models."""
        run = ModelComparisonRun(models=["m1", "m2"], dataset_name="test")
        run.results = {
            "m1": ModelEvaluationResult(model_id="m1", error_count=0, total_samples=10),
            "m2": ModelEvaluationResult(model_id="m2", error_count=5, total_samples=10),
        }

        assert run.successful_models == ["m1"]
        assert run.failed_models == ["m2"]

    def test_state_transitions(self) -> None:
        """Test run state transitions."""
        run = ModelComparisonRun(models=["gpt-4o"], dataset_name="test")
        assert run.status == "pending"

        run.start()
        assert run.status == "running"

        run.complete()
        assert run.status == "completed"
        assert run.completed_at is not None

    def test_fail_sets_error(self) -> None:
        """Test fail() sets error message and status."""
        run = ModelComparisonRun(models=["gpt-4o"], dataset_name="test")
        run.start()
        run.fail("Connection failed")

        assert run.status == "failed"
        assert run.error_message == "Connection failed"
        assert run.completed_at is not None

    def test_default_metrics(self) -> None:
        """Test default metrics are set."""
        run = ModelComparisonRun(models=["gpt-4o"], dataset_name="test")
        assert "faithfulness" in run.metrics
        assert "answer_relevancy" in run.metrics

    def test_default_judge_model(self) -> None:
        """Test default judge model is set."""
        run = ModelComparisonRun(models=["gpt-4o"], dataset_name="test")
        assert run.judge_model == "vertex_ai/gemini-2.5-pro"
