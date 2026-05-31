#!/usr/bin/env python3
"""Index documents to Knowledge Base for evaluation.

This script uploads documents from `data/documents/` to the agentic-knowledge-base
service for indexing into Weaviate. This step is required before running evaluation
so the RAG agent can retrieve real context from the KB.

Prerequisites:
- Knowledge Base service running at localhost:8000 (or KB_URL env var)
- Documents downloaded to data/documents/

Usage:
    # Index all documents
    uv run python scripts/index_documents_to_kb.py

    # Dry run (show what would be uploaded)
    uv run python scripts/index_documents_to_kb.py --dry-run

    # Force re-upload (skip duplicate check)
    uv run python scripts/index_documents_to_kb.py --force

    # Specify document category
    uv run python scripts/index_documents_to_kb.py --category legal
"""

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn

load_dotenv()

console = Console()

# Supported file extensions
SUPPORTED_EXTENSIONS = {".pdf", ".txt", ".docx", ".doc", ".xlsx", ".xls"}

# Default KB URL
DEFAULT_KB_URL = "http://localhost:8000"


async def get_kb_documents(client: httpx.AsyncClient, kb_url: str) -> list[dict]:
    """Get list of documents already in KB."""
    response = await client.get(
        f"{kb_url}/api/v1/documents",
        headers={"X-User-ID": "eval-indexer"},
    )
    if response.status_code == 200:
        data = response.json()
        return data.get("documents", [])
    return []


async def upload_document(
    client: httpx.AsyncClient,
    kb_url: str,
    file_path: Path,
    category: str,
    valid_from: str,
) -> dict:
    """Upload a single document to KB.

    Returns:
        Dict with keys: success, document_id, error
    """
    try:
        with open(file_path, "rb") as f:
            files = {"file": (file_path.name, f)}
            data = {
                "documentCategory": category,
                "validFrom": valid_from,
            }
            response = await client.post(
                f"{kb_url}/api/v1/documents/upload",
                files=files,
                data=data,
                headers={"X-User-ID": "eval-indexer"},
            )

        if response.status_code in (200, 201, 202):
            result = response.json()
            # Empty JSON response typically indicates duplicate
            if not result:
                return {
                    "success": True,
                    "document_id": None,
                    "status": "duplicate",
                    "error": None,
                }
            return {
                "success": True,
                "document_id": result.get("id", "unknown"),
                "status": result.get("status", "pending"),
                "error": None,
            }
        else:
            return {
                "success": False,
                "document_id": None,
                "status": "failed",
                "error": f"HTTP {response.status_code}: {response.text[:200]}",
            }
    except Exception as e:
        return {
            "success": False,
            "document_id": None,
            "status": "error",
            "error": str(e),
        }


async def wait_for_processing(
    client: httpx.AsyncClient,
    kb_url: str,
    document_id: str,
    max_wait: int = 120,
) -> tuple[bool, str]:
    """Wait for document to finish processing.

    Returns:
        Tuple of (success, status)
    """
    start_time = time.time()
    while time.time() - start_time < max_wait:
        try:
            response = await client.get(
                f"{kb_url}/api/v1/documents/{document_id}",
                headers={"X-User-ID": "eval-indexer"},
            )
            if response.status_code == 200:
                data = response.json()
                status = data.get("status", "unknown")
                if status == "completed":
                    return True, f"completed ({data.get('chunk_count', 0)} chunks)"
                elif status == "failed":
                    return False, f"failed: {data.get('error_message', 'unknown')}"
                # Still processing, wait
                await asyncio.sleep(2)
            else:
                await asyncio.sleep(2)
        except Exception:
            await asyncio.sleep(2)

    return False, "timeout"


async def check_kb_health(client: httpx.AsyncClient, kb_url: str) -> bool:
    """Check if KB is healthy."""
    try:
        response = await client.get(f"{kb_url}/health")
        return response.status_code == 200
    except Exception:
        return False


async def main_async(
    documents_dir: Path,
    kb_url: str,
    category: str,
    valid_from: str,
    force: bool,
    dry_run: bool,
    wait: bool,
) -> int:
    """Main async entry point."""
    async with httpx.AsyncClient(timeout=120.0) as client:
        # Check KB health
        if not await check_kb_health(client, kb_url):
            console.print(f"[red]Error: KB not healthy at {kb_url}[/red]")
            console.print("[dim]Make sure agentic-knowledge-base is running[/dim]")
            return 1

        # Get list of files to upload
        files_to_upload: list[Path] = []
        for ext in SUPPORTED_EXTENSIONS:
            files_to_upload.extend(documents_dir.glob(f"*{ext}"))
            files_to_upload.extend(documents_dir.glob(f"**/*{ext}"))  # Include subdirs

        # Remove duplicates and sort
        files_to_upload = sorted(set(files_to_upload))

        if not files_to_upload:
            console.print(f"[yellow]No documents found in {documents_dir}[/yellow]")
            console.print(f"[dim]Supported formats: {', '.join(SUPPORTED_EXTENSIONS)}[/dim]")
            return 0

        console.print("[bold]KB Document Indexer[/bold]")
        console.print()
        console.print(f"  [dim]KB URL:[/dim]      {kb_url}")
        console.print(f"  [dim]Documents:[/dim]   {len(files_to_upload)} files")
        console.print(f"  [dim]Category:[/dim]    {category}")
        console.print(f"  [dim]Valid from:[/dim]  {valid_from}")
        console.print()

        if dry_run:
            console.print("[yellow]Dry run - showing files that would be uploaded:[/yellow]")
            for f in files_to_upload:
                console.print(f"  • {f.name}")
            return 0

        # Get existing documents to skip duplicates
        existing_names = set()
        if not force:
            existing_docs = await get_kb_documents(client, kb_url)
            existing_names = {doc["name"] for doc in existing_docs}
            if existing_names:
                console.print(f"[dim]Found {len(existing_names)} existing documents in KB[/dim]")

        # Upload documents
        uploaded = 0
        skipped = 0
        failed = 0
        pending_docs: list[tuple[str, Path]] = []  # (doc_id, path) for processing wait

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
            transient=True,
        ) as progress:
            for file_path in files_to_upload:
                # Check if already exists
                if file_path.name in existing_names and not force:
                    console.print(f"  [dim]⊘ Skipped (exists):[/dim] {file_path.name}")
                    skipped += 1
                    continue

                task = progress.add_task(f"Uploading {file_path.name}...", total=None)

                result = await upload_document(client, kb_url, file_path, category, valid_from)

                progress.remove_task(task)

                if result["success"]:
                    if result["status"] == "duplicate":
                        console.print(f"  [dim]⊘ Skipped (duplicate):[/dim] {file_path.name}")
                        skipped += 1
                    else:
                        console.print(
                            f"  [green]✓ Uploaded:[/green] {file_path.name} → {result['document_id'][:8]}..."
                        )
                        uploaded += 1
                        if result["document_id"] and wait:
                            pending_docs.append((result["document_id"], file_path))
                else:
                    console.print(f"  [red]✗ Failed:[/red] {file_path.name} - {result['error']}")
                    failed += 1

        # Wait for processing if requested
        if wait and pending_docs:
            console.print()
            console.print("[dim]Waiting for document processing...[/dim]")

            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                console=console,
                transient=True,
            ) as progress:
                for doc_id, file_path in pending_docs:
                    task = progress.add_task(f"Processing {file_path.name}...", total=None)
                    success, status = await wait_for_processing(client, kb_url, doc_id)
                    progress.remove_task(task)

                    if success:
                        console.print(f"  [green]✓ Processed:[/green] {file_path.name} - {status}")
                    else:
                        console.print(
                            f"  [yellow]⚠ Processing:[/yellow] {file_path.name} - {status}"
                        )

        # Summary
        console.print()
        console.print("─" * 40)
        console.print(f"  Uploaded: {uploaded}")
        console.print(f"  Skipped:  {skipped}")
        if failed > 0:
            console.print(f"  [red]Failed:   {failed}[/red]")
        console.print()

    return 0 if failed == 0 else 1


def main() -> int:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Index documents to Knowledge Base for evaluation.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--dir",
        "-d",
        type=str,
        default="data/documents",
        help="Directory containing documents (default: data/documents)",
    )
    parser.add_argument(
        "--kb-url",
        type=str,
        default=None,
        help="Knowledge Base URL (default: KB_URL env or localhost:8000)",
    )
    parser.add_argument(
        "--category",
        "-c",
        type=str,
        default="legal",
        help="Document category (default: legal)",
    )
    parser.add_argument(
        "--valid-from",
        type=str,
        default="2025-01-01",
        help="Valid from date YYYY-MM-DD (default: 2025-01-01)",
    )
    parser.add_argument(
        "--force",
        "-f",
        action="store_true",
        help="Force upload even if document exists",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be uploaded without uploading",
    )
    parser.add_argument(
        "--wait",
        "-w",
        action="store_true",
        default=True,
        help="Wait for processing to complete (default: True)",
    )
    parser.add_argument(
        "--no-wait",
        action="store_true",
        help="Don't wait for processing to complete",
    )

    args = parser.parse_args()

    # Get KB URL
    kb_url = args.kb_url or os.environ.get("KB_URL", DEFAULT_KB_URL)

    # Parse documents directory
    documents_dir = Path(args.dir)
    if not documents_dir.exists():
        console.print(f"[red]Error: Documents directory not found: {documents_dir}[/red]")
        return 1

    # Determine wait behavior
    wait = args.wait and not args.no_wait

    return asyncio.run(
        main_async(
            documents_dir=documents_dir,
            kb_url=kb_url,
            category=args.category,
            valid_from=args.valid_from,
            force=args.force,
            dry_run=args.dry_run,
            wait=wait,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
