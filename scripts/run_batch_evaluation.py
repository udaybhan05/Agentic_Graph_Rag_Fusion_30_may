#!/usr/bin/env python3
"""CLI for running batch evaluation on RAG traces.

Fetches traces from Phoenix, runs configured evaluators and RAGAS metrics,
and logs results back to Phoenix as annotations.

Usage:
    uv run python scripts/run_batch_evaluation.py
    uv run python scripts/run_batch_evaluation.py --hours 48
    uv run python scripts/run_batch_evaluation.py --evaluators hallucination,qa
    uv run python scripts/run_batch_evaluation.py --metrics faithfulness,answer_relevancy
    uv run python scripts/run_batch_evaluation.py --concurrency 20 --dry-run

Examples:
    # Evaluate last 24 hours with all evaluators and default RAGAS metrics
    uv run python scripts/run_batch_evaluation.py

    # Evaluate last 48 hours with specific evaluators
    uv run python scripts/run_batch_evaluation.py --hours 48 --evaluators hallucination,qa

    # Run only RAGAS metrics (no Phoenix evaluators)
    uv run python scripts/run_batch_evaluation.py --evaluators "" --metrics faithfulness,answer_relevancy

    # Dry run to see trace count without running evaluations
    uv run python scripts/run_batch_evaluation.py --dry-run
"""

import argparse
import asyncio
import os
import sys
import warnings
from datetime import UTC, datetime, timedelta

os.environ.setdefault("OBSERVABILITY__PROJECT_NAME", "retrieval-agent-eval")

# LiteLLM's Message model deletes optional fields (audio, images, reasoning_content, etc.)
# from instances after Pydantic construction. When the OpenInference LiteLLM instrumentor
# serializes responses via model_dump_json(), Pydantic's Rust serializer warns about the
# field count mismatch. This is an upstream issue in litellm + openinference-instrumentation-litellm
# and doesn't affect data integrity. See: litellm/types/utils.py Message.__init__()
warnings.filterwarnings("ignore", message="Pydantic serializer warnings")

from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

# Load .env and map Google Cloud vars to LiteLLM expected names
load_dotenv()
if os.environ.get("GOOGLE_CLOUD_PROJECT") and not os.environ.get("VERTEXAI_PROJECT"):
    os.environ["VERTEXAI_PROJECT"] = os.environ["GOOGLE_CLOUD_PROJECT"]
if os.environ.get("GOOGLE_CLOUD_LOCATION") and not os.environ.get("VERTEXAI_LOCATION"):
    os.environ["VERTEXAI_LOCATION"] = os.environ["GOOGLE_CLOUD_LOCATION"]

from retrieval_agent.evaluation.batch_runner import BatchRunner
from retrieval_agent.evaluation.config import get_eval_settings
from retrieval_agent.evaluation.data_model import EvaluationConfig
from retrieval_agent.evaluation.trace_fetcher import TraceFetcher
from retrieval_agent.observability.client import register_tracing

console = Console()


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="Run batch evaluation on RAG traces from Phoenix",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "--hours",
        type=int,
        default=24,
        help="Time window in hours (default: 24)",
    )

    parser.add_argument(
        "--project",
        type=str,
        default="retrieval-agent",
        help="Phoenix project name (default: retrieval-agent)",
    )

    parser.add_argument(
        "--evaluators",
        type=str,
        default="hallucination,qa,relevance",
        help="Comma-separated Phoenix evaluators. Valid: hallucination, qa, relevance (default: hallucination,qa,relevance). Use empty string to skip.",
    )

    parser.add_argument(
        "--metrics",
        type=str,
        default="faithfulness,answer_relevancy",
        help="Comma-separated RAGAS metrics. Valid: faithfulness, answer_relevancy, context_precision, context_recall (default: faithfulness,answer_relevancy). Use empty string to skip.",
    )

    parser.add_argument(
        "--concurrency",
        type=int,
        default=10,
        help="Max concurrent evaluations (default: 10)",
    )

    parser.add_argument(
        "--model",
        type=str,
        default=os.environ.get("LLM_MODEL", "vertex_ai/gemini-2.5-flash"),
        help="LLM model for evaluations (default: $LLM_MODEL or vertex_ai/gemini-2.5-flash)",
    )

    parser.add_argument(
        "--temperature",
        type=float,
        default=0.0,
        help="Temperature for evaluation LLMs (default: 0.0 for deterministic evals)",
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Count traces without running evaluations",
    )

    return parser.parse_args()


async def main() -> int:
    """Main entry point."""
    args = parse_args()

    # Initialize Phoenix tracing so eval pipeline spans are exported to the eval project
    eval_settings = get_eval_settings()
    register_tracing(project_name=eval_settings.eval_project_name)

    console.print("\n[bold blue]RAG Batch Evaluation[/bold blue]")
    console.print(f"Project: {args.project}")
    console.print(f"Time window: last {args.hours} hours")
    console.print(f"Evaluators: {args.evaluators or '(none)'}")
    console.print(f"Metrics: {args.metrics or '(none)'}")
    console.print()

    # Parse evaluator types
    evaluator_types = [e.strip() for e in args.evaluators.split(",") if e.strip()]

    # Parse metric types
    metric_types = [m.strip() for m in args.metrics.split(",") if m.strip()]

    # Validate evaluator types
    valid_evaluator_types = {"hallucination", "qa", "relevance"}
    invalid_evaluators = set(evaluator_types) - valid_evaluator_types
    if invalid_evaluators:
        console.print(f"[red]Invalid evaluator types: {invalid_evaluators}[/red]")
        console.print(f"Valid evaluator types: {valid_evaluator_types}")
        return 1

    # Validate metric types
    valid_metric_types = {"faithfulness", "answer_relevancy", "context_precision", "context_recall"}
    invalid_metrics = set(metric_types) - valid_metric_types
    if invalid_metrics:
        console.print(f"[red]Invalid metric types: {invalid_metrics}[/red]")
        console.print(f"Valid metric types: {valid_metric_types}")
        return 1

    # Check that at least one evaluator or metric is specified
    if not evaluator_types and not metric_types:
        console.print("[red]No evaluators or metrics specified. At least one is required.[/red]")
        return 1

    # Calculate time window
    end_time = datetime.now(UTC)
    start_time = end_time - timedelta(hours=args.hours)

    # Handle dry run
    if args.dry_run:
        console.print("[yellow]Dry run mode - counting traces only[/yellow]")
        fetcher = TraceFetcher(project_name=args.project)

        try:
            count = await fetcher.get_trace_count(start_time, end_time)
            console.print(f"\nTraces in time window: [bold]{count}[/bold]")

            if count == 0:
                console.print("[yellow]No traces found. Try widening the time window.[/yellow]")
            else:
                total_checks = len(evaluator_types) + len(metric_types)
                total_evals = count * total_checks
                console.print(f"Total evaluations to run: [bold]{total_evals}[/bold]")
                console.print(f"  ({count} traces × {total_checks} evaluators/metrics)")
                if evaluator_types:
                    console.print(f"    Phoenix evaluators: {evaluator_types}")
                if metric_types:
                    console.print(f"    RAGAS metrics: {metric_types}")

        except Exception as e:
            console.print(f"[red]Error fetching trace count: {e}[/red]")
            return 1

        return 0

    # Create config
    config = EvaluationConfig(
        time_window_hours=args.hours,
        project_name=args.project,
        phoenix_evaluators=evaluator_types,  # type: ignore
        ragas_metrics=metric_types,  # type: ignore
        concurrency=args.concurrency,
        model=args.model,
        temperature=args.temperature,
    )

    # Run batch evaluation
    console.print("[bold]Starting batch evaluation...[/bold]")

    try:
        runner = BatchRunner(config)
        batch = await runner.run()

        # Display results
        console.print()
        table = Table(title="Batch Evaluation Results")
        table.add_column("Metric", style="cyan")
        table.add_column("Value", style="green")

        table.add_row("Batch ID", batch.batch_id)
        table.add_row("Project", batch.project_name)
        table.add_row("Time Window", f"{start_time.isoformat()} to {end_time.isoformat()}")
        table.add_row("Total Traces", str(batch.total_traces))
        table.add_row("Successful Evaluations", str(batch.successful_evaluations))
        table.add_row("Failed Evaluations", str(batch.failed_evaluations))
        table.add_row("Completion Rate", f"{batch.completion_rate:.1%}")

        if batch.duration_seconds:
            table.add_row("Duration", f"{batch.duration_seconds:.1f}s")

        console.print(table)

        if batch.total_traces == 0:
            console.print("\n[yellow]No traces found in the specified time window.[/yellow]")
            console.print("Try widening the time window with --hours")
            return 0

        if batch.failed_evaluations > 0:
            console.print(
                f"\n[yellow]Warning: {batch.failed_evaluations} evaluations failed.[/yellow]"
            )
            console.print("Check logs for details.")

        console.print("\n[green]Results logged to Phoenix.[/green]")
        console.print(f"View traces at: http://localhost:6006/projects/{args.project}")

    except Exception as e:
        console.print(f"[red]Batch evaluation failed: {e}[/red]")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
