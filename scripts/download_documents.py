#!/usr/bin/env python3
"""Download source documents from GCS for RAG evaluation.

Downloads source PDFs from a GCS bucket to a local directory
for use in synthetic dataset generation.

Usage:
    # Download all documents from default GCS prefix
    uv run python scripts/download_documents.py

    # List available documents without downloading
    uv run python scripts/download_documents.py --list

    # Download to custom local path
    uv run python scripts/download_documents.py --output data/custom-docs/

    # Force re-download (ignore existing files)
    uv run python scripts/download_documents.py --force

Exit Codes:
    0 - Success (all files downloaded or already exist)
    1 - Configuration error (missing bucket)
    2 - GCS connection error
    3 - Download error (partial failure)
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

import structlog
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn

# Load environment variables
load_dotenv()

console = Console()
logger = structlog.get_logger(__name__)


def format_size(size_bytes: int) -> str:
    """Format file size in human-readable format."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    else:
        return f"{size_bytes / (1024 * 1024):.1f} MB"


def format_date(dt) -> str:
    """Format datetime for display."""
    return dt.strftime("%Y-%m-%d")


async def list_documents_cmd(prefix: str | None) -> int:
    """List available documents without downloading."""
    try:
        from retrieval_agent.gcs import GCSClient, GCSConfig

        config = GCSConfig()

        console.print()
        console.print(Panel.fit(
            "[bold blue]GCS Document Listing[/bold blue]",
            border_style="blue"
        ))

        prefix_path = prefix or config.documents_prefix
        logger.info("listing_documents", bucket=config.bucket, prefix=prefix_path)
        console.print(f"  [dim]Bucket:[/dim] {config.bucket}")
        console.print(f"  [dim]Prefix:[/dim] {prefix_path}")

        with console.status("[bold]Connecting to GCS...[/bold]"):
            async with GCSClient(config) as client:
                documents = await client.list_documents(prefix=prefix)

        if not documents:
            logger.warning("no_documents_found", bucket=config.bucket, prefix=prefix_path)
            console.print("  [yellow]No documents found in bucket[/yellow]")
            return 0

        logger.info("documents_found", count=len(documents))
        console.print(f"Found [bold]{len(documents)}[/bold] documents:")

        total_size = 0
        for doc in documents:
            size_str = format_size(doc.size_bytes)
            date_str = format_date(doc.last_modified)
            console.print(f"  • {doc.filename} [dim]({size_str}, {date_str})[/dim]")
            total_size += doc.size_bytes

        console.print(f"  [dim]Total size:[/dim] {format_size(total_size)}")

        return 0

    except ValueError as e:
        logger.error("configuration_error", error=str(e))
        console.print(f"\n[red]Configuration error:[/red] {e}")
        console.print("[dim]Ensure this environment variable is set:[/dim]")
        console.print("[dim]  • GCS_BUCKET[/dim]")
        return 1

    except Exception as e:
        logger.error("gcs_connection_error", error=str(e))
        console.print(f"\n[red]GCS connection error:[/red] {e}")
        console.print("[dim]Troubleshooting:[/dim]")
        console.print("[dim]  • Run: gcloud auth application-default login[/dim]")
        console.print("[dim]  • Verify bucket exists and you have access[/dim]")
        console.print("[dim]  • Check GCS_BUCKET environment variable[/dim]")
        return 2


async def download_documents_cmd(
    output: str | None,
    prefix: str | None,
    force: bool,
) -> int:
    """Download documents from GCS."""
    try:
        from retrieval_agent.gcs import GCSClient, GCSConfig

        config = GCSConfig()

        console.print()
        console.print(Panel.fit(
            "[bold blue]GCS Document Download[/bold blue]",
            border_style="blue"
        ))

        prefix_path = prefix or config.documents_prefix
        output_path = Path(output) if output else config.local_documents_path

        logger.info("downloading_documents", bucket=config.bucket, prefix=prefix_path, output=str(output_path))
        console.print(f"  [dim]Bucket:[/dim]  {config.bucket}")
        console.print(f"  [dim]Prefix:[/dim]  {prefix_path}")
        console.print(f"  [dim]Local:[/dim]   {output_path}")

        # Create output directory
        output_path.mkdir(parents=True, exist_ok=True)

        start_time = time.time()

        async with GCSClient(config) as client:
            # List documents
            with console.status("[bold]Listing documents...[/bold]"):
                documents = await client.list_documents(prefix=prefix)

            if not documents:
                logger.warning("no_documents_found", bucket=config.bucket, prefix=prefix_path)
                console.print("  [yellow]No documents found in bucket[/yellow]")
                return 0

            logger.info("documents_found", count=len(documents))
            console.print(f"Found [bold]{len(documents)}[/bold] documents:")

            # Categorize documents
            to_download = []
            already_exist = []

            for doc in documents:
                local_path = output_path / doc.filename
                if not force and not doc.needs_download(local_path):
                    already_exist.append(doc)
                else:
                    to_download.append(doc)

            if to_download:
                logger.info(
                    "downloading_files",
                    to_download=len(to_download),
                    already_exist=len(already_exist),
                    force=force,
                )
                console.print(
                    f"Downloading [bold]{len(to_download)}[/bold] files "
                    f"([dim]{len(already_exist)} already exist[/dim])..."
                )

            # Download with progress
            downloaded_size = 0
            download_errors = []

            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
                TimeElapsedColumn(),
                console=console,
            ) as progress:
                task = progress.add_task(
                    "[cyan]Downloading...",
                    total=len(to_download) if to_download else 1,
                )

                for doc in to_download:
                    try:
                        progress.update(
                            task,
                            description=f"[cyan]{doc.filename}",
                        )
                        await client.download_document(
                            doc, output_dir=output_path, force=force
                        )
                        downloaded_size += doc.size_bytes
                        console.print(
                            f"  [green]✓[/green] {doc.filename} "
                            f"[dim]({format_size(doc.size_bytes)})[/dim]"
                        )
                    except Exception as e:
                        download_errors.append((doc.filename, str(e)))
                        console.print(
                            f"  [red]✗[/red] {doc.filename} - {e}"
                        )
                    progress.advance(task)

            # Show skipped files
            for doc in already_exist:
                console.print(
                    f"  [dim]⊘ {doc.filename} (already exists)[/dim]"
                )

            elapsed = time.time() - start_time

            # Summary
            if download_errors:
                logger.warning(
                    "download_completed_with_errors",
                    downloaded=len(to_download) - len(download_errors),
                    errors=len(download_errors),
                    elapsed_s=round(elapsed, 1),
                )
                console.print(
                    f"[yellow]Downloaded {len(to_download) - len(download_errors)} files "
                    f"({format_size(downloaded_size)}) with {len(download_errors)} errors "
                    f"in {elapsed:.1f}s[/yellow]"
                )
                return 3
            else:
                logger.info(
                    "download_completed",
                    downloaded=len(to_download),
                    size_bytes=downloaded_size,
                    elapsed_s=round(elapsed, 1),
                )
                console.print(
                    f"[green]Downloaded {len(to_download)} files "
                    f"({format_size(downloaded_size)}) in {elapsed:.1f}s[/green]"
                )
                return 0

    except ValueError as e:
        logger.error("configuration_error", error=str(e))
        console.print(f"\n[red]Configuration error:[/red] {e}")
        console.print("[dim]Ensure this environment variable is set:[/dim]")
        console.print("[dim]  • GCS_BUCKET[/dim]")
        return 1

    except ImportError as e:
        logger.error("missing_dependencies", error=str(e))
        console.print(f"\n[red]Missing dependencies:[/red] {e}")
        console.print("[dim]Install GCS dependencies with:[/dim]")
        console.print("[dim]  uv sync --extra gcs[/dim]")
        return 1

    except Exception as e:
        logger.error("gcs_connection_error", error=str(e))
        console.print(f"\n[red]GCS connection error:[/red] {e}")
        console.print("[dim]Troubleshooting:[/dim]")
        console.print("[dim]  • Run: gcloud auth application-default login[/dim]")
        console.print("[dim]  • Verify bucket exists and you have access[/dim]")
        console.print("[dim]  • Check GCS_BUCKET environment variable[/dim]")
        return 2


def main() -> int:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Download source documents from GCS for RAG evaluation.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--output",
        "-o",
        type=str,
        default=None,
        help="Local directory for downloaded files (default: data/documents/)",
    )
    parser.add_argument(
        "--prefix",
        "-p",
        type=str,
        default=None,
        help="GCS prefix path (default: from GCS_DOCUMENTS_PREFIX env var)",
    )
    parser.add_argument(
        "--list",
        "-l",
        action="store_true",
        help="List available files without downloading",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download even if local file exists",
    )

    args = parser.parse_args()

    if args.list:
        return asyncio.run(list_documents_cmd(args.prefix))
    else:
        return asyncio.run(download_documents_cmd(args.output, args.prefix, args.force))


if __name__ == "__main__":
    sys.exit(main())
