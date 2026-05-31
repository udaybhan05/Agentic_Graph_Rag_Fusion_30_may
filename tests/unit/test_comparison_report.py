"""Unit tests for comparison report generation."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

ragas = pytest.importorskip("ragas", reason="requires 'evaluation' extras (ragas)")

from retrieval_agent.evaluation.comparison_report import ComparisonReport  # noqa: E402
from retrieval_agent.evaluation.model_comparison import (  # noqa: E402
    ModelComparisonRun,
    ModelEvaluationResult,
    SampleEvaluationResult,
)


@pytest.fixture
def sample_comparison_run() -> ModelComparisonRun:
    """Create a sample comparison run with results."""
    run = ModelComparisonRun(
        models=["gpt-4o", "gemini-flash"],
        dataset_name="test-dataset",
        judge_model="gpt-4o-judge",
        metrics=["faithfulness", "answer_relevancy"],
        total_samples=3,
        completed_at=None,
        error_message=None,
    )

    # Add results for GPT-4o
    gpt_result = ModelEvaluationResult(
        model_id="gpt-4o",
        sample_results=[
            SampleEvaluationResult(
                sample_id="s1",
                model_id="gpt-4o",
                question="What is AI?",
                answer="AI is artificial intelligence.",
                metrics={"faithfulness": 0.9, "answer_relevancy": 0.85},
                cost_usd=0.01,
                latency_ms=1000,
                reference_answer=None,
                trace_id=None,
                error=None,
            ),
            SampleEvaluationResult(
                sample_id="s2",
                model_id="gpt-4o",
                question="What is ML?",
                answer="ML is machine learning.",
                metrics={"faithfulness": 0.85, "answer_relevancy": 0.9},
                cost_usd=0.015,
                latency_ms=1200,
                reference_answer=None,
                trace_id=None,
                error=None,
            ),
            SampleEvaluationResult(
                sample_id="s3",
                model_id="gpt-4o",
                question="What is DL?",
                answer="DL is deep learning.",
                metrics={"faithfulness": 0.88, "answer_relevancy": 0.87},
                cost_usd=0.012,
                latency_ms=1100,
                reference_answer=None,
                trace_id=None,
                error=None,
            ),
        ],
    )
    gpt_result.aggregate_metrics()
    run.results["gpt-4o"] = gpt_result

    # Add results for Gemini
    gemini_result = ModelEvaluationResult(
        model_id="gemini-flash",
        sample_results=[
            SampleEvaluationResult(
                sample_id="s1",
                model_id="gemini-flash",
                question="What is AI?",
                answer="Artificial intelligence is AI.",
                metrics={"faithfulness": 0.88, "answer_relevancy": 0.82},
                cost_usd=0.005,
                latency_ms=500,
                reference_answer=None,
                trace_id=None,
                error=None,
            ),
            SampleEvaluationResult(
                sample_id="s2",
                model_id="gemini-flash",
                question="What is ML?",
                answer="Machine learning is ML.",
                metrics={"faithfulness": 0.82, "answer_relevancy": 0.88},
                cost_usd=0.006,
                latency_ms=600,
                reference_answer=None,
                trace_id=None,
                error=None,
            ),
            SampleEvaluationResult(
                sample_id="s3",
                model_id="gemini-flash",
                question="What is DL?",
                answer="Deep learning is DL.",
                metrics={"faithfulness": 0.85, "answer_relevancy": 0.84},
                cost_usd=0.005,
                latency_ms=550,
                reference_answer=None,
                trace_id=None,
                error=None,
            ),
        ],
    )
    gemini_result.aggregate_metrics()
    run.results["gemini-flash"] = gemini_result

    run.status = "completed"
    run.completed_at = datetime.now(UTC)

    return run


class TestComparisonReport:
    """Tests for ComparisonReport model."""

    def test_from_comparison_run_creates_report(
        self, sample_comparison_run: ModelComparisonRun
    ) -> None:
        """Test report is generated from comparison run."""
        report = ComparisonReport.from_comparison_run(sample_comparison_run)

        assert report.comparison_run_id == sample_comparison_run.run_id
        assert report.dataset_name == "test-dataset"
        assert report.models_compared == ["gpt-4o", "gemini-flash"]
        assert report.total_samples == 3
        assert report.judge_model == "gpt-4o-judge"

    def test_summary_table_contains_all_models(
        self, sample_comparison_run: ModelComparisonRun
    ) -> None:
        """Test summary table includes all models."""
        report = ComparisonReport.from_comparison_run(sample_comparison_run)

        assert "gpt-4o" in report.summary_table
        assert "gemini-flash" in report.summary_table

    def test_summary_table_contains_metrics(
        self, sample_comparison_run: ModelComparisonRun
    ) -> None:
        """Test summary table includes metric columns."""
        report = ComparisonReport.from_comparison_run(sample_comparison_run)

        # Check for metric headers (title-cased)
        assert "Faithfulness" in report.summary_table
        assert "Answer Relevancy" in report.summary_table

    def test_summary_table_contains_cost_latency(
        self, sample_comparison_run: ModelComparisonRun
    ) -> None:
        """Test summary table includes cost and latency."""
        report = ComparisonReport.from_comparison_run(sample_comparison_run)

        assert "Latency" in report.summary_table
        assert "Cost" in report.summary_table

    def test_detailed_results_contains_samples(
        self, sample_comparison_run: ModelComparisonRun
    ) -> None:
        """Test detailed results include sample breakdown."""
        report = ComparisonReport.from_comparison_run(sample_comparison_run, include_samples=True)

        assert "Sample" in report.detailed_results
        assert "What is AI?" in report.detailed_results

    def test_detailed_results_can_be_disabled(
        self, sample_comparison_run: ModelComparisonRun
    ) -> None:
        """Test detailed results can be disabled."""
        report = ComparisonReport.from_comparison_run(sample_comparison_run, include_samples=False)

        assert report.detailed_results == ""

    def test_recommendations_generated(self, sample_comparison_run: ModelComparisonRun) -> None:
        """Test recommendations are generated."""
        report = ComparisonReport.from_comparison_run(
            sample_comparison_run, include_recommendations=True
        )

        assert "Recommendations" in report.recommendations
        assert "Best" in report.recommendations

    def test_recommendations_can_be_disabled(
        self, sample_comparison_run: ModelComparisonRun
    ) -> None:
        """Test recommendations can be disabled."""
        report = ComparisonReport.from_comparison_run(
            sample_comparison_run, include_recommendations=False
        )

        assert report.recommendations == ""

    def test_markdown_content_is_complete(self, sample_comparison_run: ModelComparisonRun) -> None:
        """Test markdown content includes all sections."""
        report = ComparisonReport.from_comparison_run(sample_comparison_run)

        # Check for main sections
        assert "# Model Comparison Report" in report.markdown_content
        assert "## Overview" in report.markdown_content
        assert "## Summary" in report.markdown_content
        assert "## Detailed Results" in report.markdown_content
        assert "## Recommendations" in report.markdown_content

    def test_get_filename_format(self, sample_comparison_run: ModelComparisonRun) -> None:
        """Test filename is generated with timestamp."""
        report = ComparisonReport.from_comparison_run(sample_comparison_run)
        filename = report.get_filename()

        assert filename.startswith("comparison-report-")
        assert filename.endswith(".md")
        # Format: comparison-report-YYYY-MM-DD-HHMMSS.md
        assert len(filename) == len("comparison-report-2026-02-13-143022.md")

    def test_save_creates_file(
        self, sample_comparison_run: ModelComparisonRun, tmp_path: Path
    ) -> None:
        """Test save creates file in directory."""
        report = ComparisonReport.from_comparison_run(sample_comparison_run)
        filepath = report.save(tmp_path)

        assert filepath.exists()
        assert filepath.suffix == ".md"
        assert filepath.parent == tmp_path

    def test_save_writes_markdown_content(
        self, sample_comparison_run: ModelComparisonRun, tmp_path: Path
    ) -> None:
        """Test save writes correct content."""
        report = ComparisonReport.from_comparison_run(sample_comparison_run)
        filepath = report.save(tmp_path)

        content = filepath.read_text()
        assert content == report.markdown_content

    def test_save_creates_directory_if_needed(
        self, sample_comparison_run: ModelComparisonRun, tmp_path: Path
    ) -> None:
        """Test save creates parent directory if it doesn't exist."""
        report = ComparisonReport.from_comparison_run(sample_comparison_run)
        nested_path = tmp_path / "nested" / "reports"

        filepath = report.save(nested_path)

        assert filepath.exists()
        assert nested_path.exists()


class TestRecommendationsGeneration:
    """Tests for recommendations generation logic."""

    def test_best_model_per_metric_identified(
        self, sample_comparison_run: ModelComparisonRun
    ) -> None:
        """Test best model is identified for each metric."""
        report = ComparisonReport.from_comparison_run(sample_comparison_run)

        # GPT-4o has higher faithfulness
        assert "gpt-4o" in report.recommendations
        # Check it identifies best Faithfulness
        assert "Best Faithfulness" in report.recommendations

    def test_latency_analysis_included(self, sample_comparison_run: ModelComparisonRun) -> None:
        """Test latency analysis is included."""
        report = ComparisonReport.from_comparison_run(sample_comparison_run)

        assert "Latency Analysis" in report.recommendations
        assert "Fastest" in report.recommendations
        # Gemini is faster
        assert "gemini-flash" in report.recommendations

    def test_cost_performance_analysis_included(
        self, sample_comparison_run: ModelComparisonRun
    ) -> None:
        """Test cost-performance analysis is included."""
        report = ComparisonReport.from_comparison_run(sample_comparison_run)

        assert "Cost-Performance" in report.recommendations
        assert "Best value" in report.recommendations


class TestEdgeCases:
    """Tests for edge cases."""

    def test_empty_results_handled(self) -> None:
        """Test report handles run with no results."""
        run = ModelComparisonRun(
            models=["gpt-4o"],
            dataset_name="test",
            total_samples=0,
            completed_at=None,
            error_message=None,
        )
        run.status = "completed"

        report = ComparisonReport.from_comparison_run(run)

        assert report.markdown_content is not None
        assert "No results available" in report.summary_table

    def test_single_model_comparison(self) -> None:
        """Test report works with single model."""
        run = ModelComparisonRun(
            models=["gpt-4o"],
            dataset_name="test",
            total_samples=1,
            completed_at=None,
            error_message=None,
        )
        result = ModelEvaluationResult(
            model_id="gpt-4o",
            sample_results=[
                SampleEvaluationResult(
                    sample_id="s1",
                    model_id="gpt-4o",
                    question="Test?",
                    answer="Answer.",
                    metrics={"faithfulness": 0.9},
                    cost_usd=0.01,
                    latency_ms=100,
                    reference_answer=None,
                    trace_id=None,
                    error=None,
                ),
            ],
        )
        result.aggregate_metrics()
        run.results["gpt-4o"] = result
        run.status = "completed"

        report = ComparisonReport.from_comparison_run(run)

        assert report.markdown_content is not None
        assert "gpt-4o" in report.summary_table

    def test_max_sample_display_limit(self, sample_comparison_run: ModelComparisonRun) -> None:
        """Test max_sample_display limits detailed results."""
        report = ComparisonReport.from_comparison_run(
            sample_comparison_run, include_samples=True, max_sample_display=1
        )

        # Should show limited samples
        # Count occurrences of "Sample:" - should be 1
        assert report.detailed_results.count("**Sample:") == 1
