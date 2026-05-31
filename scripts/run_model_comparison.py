#!/usr/bin/env python3
"""Run model comparison evaluation on multiple LLM models.

Compares multiple RAG generation models on the same dataset,
computing RAGAS metrics for each model.

Usage:
    # Compare default models on Phoenix dataset
    uv run python scripts/run_model_comparison.py --dataset gold-dataset-2026-02-13

    # Compare specific models
    uv run python scripts/run_model_comparison.py \
        --dataset gold-dataset-2026-02-13 \
        --models "vertex_ai/gemini-2.5-flash,gpt-4o,claude-3-5-sonnet"

    # Use local JSONL dataset
    uv run python scripts/run_model_comparison.py \
        --dataset data/gold/curated.jsonl

    # Dry run (show configuration without running)
    uv run python scripts/run_model_comparison.py --dataset test --dry-run

Exit Codes:
    0 - Success (all models evaluated)
    1 - Configuration error
    2 - Dataset not found
    3 - All models failed
    4 - Partial failure (some models failed, report generated)
"""

import argparse
import asyncio
import json
import os

os.environ.setdefault("OBSERVABILITY__PROJECT_NAME", "retrieval-agent-eval")

import sys
from pathlib import Path

from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)
from rich.table import Table

# Load environment variables
load_dotenv()

if os.environ.get("GOOGLE_CLOUD_PROJECT") and not os.environ.get("VERTEXAI_PROJECT"):
    os.environ["VERTEXAI_PROJECT"] = os.environ["GOOGLE_CLOUD_PROJECT"]
if os.environ.get("GOOGLE_CLOUD_LOCATION") and not os.environ.get("VERTEXAI_LOCATION"):
    os.environ["VERTEXAI_LOCATION"] = os.environ["GOOGLE_CLOUD_LOCATION"]

console = Console()


def get_default_models() -> list[str]:
    """Get default models from environment or evaluation.yaml config."""
    env_models = os.environ.get("COMPARISON_MODELS", "")
    if env_models:
        return [m.strip() for m in env_models.split(",") if m.strip()]
    from retrieval_agent.evaluation.config import get_eval_settings

    return get_eval_settings().models.generation


def get_default_tools() -> list[str]:
    """Get default enabled tools from environment."""
    env_tools = os.environ.get("EVALUATION_TOOLS", "")
    if env_tools:
        return [t.strip() for t in env_tools.split(",") if t.strip()]
    # Default to legal tool for retrieval
    return ["legal"]


def get_default_judge_model() -> str:
    """Get default judge model from environment or evaluation.yaml config."""
    env_judge = os.environ.get("JUDGE_MODEL", "")
    if env_judge:
        return env_judge
    from retrieval_agent.evaluation.config import get_eval_settings

    return get_eval_settings().models.judge


def check_model_availability(models: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """Check which models have required API keys configured.

    Validates that the necessary environment variables are set for each model.

    Args:
        models: List of LiteLLM model strings to check.

    Returns:
        Tuple of (available_models, skipped_models_with_reasons)
    """
    available = []
    skipped: list[tuple[str, str]] = []

    for model in models:
        model_lower = model.lower()

        if model_lower.startswith("vertex_ai/") or model_lower.startswith("gemini/"):
            # Vertex AI / Gemini - check Google Cloud config
            if os.environ.get("GOOGLE_CLOUD_PROJECT"):
                available.append(model)
            else:
                skipped.append((model, "GOOGLE_CLOUD_PROJECT not set"))

        elif model_lower.startswith("gpt-") or model_lower.startswith("openai/"):
            # OpenAI models
            if os.environ.get("OPENAI_API_KEY"):
                available.append(model)
            else:
                skipped.append((model, "OPENAI_API_KEY not set"))

        elif model_lower.startswith("claude-") or model_lower.startswith("anthropic/"):
            # Anthropic models
            if os.environ.get("ANTHROPIC_API_KEY"):
                available.append(model)
            else:
                skipped.append((model, "ANTHROPIC_API_KEY not set"))

        elif model_lower.startswith("mistral/"):
            # Mistral models
            if os.environ.get("MISTRAL_API_KEY"):
                available.append(model)
            else:
                skipped.append((model, "MISTRAL_API_KEY not set"))

        elif model_lower.startswith("groq/"):
            # Groq models
            if os.environ.get("GROQ_API_KEY"):
                available.append(model)
            else:
                skipped.append((model, "GROQ_API_KEY not set"))

        else:
            # Unknown provider - include it and let LiteLLM handle errors
            available.append(model)

    return available, skipped


def format_cost(cost: float) -> str:
    """Format cost in USD."""
    if cost < 0.01:
        return f"${cost:.4f}"
    return f"${cost:.2f}"


def format_latency(latency_ms: float) -> str:
    """Format latency in human-readable format."""
    if latency_ms < 1000:
        return f"{latency_ms:.0f}ms"
    return f"{latency_ms / 1000:.1f}s"


async def load_dataset(dataset_path: str) -> list[dict]:
    """Load dataset from Phoenix or local JSONL file.

    Args:
        dataset_path: Phoenix dataset name or local file path.

    Returns:
        List of sample dictionaries.

    Raises:
        FileNotFoundError: If local file doesn't exist.
        ValueError: If dataset format is invalid.
    """
    # Check if it's a local file
    local_path = Path(dataset_path)
    if local_path.exists():
        console.print(f"[dim]Loading local dataset: {local_path}[/dim]")
        samples = []
        with open(local_path) as f:
            for line in f:
                line = line.strip()
                if line:
                    samples.append(json.loads(line))
        return samples

    # Try loading from Phoenix
    console.print(f"[dim]Loading Phoenix dataset: {dataset_path}[/dim]")
    try:
        from phoenix.client import Client

        # Get Phoenix base URL (strip /v1/traces suffix if present)
        phoenix_url = os.environ.get(
            "OBSERVABILITY__ENDPOINT", "http://localhost:6006"
        )
        base_url = phoenix_url.replace("/v1/traces", "").rstrip("/")

        client = Client(base_url=base_url)
        dataset = client.datasets.get_dataset(dataset=dataset_path)

        if dataset is None:
            raise FileNotFoundError(f"Dataset not found: {dataset_path}")

        # Convert Phoenix dataset to list of dicts
        samples = []
        for example in dataset.examples:
            # Examples are dicts with 'input' and 'output' keys
            input_data = example.get("input", {})
            output_data = example.get("output", {})

            sample = {
                "question": input_data.get("question", input_data.get("input", "")),
                "reference_answer": output_data.get(
                    "expected_answer", output_data.get("output", output_data.get("reference_answer", ""))
                )
                if output_data
                else None,
            }
            samples.append(sample)

        return samples

    except ImportError as e:
        raise ImportError(
            "Phoenix client not installed. Install with: uv sync --extra evaluation"
        ) from e
    except Exception as e:
        raise FileNotFoundError(f"Failed to load dataset '{dataset_path}': {e}") from e


async def run_comparison_cmd(
    dataset: str,
    models: list[str],
    judge_model: str,
    metrics: list[str],
    output: str,
    no_upload: bool,
    dry_run: bool,
    concurrency: int,
    agent_url: str,
    enabled_tools: list[str] | None = None,
) -> int:
    """Run model comparison."""
    console.print()
    console.print(
        Panel.fit("[bold blue]Model Comparison[/bold blue]", border_style="blue")
    )
    console.print()

    # Check model availability
    available_models, skipped_models = check_model_availability(models)

    # Display configuration
    console.print(f"  [dim]Dataset:[/dim]  {dataset}")
    if skipped_models:
        console.print(f"  [dim]Models:[/dim]   {', '.join(available_models)}")
        console.print()
        console.print("  [yellow]⚠ Skipped models (missing API keys):[/yellow]")
        for model, reason in skipped_models:
            console.print(f"    [dim]• {model}[/dim] ({reason})")
    else:
        console.print(f"  [dim]Models:[/dim]   {', '.join(models)}")
    console.print(f"  [dim]Judge:[/dim]    {judge_model}")
    console.print(f"  [dim]Metrics:[/dim]  {', '.join(metrics)}")
    console.print(f"  [dim]Tools:[/dim]    {', '.join(enabled_tools or [])}")
    console.print()

    # Check if we have any available models
    if not available_models:
        console.print("[red]Error: No models available for comparison[/red]")
        console.print("[dim]Configure at least one of:[/dim]")
        console.print("[dim]  • GOOGLE_CLOUD_PROJECT (for vertex_ai/* models)[/dim]")
        console.print("[dim]  • OPENAI_API_KEY (for gpt-* models)[/dim]")
        console.print("[dim]  • ANTHROPIC_API_KEY (for claude-* models)[/dim]")
        return 1

    # Use only available models
    models = available_models

    if dry_run:
        console.print("[yellow]Dry run - no evaluation performed[/yellow]")
        console.print()
        console.print("Would evaluate:")
        for model in models:
            console.print(f"  • {model}")
        return 0

    # Load dataset
    try:
        samples = await load_dataset(dataset)
        console.print(f"Loaded [bold]{len(samples)}[/bold] samples")
        console.print()
    except FileNotFoundError as e:
        console.print(f"[red]Dataset not found:[/red] {e}")
        return 2
    except Exception as e:
        console.print(f"[red]Failed to load dataset:[/red] {e}")
        return 2

    if not samples:
        console.print("[yellow]Dataset is empty[/yellow]")
        return 2

    # Import evaluation module
    try:
        from retrieval_agent.evaluation.model_comparison import run_model_comparison
    except ImportError as e:
        console.print(f"[red]Missing dependencies:[/red] {e}")
        console.print("[dim]Install with: uv sync --extra evaluation[/dim]")
        return 1

    # Run comparison
    console.print("Running evaluations...")
    console.print()

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
        console=console,
    ) as progress:
        # Create tasks for each model with two phases
        gen_tasks: dict[str, int] = {}
        metric_tasks: dict[str, int] = {}
        total_metric_evals = len(samples) * len(metrics)

        for model in models:
            gen_tasks[model] = progress.add_task(
                f"[cyan]{model} (generating)", total=len(samples)
            )
            metric_tasks[model] = progress.add_task(
                f"[cyan]{model} (scoring)",
                total=total_metric_evals,
                visible=False,  # Hidden until generation completes
            )

        def on_progress_update(
            model_id: str, phase: str, completed: int, total: int
        ) -> None:
            """Handle progress updates for both phases."""
            if phase == "generation":
                progress.update(gen_tasks[model_id], completed=completed)
                # Switch to metrics phase when generation completes
                if completed >= total:
                    # Force refresh to show final count before hiding
                    progress.refresh()
                    progress.update(gen_tasks[model_id], visible=False)
                    progress.update(metric_tasks[model_id], visible=True)
            elif phase == "metrics":
                progress.update(metric_tasks[model_id], completed=completed)
                # Hide metrics task when done
                if completed >= total:
                    progress.refresh()
                    progress.update(metric_tasks[model_id], visible=False)

        # Run with progress updates
        async def run_with_progress():
            return await run_model_comparison(
                dataset=samples,
                models=models,
                metrics=metrics,
                judge_model=judge_model,
                agent_url=agent_url,
                concurrency=concurrency,
                on_progress=lambda **kw: on_progress_update(
                    kw["model_id"], kw["phase"], kw["completed"], kw["total"]
                ),
                enabled_tools=enabled_tools,
            )

        result = await run_with_progress()

    console.print()

    # Display results table
    table = Table(title="Comparison Results", show_header=True, header_style="bold")
    table.add_column("Model", style="cyan")

    # Add metric columns
    for metric in metrics:
        table.add_column(metric.replace("_", " ").title(), justify="center")

    table.add_column("Avg Latency", justify="right")
    table.add_column("Total Cost", justify="right")
    table.add_column("Errors", justify="center")

    # Add rows for each model
    for model_id, model_result in result.results.items():
        row = [model_id]

        # Add metric scores
        for metric in metrics:
            score = model_result.metrics.get(metric, 0.0)
            row.append(f"{score:.2f}")

        row.append(format_latency(model_result.avg_latency_ms))
        row.append(format_cost(model_result.total_cost_usd))

        error_str = str(model_result.error_count)
        if model_result.error_count > 0:
            error_str = f"[red]{error_str}[/red]"
        row.append(error_str)

        table.add_row(*row)

    console.print(table)
    console.print()

    # Generate report
    output_path = Path(output)
    output_path.mkdir(parents=True, exist_ok=True)

    from retrieval_agent.evaluation.comparison_report import ComparisonReport

    try:
        report = ComparisonReport.from_comparison_run(result)
        report_path = report.save(output_path)
        console.print(f"[green]Report saved:[/green] {report_path}")
    except Exception as e:
        console.print(f"[yellow]Report generation failed:[/yellow] {e}")
        report_path = None

    # Log to Phoenix
    try:
        from retrieval_agent.evaluation.model_comparison import log_comparison_to_phoenix

        await log_comparison_to_phoenix(result)
        console.print("[dim]Results logged to Phoenix[/dim]")
    except Exception as e:
        console.print(f"[dim]Phoenix logging skipped: {e}[/dim]")

    # Upload report if requested
    if not no_upload and report_path:
        try:
            from retrieval_agent.gcs import GCSClient, GCSConfig

            config = GCSConfig()
            if config.is_configured():
                async with GCSClient(config) as client:
                    upload_result = await client.upload_report(report_path)
                    console.print(f"[dim]GCS URL:[/dim] gs://{config.bucket}/{config.reports_prefix}{report_path.name}")
        except Exception as e:
            console.print(f"[dim]GCS upload skipped: {e}[/dim]")

    console.print()

    # Summary
    if result.duration_seconds:
        console.print(f"Completed in {result.duration_seconds:.1f}s")

    # Return code based on results
    if result.status == "failed":
        return 3
    elif result.failed_models:
        return 4
    else:
        return 0


def main() -> int:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Run model comparison evaluation on multiple LLM models.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--dataset",
        "-d",
        type=str,
        required=True,
        help="Phoenix dataset name or local JSONL file path",
    )
    parser.add_argument(
        "--models",
        "-m",
        type=str,
        default=None,
        help="Comma-separated LiteLLM model strings (default: from COMPARISON_MODELS env var)",
    )
    parser.add_argument(
        "--judge-model",
        "-j",
        type=str,
        default=None,
        help="Model for evaluation judgments (default: from JUDGE_MODEL env var)",
    )
    parser.add_argument(
        "--metrics",
        type=str,
        default="faithfulness,answer_relevancy",
        help="Comma-separated RAGAS metrics (default: faithfulness,answer_relevancy)",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=str,
        default="data/reports",
        help="Output directory for report (default: data/reports)",
    )
    parser.add_argument(
        "--no-upload",
        action="store_true",
        help="Skip GCS upload",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show configuration without running evaluation",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=5,
        help="Max concurrent evaluations (default: 5)",
    )
    parser.add_argument(
        "--agent-url",
        type=str,
        default="http://localhost:8005",
        help="RAG agent URL (default: http://localhost:8005)",
    )
    parser.add_argument(
        "--tools",
        "-t",
        type=str,
        default=None,
        help="Comma-separated tool names to enable for retrieval (default: from EVALUATION_TOOLS env var or 'legal')",
    )

    args = parser.parse_args()

    # Register Phoenix tracing for observability
    try:
        from retrieval_agent.observability.client import register_tracing

        register_tracing()
    except Exception:
        pass  # Tracing is optional

    # Parse models
    if args.models:
        models = [m.strip() for m in args.models.split(",") if m.strip()]
    else:
        models = get_default_models()

    # Get judge model
    judge_model = args.judge_model or get_default_judge_model()

    # Parse metrics
    metrics = [m.strip() for m in args.metrics.split(",") if m.strip()]

    # Parse tools
    if args.tools:
        enabled_tools = [t.strip() for t in args.tools.split(",") if t.strip()]
    else:
        enabled_tools = get_default_tools()

    return asyncio.run(
        run_comparison_cmd(
            dataset=args.dataset,
            models=models,
            judge_model=judge_model,
            metrics=metrics,
            output=args.output,
            no_upload=args.no_upload,
            dry_run=args.dry_run,
            concurrency=args.concurrency,
            agent_url=args.agent_url,
            enabled_tools=enabled_tools,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
