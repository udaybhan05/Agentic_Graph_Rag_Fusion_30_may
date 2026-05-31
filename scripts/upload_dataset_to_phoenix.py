#!/usr/bin/env python3
"""CLI for uploading dataset to Phoenix.

Upload curated gold dataset to Phoenix for experiment tracking
and evaluation workflows.

Usage:
    uv run python scripts/upload_dataset_to_phoenix.py
    uv run python scripts/upload_dataset_to_phoenix.py --name gold-v1
    uv run python scripts/upload_dataset_to_phoenix.py --replace
"""

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

from rich.console import Console
from rich.table import Table

from retrieval_agent.datasets.data_model import GoldenDataset, GoldSample
from retrieval_agent.datasets.phoenix_uploader import PhoenixUploader
from retrieval_agent.datasets.storage import read_samples_jsonl

console = Console()


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="Upload curated dataset to Phoenix",
    )

    parser.add_argument(
        "--gold",
        type=str,
        default="data/gold/curated.jsonl",
        help="Path to gold JSONL (default: data/gold/curated.jsonl)",
    )

    parser.add_argument(
        "--name",
        type=str,
        default=None,
        help="Dataset name in Phoenix (default: gold-dataset-{date})",
    )

    parser.add_argument(
        "--replace",
        action="store_true",
        help="Replace existing dataset with same name",
    )

    parser.add_argument(
        "--validate",
        action="store_true",
        help="Validate dataset meets success criteria before upload",
    )

    parser.add_argument(
        "--description",
        type=str,
        default=None,
        help="Dataset description",
    )

    return parser.parse_args()


async def main() -> int:
    """Main entry point."""
    args = parse_args()

    # Default dataset name with date
    dataset_name = args.name or f"gold-dataset-{datetime.now().strftime('%Y-%m-%d')}"

    console.print("\n[bold blue]Phoenix Dataset Upload[/bold blue]")
    console.print(f"Gold file: {args.gold}")
    console.print(f"Dataset name: {dataset_name}")
    console.print(f"Replace existing: {args.replace}")
    console.print()

    # Check gold file exists
    gold_path = Path(args.gold)
    if not gold_path.exists():
        console.print(f"[red]Gold file not found: {gold_path}[/red]")
        console.print("Run curation first: uv run python scripts/curate_dataset.py")
        return 1

    # Load samples
    try:
        samples = read_samples_jsonl(gold_path, GoldSample)
    except Exception as e:
        console.print(f"[red]Failed to load samples: {e}[/red]")
        return 1

    if not samples:
        console.print("[yellow]No samples found in gold file.[/yellow]")
        return 1

    # Create GoldenDataset
    dataset = GoldenDataset(
        name=dataset_name,
        samples=samples,
        description=args.description,
    )

    # Display dataset info
    table = Table(title="Dataset Summary")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="green")

    table.add_row("Total Samples", str(dataset.total_samples))
    table.add_row("Categories", str(len(dataset.category_distribution)))

    for cat, count in sorted(dataset.category_distribution.items()):
        table.add_row(f"  - {cat}", str(count))

    console.print(table)

    # Validate if requested
    if args.validate:
        console.print("\n[bold]Validating dataset...[/bold]")
        issues = dataset.validate_completeness()

        if issues:
            console.print("[yellow]Validation issues found:[/yellow]")
            for issue in issues:
                console.print(f"  - {issue}")

            confirm = console.input("\nUpload anyway? [y/N]: ")
            if confirm.lower() != "y":
                console.print("[yellow]Upload cancelled.[/yellow]")
                return 0
        else:
            console.print("[green]Dataset meets all success criteria.[/green]")

    # Upload
    console.print("\n[bold]Uploading to Phoenix...[/bold]")

    try:
        uploader = PhoenixUploader()
        dataset_id = await uploader.upload(
            dataset,
            replace_existing=args.replace,
        )

        console.print("\n[green]Successfully uploaded dataset.[/green]")
        console.print(f"Dataset ID: {dataset_id}")
        console.print("View at: http://localhost:6006/datasets")

    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        console.print("Use --replace to overwrite existing dataset.")
        return 1
    except Exception as e:
        console.print(f"[red]Upload failed: {e}[/red]")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
