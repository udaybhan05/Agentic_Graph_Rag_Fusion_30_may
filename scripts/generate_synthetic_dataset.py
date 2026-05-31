#!/usr/bin/env python3
"""CLI for generating synthetic Q&A dataset.

Uses RAGAS TestsetGenerator to create question-answer pairs from
knowledge base documents for evaluation purposes.

Usage:
    uv run python scripts/generate_synthetic_dataset.py --docs ./knowledge_base
    uv run python scripts/generate_synthetic_dataset.py --docs ./docs --count 200
    uv run python scripts/generate_synthetic_dataset.py --docs ./docs --output data/silver/gen.jsonl

Examples:
    # Generate 200 samples from markdown files
    uv run python scripts/generate_synthetic_dataset.py --docs ./docs --count 200

    # Generate samples with custom model
    uv run python scripts/generate_synthetic_dataset.py --docs ./docs --model gpt-4o

    # Specify custom output location
    uv run python scripts/generate_synthetic_dataset.py --docs ./docs --output data/silver/custom.jsonl
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from retrieval_agent.datasets.data_model import DatasetGenerationConfig
from retrieval_agent.datasets.generator import SyntheticGenerator

# Load environment variables
load_dotenv()
if os.environ.get("GOOGLE_CLOUD_PROJECT") and not os.environ.get("VERTEXAI_PROJECT"):
    os.environ["VERTEXAI_PROJECT"] = os.environ["GOOGLE_CLOUD_PROJECT"]
if os.environ.get("GOOGLE_CLOUD_LOCATION") and not os.environ.get("VERTEXAI_LOCATION"):
    os.environ["VERTEXAI_LOCATION"] = os.environ["GOOGLE_CLOUD_LOCATION"]

console = Console()


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="Generate synthetic Q&A dataset from documents",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "--docs",
        type=str,
        required=True,
        help="Path to knowledge base documents (file or directory)",
    )

    parser.add_argument(
        "--count",
        type=int,
        default=200,
        help="Target sample count (default: 200)",
    )

    parser.add_argument(
        "--output",
        type=str,
        default="data/silver/generated.jsonl",
        help="Output JSONL path (default: data/silver/generated.jsonl)",
    )

    parser.add_argument(
        "--model",
        type=str,
        default=os.environ.get("LLM_MODEL", "vertex_ai/gemini-2.5-flash"),
        help="LLM model for generation (default: $LLM_MODEL or vertex_ai/gemini-2.5-flash)",
    )

    return parser.parse_args()


async def main() -> int:
    """Main entry point."""
    args = parse_args()

    console.print("\n[bold blue]Synthetic Dataset Generation[/bold blue]")
    console.print(f"Documents path: {args.docs}")
    console.print(f"Target count: {args.count}")
    console.print(f"Output: {args.output}")
    console.print(f"Model: {args.model}")
    console.print()

    # Validate documents path
    docs_path = Path(args.docs)
    if not docs_path.exists():
        console.print(f"[red]Documents path not found: {docs_path}[/red]")
        return 1

    # Create config
    config = DatasetGenerationConfig(
        documents_path=str(docs_path.resolve()),
        target_samples=args.count,
        output_path=args.output,
        model=args.model,
    )

    console.print("[bold]Starting dataset generation...[/bold]")
    console.print("This may take several minutes depending on document count and target size.\n")

    try:
        generator = SyntheticGenerator(config)
        samples = await generator.generate()

        if not samples:
            console.print("[yellow]No samples were generated.[/yellow]")
            console.print("Check that documents contain enough content for Q&A generation.")
            return 0

        # Display results
        console.print()
        table = Table(title="Generation Results")
        table.add_column("Metric", style="cyan")
        table.add_column("Value", style="green")

        table.add_row("Total Samples", str(len(samples)))

        # Count by difficulty
        simple = sum(1 for s in samples if s.difficulty == "simple")
        medium = sum(1 for s in samples if s.difficulty == "medium")
        complex_count = sum(1 for s in samples if s.difficulty == "complex")

        table.add_row("Simple (Single-hop)", str(simple))
        table.add_row("Medium (Multi-hop Abstract)", str(medium))
        table.add_row("Complex (Multi-hop Specific)", str(complex_count))
        table.add_row("Output File", args.output)

        console.print(table)

        # Show sample preview
        console.print("\n[bold]Sample Preview:[/bold]")
        for i, sample in enumerate(samples[:3]):
            console.print(f"\n[cyan]Sample {i+1}:[/cyan]")
            console.print(f"  Q: {sample.question[:100]}...")
            console.print(f"  A: {sample.expected_answer[:100]}...")
            console.print(f"  Difficulty: {sample.difficulty}")

        console.print(f"\n[green]Successfully generated {len(samples)} samples.[/green]")
        console.print(f"Output saved to: {args.output}")
        console.print("\nNext steps:")
        console.print("  1. Review samples: uv run python scripts/curate_dataset.py")
        console.print("  2. Upload to Phoenix: uv run python scripts/upload_dataset_to_phoenix.py")

    except FileNotFoundError as e:
        console.print(f"[red]File not found: {e}[/red]")
        return 1
    except Exception as e:
        console.print(f"[red]Generation failed: {e}[/red]")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
