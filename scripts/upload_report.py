#!/usr/bin/env python3
"""Upload comparison report to GCS for team sharing.

Uploads a Markdown comparison report to the GCS Reports prefix.

Usage:
    # Upload specific report
    uv run python scripts/upload_report.py data/reports/comparison-report.md

    # Upload with custom GCS destination
    uv run python scripts/upload_report.py report.md --prefix "evaluation/custom/"

    # Dry run (show what would be uploaded)
    uv run python scripts/upload_report.py report.md --dry-run

Exit Codes:
    0 - Success
    1 - Configuration error
    2 - Local file not found
    3 - Upload failed
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn, TimeElapsedColumn

# Load environment variables
load_dotenv()

console = Console()


def format_size(size_bytes: int) -> str:
    """Format file size in human-readable format."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    else:
        return f"{size_bytes / (1024 * 1024):.1f} MB"


async def upload_report_cmd(
    file_path: str,
    prefix: str | None,
    dry_run: bool,
) -> int:
    """Upload a report file to GCS."""
    local_path = Path(file_path)

    # Check if file exists
    if not local_path.exists():
        console.print(f"\n[red]Error:[/red] File not found: {local_path}")
        return 2

    if not local_path.is_file():
        console.print(f"\n[red]Error:[/red] Not a file: {local_path}")
        return 2

    try:
        from retrieval_agent.gcs import GCSClient, GCSConfig

        config = GCSConfig()

        console.print()
        console.print(Panel.fit(
            "[bold blue]GCS Report Upload[/bold blue]",
            border_style="blue"
        ))
        console.print()

        prefix_path = prefix or config.reports_prefix
        remote_path = f"gs://{config.bucket}/{prefix_path}{local_path.name}"

        console.print(f"  [dim]Local:[/dim]  {local_path}")
        console.print(f"  [dim]Remote:[/dim] {remote_path}")
        console.print(f"  [dim]Size:[/dim]   {format_size(local_path.stat().st_size)}")
        console.print()

        if dry_run:
            console.print("[yellow]Dry run - no upload performed[/yellow]")
            console.print()
            console.print("Would upload:")
            console.print(f"  • {local_path.name} → {remote_path}")
            return 0

        start_time = time.time()

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            TimeElapsedColumn(),
            console=console,
        ) as progress:
            progress.add_task("[cyan]Uploading...", total=None)

            async with GCSClient(config) as client:
                result = await client.upload_report(local_path, prefix=prefix)

        elapsed = time.time() - start_time

        console.print()
        console.print(
            f"[green]✓ Uploaded successfully[/green] "
            f"({format_size(result.size_bytes)}) in {elapsed:.1f}s"
        )

        if result.web_url:
            console.print()
            console.print(f"[dim]GCS URI:[/dim] {result.web_url}")

        console.print()
        return 0

    except ValueError as e:
        console.print(f"\n[red]Configuration error:[/red] {e}")
        console.print("\n[dim]Ensure this environment variable is set:[/dim]")
        console.print("[dim]  • GCS_BUCKET[/dim]")
        return 1

    except ImportError as e:
        console.print(f"\n[red]Missing dependencies:[/red] {e}")
        console.print("\n[dim]Install GCS dependencies with:[/dim]")
        console.print("[dim]  uv sync --extra gcs[/dim]")
        return 1

    except Exception as e:
        console.print(f"\n[red]Upload failed:[/red] {e}")
        console.print("\n[dim]Troubleshooting:[/dim]")
        console.print("[dim]  • Run: gcloud auth application-default login[/dim]")
        console.print("[dim]  • Verify bucket exists and you have write access[/dim]")
        console.print("[dim]  • Check GCS_BUCKET environment variable[/dim]")
        console.print("[dim]  • Check your network connection[/dim]")
        return 3


def main() -> int:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Upload comparison report to GCS for team sharing.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "file",
        type=str,
        help="Local report file path to upload",
    )
    parser.add_argument(
        "--prefix",
        "-p",
        type=str,
        default=None,
        help="GCS destination prefix (default: from GCS_REPORTS_PREFIX env var)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be uploaded without actually uploading",
    )

    args = parser.parse_args()

    return asyncio.run(upload_report_cmd(args.file, args.prefix, args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
