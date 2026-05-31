"""Comparison report generation for model evaluation.

Generates formatted Markdown reports comparing model performance.
"""

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from retrieval_agent.evaluation.model_comparison import ModelComparisonRun


class ComparisonReport(BaseModel):
    """A formatted comparison report for stakeholder sharing.

    Generated from ModelComparisonRun results.

    Attributes:
        title: Report title.
        generated_at: When the report was generated.
        comparison_run_id: Source ModelComparisonRun ID.
        dataset_name: Dataset used for comparison.
        models_compared: Models in the comparison.
        summary_table: Markdown table with summary metrics.
        detailed_results: Per-sample breakdown section.
        recommendations: Analysis and recommendations.
        markdown_content: Complete Markdown report content.
        total_samples: Number of samples evaluated.
        judge_model: Model used for evaluation judgments.
    """

    # Identity
    title: str = Field(..., description="Report title")
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    # Source
    comparison_run_id: str = Field(..., description="Source ModelComparisonRun ID")
    dataset_name: str = Field(..., description="Dataset used for comparison")

    # Content (FR-011)
    models_compared: list[str] = Field(..., description="Models in the comparison")
    summary_table: str = Field(..., description="Markdown table with summary metrics")
    detailed_results: str = Field(..., description="Per-sample breakdown section")
    recommendations: str = Field(default="", description="Analysis and recommendations")

    # Full content
    markdown_content: str = Field(..., description="Complete Markdown report content")

    # Metadata
    total_samples: int = Field(default=0, ge=0)
    judge_model: str = Field(..., description="Model used for evaluation judgments")
    metrics_used: list[str] = Field(default_factory=list, description="Metrics computed")

    @classmethod
    def from_comparison_run(
        cls,
        run: "ModelComparisonRun",
        include_samples: bool = True,
        max_sample_display: int = 20,
        include_recommendations: bool = True,
    ) -> "ComparisonReport":
        """Generate report from a completed comparison run.

        Args:
            run: Completed ModelComparisonRun with results.
            include_samples: Include detailed per-sample results.
            max_sample_display: Maximum samples to show in detailed section.
            include_recommendations: Include recommendations section.

        Returns:
            ComparisonReport with formatted Markdown content.
        """
        # Generate title
        timestamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
        title = f"Model Comparison Report - {timestamp}"

        # Generate summary table
        summary_table = cls._generate_summary_table(run)

        # Generate context stats (helps interpret faithfulness scores)
        context_stats = cls._generate_context_stats(run)

        # Generate metric warnings (flag suspicious patterns)
        metric_warnings = cls._generate_metric_warnings(run)

        # Generate detailed results
        detailed_results = ""
        if include_samples:
            detailed_results = cls._generate_detailed_results(run, max_sample_display)

        # Generate recommendations
        recommendations = ""
        if include_recommendations:
            recommendations = cls._generate_recommendations(run)

        # Assemble full markdown
        markdown_content = cls._assemble_markdown(
            title=title,
            run=run,
            summary_table=summary_table,
            detailed_results=detailed_results,
            recommendations=recommendations,
            context_stats=context_stats,
            metric_warnings=metric_warnings,
        )

        return cls(
            title=title,
            comparison_run_id=run.run_id,
            dataset_name=run.dataset_name,
            models_compared=run.models,
            summary_table=summary_table,
            detailed_results=detailed_results,
            recommendations=recommendations,
            markdown_content=markdown_content,
            total_samples=run.total_samples,
            judge_model=run.judge_model,
            metrics_used=run.metrics,
        )

    @staticmethod
    def _generate_summary_table(run: "ModelComparisonRun") -> str:
        """Generate Markdown summary table."""
        if not run.results:
            return "_No results available_"

        # Get all metrics
        metrics = run.metrics

        # Build header
        header = "| Model | " + " | ".join(m.replace("_", " ").title() for m in metrics)
        header += " | Avg Latency | Total Cost | Errors |"

        # Build separator
        separator = "|" + "---|" * (len(metrics) + 4)

        # Build rows
        rows = []
        for model_id, result in run.results.items():
            row_parts = [model_id]

            # Add metric scores
            for metric in metrics:
                score = result.metrics.get(metric, 0.0)
                row_parts.append(f"{score:.2f}")

            # Add latency
            if result.avg_latency_ms < 1000:
                latency_str = f"{result.avg_latency_ms:.0f}ms"
            else:
                latency_str = f"{result.avg_latency_ms / 1000:.1f}s"
            row_parts.append(latency_str)

            # Add cost
            if result.total_cost_usd < 0.01:
                cost_str = f"${result.total_cost_usd:.4f}"
            else:
                cost_str = f"${result.total_cost_usd:.2f}"
            row_parts.append(cost_str)

            # Add errors
            row_parts.append(str(result.error_count))

            rows.append("| " + " | ".join(row_parts) + " |")

        return "\n".join([header, separator] + rows)

    @staticmethod
    def _generate_detailed_results(run: "ModelComparisonRun", max_samples: int = 20) -> str:
        """Generate detailed per-sample results section."""
        if not run.results:
            return ""

        sections = []

        # Get sample IDs from first model
        first_model = list(run.results.keys())[0]
        samples = run.results[first_model].sample_results[:max_samples]

        if not samples:
            return ""

        sections.append("### Sample-by-Sample Comparison\n")

        for sample in samples:
            sections.append(f"**Sample: {sample.sample_id}**\n")
            sections.append(f"- **Question:** {sample.question[:200]}...")
            sections.append("")

            # Show each model's answer and scores
            for model_id, result in run.results.items():
                # Find matching sample
                model_sample = next(
                    (s for s in result.sample_results if s.sample_id == sample.sample_id),
                    None,
                )
                if model_sample:
                    sections.append(f"*{model_id}:*")
                    if model_sample.error:
                        sections.append(f"  - Error: {model_sample.error}")
                    else:
                        answer_preview = model_sample.answer[:200]
                        if len(model_sample.answer) > 200:
                            answer_preview += "..."
                        sections.append(f"  - Answer: {answer_preview}")
                        metrics_str = ", ".join(
                            f"{k}: {v:.2f}" for k, v in model_sample.metrics.items()
                        )
                        sections.append(f"  - Metrics: {metrics_str}")
                    sections.append("")

            sections.append("---\n")

        if run.total_samples > max_samples:
            sections.append(f"_Showing {max_samples} of {run.total_samples} samples_\n")

        return "\n".join(sections)

    @staticmethod
    def _generate_recommendations(run: "ModelComparisonRun") -> str:
        """Generate recommendations section based on results."""
        if not run.results:
            return ""

        recommendations = []
        recommendations.append("## Recommendations\n")

        # Find best model per metric
        for metric in run.metrics:
            scores = [
                (model_id, result.metrics.get(metric, 0.0))
                for model_id, result in run.results.items()
            ]
            scores.sort(key=lambda x: x[1], reverse=True)

            if scores:
                best_model, best_score = scores[0]
                metric_name = metric.replace("_", " ").title()
                recommendations.append(f"- **Best {metric_name}:** {best_model} ({best_score:.2f})")

        recommendations.append("")

        # Find best cost-performance ratio
        cost_perf = []
        primary_metric = run.metrics[0] if run.metrics else "faithfulness"

        for model_id, result in run.results.items():
            if result.total_cost_usd > 0:
                score = result.metrics.get(primary_metric, 0.0)
                ratio = score / result.total_cost_usd
                cost_perf.append((model_id, ratio, score, result.total_cost_usd))

        if cost_perf:
            cost_perf.sort(key=lambda x: x[1], reverse=True)
            best = cost_perf[0]
            recommendations.append("### Cost-Performance Analysis\n")
            recommendations.append(
                f"**Best value:** {best[0]} offers the best {primary_metric.replace('_', ' ')} "
                f"per dollar ({best[2]:.2f} score at ${best[3]:.4f}).\n"
            )

        # Latency analysis
        latencies = [(model_id, result.avg_latency_ms) for model_id, result in run.results.items()]
        latencies.sort(key=lambda x: x[1])

        if latencies:
            fastest = latencies[0]
            slowest = latencies[-1]
            recommendations.append("### Latency Analysis\n")
            recommendations.append(f"- **Fastest:** {fastest[0]} ({fastest[1]:.0f}ms avg)")
            recommendations.append(f"- **Slowest:** {slowest[0]} ({slowest[1]:.0f}ms avg)")
            if len(latencies) > 1:
                speedup = slowest[1] / fastest[1] if fastest[1] > 0 else 0
                recommendations.append(
                    f"- {fastest[0]} is **{speedup:.1f}x faster** than {slowest[0]}"
                )

        recommendations.append("")

        # Error analysis
        error_models = [(m, r.error_count) for m, r in run.results.items() if r.error_count > 0]
        if error_models:
            recommendations.append("### Reliability Notes\n")
            for model, errors in error_models:
                recommendations.append(f"- ⚠️ {model} had {errors} errors during evaluation")
            recommendations.append("")

        return "\n".join(recommendations)

    @staticmethod
    def _generate_context_stats(run: "ModelComparisonRun") -> str:
        """Generate context retrieval statistics section."""
        if not run.results:
            return ""

        sections = []
        sections.append("## Context Retrieval Quality\n")

        # Aggregate stats across all models (should be same since they use same retrieval)
        # Just use first model's stats as they should be identical
        first_result = list(run.results.values())[0]

        total = first_result.total_samples
        api = first_result.context_from_api
        dataset = first_result.context_from_dataset
        reference = first_result.context_from_reference
        none = first_result.context_none

        # Percentages
        api_pct = (api / total * 100) if total > 0 else 0
        dataset_pct = (dataset / total * 100) if total > 0 else 0
        reference_pct = (reference / total * 100) if total > 0 else 0
        none_pct = (none / total * 100) if total > 0 else 0

        sections.append("| Source | Count | Percentage |")
        sections.append("|--------|-------|------------|")
        sections.append(f"| API (retrieval working) | {api} | {api_pct:.1f}% |")
        sections.append(f"| Dataset (from input) | {dataset} | {dataset_pct:.1f}% |")
        sections.append(f"| Reference fallback ⚠️ | {reference} | {reference_pct:.1f}% |")
        sections.append(f"| No context | {none} | {none_pct:.1f}% |")
        sections.append("")

        # Warnings
        if reference > 0:
            sections.append(
                f"⚠️ **Warning:** {reference} samples ({reference_pct:.1f}%) used `reference_answer` as synthetic context. "
                "Faithfulness scores for these samples measure answer vs. reference, NOT retrieval quality. "
                "To fix this, ensure documents are properly indexed in the knowledge base.\n"
            )

        if none > 0:
            sections.append(
                f"❌ **Error:** {none} samples ({none_pct:.1f}%) had no context available. "
                "Faithfulness cannot be meaningfully computed for these samples.\n"
            )

        # Overall health indicator
        real_context_rate = (api + dataset) / total * 100 if total > 0 else 0
        if real_context_rate >= 90:
            sections.append(f"✅ **Context Health:** Good ({real_context_rate:.0f}% real context)")
        elif real_context_rate >= 50:
            sections.append(
                f"⚠️ **Context Health:** Degraded ({real_context_rate:.0f}% real context) - "
                "some metrics may be unreliable"
            )
        else:
            sections.append(
                f"❌ **Context Health:** Poor ({real_context_rate:.0f}% real context) - "
                "faithfulness scores are NOT reliable"
            )
        sections.append("")

        return "\n".join(sections)

    @staticmethod
    def _generate_metric_warnings(run: "ModelComparisonRun") -> str:
        """Generate warnings for suspicious metric values."""
        if not run.results:
            return ""

        warnings = []

        # Check for samples with answer_relevancy = 0.00
        zero_relevancy_samples = []
        for model_id, result in run.results.items():
            for sample in result.sample_results:
                if sample.metrics.get("answer_relevancy") == 0.0:
                    zero_relevancy_samples.append((model_id, sample.sample_id))

        if zero_relevancy_samples:
            warnings.append("### Metric Warnings\n")
            warnings.append(
                f"⚠️ **{len(zero_relevancy_samples)} samples** have `answer_relevancy = 0.00`. "
                "This often indicates embedding failures rather than truly irrelevant answers. "
                "Check the embedding model configuration.\n"
            )
            # Show first few affected samples
            if len(zero_relevancy_samples) <= 5:
                warnings.append("Affected samples:")
                for model, sample in zero_relevancy_samples:
                    warnings.append(f"- {sample} ({model})")
            else:
                warnings.append(f"Affected samples: {len(zero_relevancy_samples)} total")
            warnings.append("")

        return "\n".join(warnings)

    @staticmethod
    def _assemble_markdown(
        title: str,
        run: "ModelComparisonRun",
        summary_table: str,
        detailed_results: str,
        recommendations: str,
        context_stats: str = "",
        metric_warnings: str = "",
    ) -> str:
        """Assemble complete Markdown document."""
        sections = []

        # Title
        sections.append(f"# {title}\n")

        # Metadata
        sections.append("## Overview\n")
        sections.append(f"- **Run ID:** `{run.run_id}`")
        sections.append(f"- **Dataset:** {run.dataset_name}")
        sections.append(f"- **Samples:** {run.total_samples}")
        sections.append(f"- **Judge Model:** {run.judge_model}")
        sections.append(f"- **Metrics:** {', '.join(run.metrics)}")
        if run.duration_seconds:
            sections.append(f"- **Duration:** {run.duration_seconds:.1f}s")
        sections.append("")

        # Models compared
        sections.append("### Models Compared\n")
        for model in run.models:
            sections.append(f"- {model}")
        sections.append("")

        # Context stats (important for understanding metric reliability)
        if context_stats:
            sections.append(context_stats)

        # Metric warnings (flag suspicious patterns like answer_relevancy=0.00)
        if metric_warnings:
            sections.append(metric_warnings)

        # Summary table
        sections.append("## Summary\n")
        sections.append(summary_table)
        sections.append("")

        # Detailed results
        if detailed_results:
            sections.append("## Detailed Results\n")
            sections.append(detailed_results)

        # Recommendations
        if recommendations:
            sections.append(recommendations)

        # Footer
        sections.append("---\n")
        sections.append(
            f"_Generated by RAG Evaluation Pipeline on {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}_"
        )

        return "\n".join(sections)

    def get_filename(self) -> str:
        """Generate timestamped filename for upload.

        Returns:
            Filename like 'comparison-report-2026-02-13-143022.md'
        """
        timestamp = self.generated_at.strftime("%Y-%m-%d-%H%M%S")
        return f"comparison-report-{timestamp}.md"

    def save(self, path: Path) -> Path:
        """Save report to local file.

        Args:
            path: Directory to save report in.

        Returns:
            Path to saved report file.
        """
        path.mkdir(parents=True, exist_ok=True)
        filepath = path / self.get_filename()
        filepath.write_text(self.markdown_content)
        return filepath
