#!/usr/bin/env python3
"""Full evaluation workflow orchestrator with smart caching.

Runs the complete evaluation workflow as a single command with intelligent
skip logic that automatically detects what needs to be done.

Smart Caching:
- Documents: Skipped if local files match GCS (by size)
- Silver: Skipped if documents unchanged since generation
- Gold: Skipped if silver unchanged since curation
- Phoenix: Skipped if gold unchanged since upload

Usage:
    # Run with smart caching (default)
    uv run python scripts/eval_full.py

    # Force all steps (disable smart caching)
    uv run python scripts/eval_full.py --no-auto

    # Force specific steps
    uv run python scripts/eval_full.py --force-download
    uv run python scripts/eval_full.py --force-regenerate

    # Specify models for comparison
    uv run python scripts/eval_full.py --models "vertex_ai/gemini-2.5-flash,gpt-4o"

    # Dry run (show what would be done)
    uv run python scripts/eval_full.py --dry-run

    # Extend with post-017 per-surface rubric + optional Vertex grading
    # (opt-in; default behaviour unchanged)
    uv run python scripts/eval_full.py --with-surfaces
    uv run python scripts/eval_full.py --with-surfaces --skip-vertex
    uv run python scripts/eval_full.py --with-surfaces --surfaces conversational_gate

Exit Codes:
    0  - Success
    1  - Configuration error
    10 - Step 1 failed (download)
    15 - Step 2 failed (KB indexing)
    20 - Step 3 failed (generate)
    30 - Step 4 failed (curate)
    40 - Step 5 failed (Phoenix upload)
    50 - Step 6 failed (model comparison)
    60 - Step 7 failed (report upload)
    70 - Step 8 failed (per-surface rubric, opt-in via --with-surfaces)
    80 - Step 9 failed (Vertex grading,    opt-in via --with-surfaces)
"""

import argparse
import asyncio
import os

os.environ.setdefault("OBSERVABILITY__PROJECT_NAME", "retrieval-agent-eval")

import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn, TimeElapsedColumn

if TYPE_CHECKING:
    from retrieval_agent.evaluation.workflow_state import WorkflowManifest

# Load environment variables
load_dotenv()

console = Console()


@dataclass
class WorkflowStep:
    """A step in the evaluation workflow."""

    name: str
    description: str
    script: str
    args: list[str]
    exit_code_base: int
    skip_flag: str


@dataclass
class SmartSkipDecision:
    """Result of smart skip analysis."""

    skip: bool
    reason: str
    is_auto: bool = True  # True if decision was automatic


@dataclass
class SmartSkipFlags:
    """Smart skip decisions for all steps."""

    download: SmartSkipDecision = field(default_factory=lambda: SmartSkipDecision(False, ""))
    generate: SmartSkipDecision = field(default_factory=lambda: SmartSkipDecision(False, ""))
    curate: SmartSkipDecision = field(default_factory=lambda: SmartSkipDecision(False, ""))
    phoenix: SmartSkipDecision = field(default_factory=lambda: SmartSkipDecision(False, ""))


# Define workflow steps
WORKFLOW_STEPS = [
    WorkflowStep(
        name="Download documents",
        description="GCS → data/documents/",
        script="scripts/download_documents.py",
        args=[],
        exit_code_base=10,
        skip_flag="skip_download",
    ),
    WorkflowStep(
        name="Index to KB",
        description="Upload docs to Knowledge Base",
        script="scripts/index_documents_to_kb.py",
        args=["--wait"],
        exit_code_base=15,
        skip_flag="skip_index",
    ),
    WorkflowStep(
        name="Generate dataset",
        description="Synthetic dataset generation",
        script="scripts/generate_synthetic_dataset.py",
        args=["--docs", "data/documents/", "--output", "data/silver/generated.jsonl"],
        exit_code_base=20,
        skip_flag="skip_generate",
    ),
    WorkflowStep(
        name="Curate dataset",
        description="LLM-assisted curation",
        script="scripts/curate_dataset_llm.py",
        args=["--silver", "data/silver/generated.jsonl", "--gold", "data/gold/curated.jsonl"],
        exit_code_base=30,
        skip_flag="skip_curate",
    ),
    WorkflowStep(
        name="Upload to Phoenix",
        description="Upload dataset to Phoenix",
        script="scripts/upload_dataset_to_phoenix.py",
        args=["--gold", "data/gold/curated.jsonl", "--replace"],
        exit_code_base=40,
        skip_flag="skip_phoenix",
    ),
    WorkflowStep(
        name="Model comparison",
        description="Multi-model evaluation",
        script="scripts/run_model_comparison.py",
        args=[],  # Args added dynamically
        exit_code_base=50,
        skip_flag="skip_compare",
    ),
    WorkflowStep(
        name="Upload report",
        description="Upload to GCS",
        script="scripts/upload_report.py",
        args=[],  # Args added dynamically
        exit_code_base=60,
        skip_flag="skip_upload",
    ),
    # Opt-in steps appended via --with-surfaces. Not part of the default flow.
    # See specs/017-lean-agent-architecture/baseline/024_eval_matrix_port.md.
    WorkflowStep(
        name="Per-surface rubric",
        description="Score 5 LLM-driven surfaces",
        script="scripts/run_per_surface_eval.py",
        args=[],  # Args added dynamically (surface, models, reasoning-effort)
        exit_code_base=70,
        skip_flag="skip_surfaces",
    ),
    WorkflowStep(
        name="Vertex grading",
        description="Vertex PointwiseMetric over surface results",
        script="scripts/run_vertex_eval.py",
        args=[],  # --input added dynamically from per-surface step output
        exit_code_base=80,
        skip_flag="skip_vertex",
    ),
]

# Steps appended only when --with-surfaces is passed. Kept out of the
# default run so existing behaviour is preserved byte-for-byte.
OPTIONAL_SURFACE_STEPS = {"Per-surface rubric", "Vertex grading"}


def get_default_models() -> str:
    """Get default models from environment or evaluation.yaml config."""
    env_models = os.environ.get("COMPARISON_MODELS", "")
    if env_models:
        return env_models
    from retrieval_agent.evaluation.config import get_eval_settings

    return ",".join(get_eval_settings().models.generation)


def get_dataset_name() -> str:
    """Generate dataset name with date."""
    date_str = datetime.now().strftime("%Y-%m-%d")
    return f"gold-dataset-{date_str}"


async def analyze_smart_skip(
    dataset_name: str,
    force_download: bool,
    force_regenerate: bool,
    force_upload: bool,
    no_auto: bool,
) -> tuple[SmartSkipFlags, "WorkflowManifest"]:
    """Analyze workflow state and determine smart skip decisions.

    Args:
        dataset_name: Name of the Phoenix dataset.
        force_download: Force document download.
        force_regenerate: Force silver/gold regeneration.
        force_upload: Force Phoenix upload.
        no_auto: Disable all smart caching.

    Returns:
        Tuple of (SmartSkipFlags, WorkflowManifest).
    """
    from retrieval_agent.evaluation.workflow_state import (
        WorkflowManifest,
        WorkflowStateManager,
    )

    manager = WorkflowStateManager()
    manifest = manager.load_manifest() or WorkflowManifest.empty()
    flags = SmartSkipFlags()

    # If no_auto is set, don't skip anything
    if no_auto:
        return flags, manifest

    # Check documents
    if not force_download:
        try:
            from retrieval_agent.gcs import GCSClient, GCSConfig

            config = GCSConfig()
            async with GCSClient(config) as client:
                gcs_docs = await client.list_documents()
                in_sync, to_download, reason = await manager.check_documents_sync(
                    gcs_docs, manifest
                )
                if in_sync:
                    flags.download = SmartSkipDecision(True, reason)
                else:
                    flags.download = SmartSkipDecision(False, reason)
                    # Update manifest with current GCS state for later
                    manager.update_documents_state(manifest, gcs_docs)
        except Exception as e:
            flags.download = SmartSkipDecision(False, f"GCS check failed: {e}")

    # Check silver (only if download is being skipped)
    if flags.download.skip and not force_regenerate:
        valid, reason = manager.check_silver_valid(manifest)
        if valid:
            flags.generate = SmartSkipDecision(True, reason)

    # Check gold (only if generate is being skipped)
    if flags.generate.skip and not force_regenerate:
        valid, reason = manager.check_gold_valid(manifest)
        if valid:
            flags.curate = SmartSkipDecision(True, reason)

    # Check Phoenix (only if curate is being skipped)
    if flags.curate.skip and not force_upload:
        try:
            from retrieval_agent.datasets.phoenix_uploader import PhoenixUploader

            uploader = PhoenixUploader()
            in_sync, reason = await manager.check_phoenix_sync(uploader, dataset_name, manifest)
            if in_sync:
                flags.phoenix = SmartSkipDecision(True, reason)
        except Exception as e:
            flags.phoenix = SmartSkipDecision(False, f"Phoenix check failed: {e}")

    return flags, manifest


async def run_model_comparison_direct(
    dataset_name: str,
    models: str,
    dry_run: bool = False,
) -> tuple[bool, str]:
    """Run model comparison directly (not as subprocess) for Rich progress bar visibility.

    Args:
        dataset_name: Phoenix dataset name or local file path.
        models: Comma-separated model strings.
        dry_run: If True, show config without running.

    Returns:
        Tuple of (success, message).
    """
    import importlib.util

    # Load run_model_comparison.py as a module (scripts/ is not a package)
    script_path = Path(__file__).parent / "run_model_comparison.py"
    spec = importlib.util.spec_from_file_location("run_model_comparison", script_path)
    if spec is None or spec.loader is None:
        return False, f"Cannot load script: {script_path}"

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    # Get functions from the loaded module
    run_comparison_cmd = module.run_comparison_cmd
    get_default_judge_model = module.get_default_judge_model
    get_default_tools = module.get_default_tools

    # Parse models
    model_list = [m.strip() for m in models.split(",") if m.strip()]

    # Get defaults
    judge_model = get_default_judge_model()
    metrics = ["faithfulness", "answer_relevancy"]
    enabled_tools = get_default_tools()

    try:
        exit_code = await run_comparison_cmd(
            dataset=dataset_name,
            models=model_list,
            judge_model=judge_model,
            metrics=metrics,
            output="data/reports",
            no_upload=False,
            dry_run=dry_run,
            concurrency=5,
            agent_url=os.environ.get("RAG_AGENT_URL", "http://localhost:8005"),
            enabled_tools=enabled_tools,
        )

        if exit_code == 0:
            return True, "Completed successfully"
        elif exit_code == 3:
            return False, "All models failed"
        elif exit_code == 4:
            return True, "Completed with some model failures"
        else:
            return False, f"Exit code {exit_code}"
    except Exception as e:
        return False, f"Error: {str(e)}"


def run_step(
    step: WorkflowStep,
    extra_args: list[str] | None = None,
    dry_run: bool = False,
    stream_output: bool = True,
) -> tuple[bool, str]:
    """Run a workflow step.

    Args:
        step: The workflow step to run.
        extra_args: Additional arguments to pass.
        dry_run: If True, show command without running.
        stream_output: If True, stream stdout in real-time for progress visibility.

    Returns:
        Tuple of (success, message).
    """
    args = ["uv", "run", "python", step.script] + step.args
    if extra_args:
        args.extend(extra_args)

    if dry_run:
        return True, f"Would run: {' '.join(args)}"

    try:
        if stream_output:
            # Stream output in real-time for progress bar visibility
            process = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,  # Line buffered
            )

            stderr_lines = []
            start_time = time.time()
            timeout_seconds = 1200  # 20 minutes

            # Read stdout line by line and print in real-time
            while True:
                # Check timeout
                if time.time() - start_time > timeout_seconds:
                    process.kill()
                    process.wait()
                    return False, "Timeout after 20 minutes"

                # Check if process finished
                retcode = process.poll()
                if retcode is not None:
                    # Process finished - read any remaining stderr
                    remaining_stderr = process.stderr.read()
                    if remaining_stderr:
                        stderr_lines.append(remaining_stderr)
                    break

                # Read stdout line (non-blocking via select would be better but this works)
                line = process.stdout.readline()
                if line:
                    print(line, end="", flush=True)

            # Read remaining stdout
            for line in process.stdout:
                print(line, end="", flush=True)

            if retcode == 0:
                return True, "Completed successfully"
            else:
                error_msg = "".join(stderr_lines).strip() or "Unknown error"
                return False, f"Failed: {error_msg[:200]}"
        else:
            # Original capture mode for non-interactive steps
            result = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=1200,  # 20 minute timeout per step
            )

            if result.returncode == 0:
                return True, "Completed successfully"
            else:
                error_msg = result.stderr.strip() or result.stdout.strip() or "Unknown error"
                return False, f"Failed: {error_msg[:200]}"

    except subprocess.TimeoutExpired:
        return False, "Timeout after 20 minutes"
    except FileNotFoundError:
        return False, f"Script not found: {step.script}"
    except Exception as e:
        return False, f"Error: {str(e)}"


async def main() -> int:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Run complete evaluation workflow with smart caching.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    # Manual skip flags (backwards compatible)
    parser.add_argument(
        "--skip-download",
        action="store_true",
        help="Skip GCS document download",
    )
    parser.add_argument(
        "--skip-index",
        action="store_true",
        help="Skip KB document indexing",
    )
    parser.add_argument(
        "--skip-generate",
        action="store_true",
        help="Skip synthetic dataset generation",
    )
    parser.add_argument(
        "--skip-curate",
        action="store_true",
        help="Skip LLM curation",
    )
    parser.add_argument(
        "--skip-phoenix",
        action="store_true",
        help="Skip Phoenix dataset upload",
    )
    parser.add_argument(
        "--skip-compare",
        action="store_true",
        help="Skip model comparison",
    )
    parser.add_argument(
        "--skip-upload",
        action="store_true",
        help="Skip report upload to GCS",
    )
    parser.add_argument(
        "--skip-surfaces",
        action="store_true",
        help="Skip per-surface rubric step (only applies when --with-surfaces is set)",
    )
    parser.add_argument(
        "--skip-vertex",
        action="store_true",
        help="Skip Vertex grading step (only applies when --with-surfaces is set)",
    )

    # Opt-in: extend the workflow with the post-017 surface rubric steps.
    parser.add_argument(
        "--with-surfaces",
        action="store_true",
        help=(
            "Append the per-surface rubric step (and Vertex grading, "
            "unless --skip-vertex is set) after the standard workflow. "
            "Default behaviour is unchanged when this flag is absent."
        ),
    )
    parser.add_argument(
        "--surfaces",
        type=str,
        default="all",
        help=(
            "Which LLM surface(s) to score: 'all' or one of "
            "conversational_gate | agent_tool_decision | finalize_self_report | "
            "judge_grounding | analyze_and_plan. Only used with --with-surfaces."
        ),
    )
    parser.add_argument(
        "--reasoning-effort",
        type=str,
        default="medium",
        help=(
            "Comma-separated effort levels for the per-surface runner "
            "(e.g. 'low,medium,high'). Only used with --with-surfaces."
        ),
    )

    # Smart caching control flags
    parser.add_argument(
        "--force-download",
        action="store_true",
        help="Force document download even if in sync",
    )
    parser.add_argument(
        "--force-regenerate",
        action="store_true",
        help="Force regeneration of silver and gold datasets",
    )
    parser.add_argument(
        "--force-upload",
        action="store_true",
        help="Force Phoenix upload even if in sync",
    )
    parser.add_argument(
        "--no-auto",
        action="store_true",
        help="Disable smart caching, run all steps",
    )

    # Configuration
    parser.add_argument(
        "--models",
        "-m",
        type=str,
        default=None,
        help="Comma-separated models for comparison (default: from COMPARISON_MODELS)",
    )
    parser.add_argument(
        "--dataset-name",
        type=str,
        default=None,
        help="Phoenix dataset name (default: gold-dataset-YYYY-MM-DD)",
    )
    parser.add_argument(
        "--samples",
        type=int,
        default=100,
        help="Number of samples to generate (default: 100)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show workflow without executing",
    )

    args = parser.parse_args()

    # Get configuration
    models = args.models or get_default_models()
    dataset_name = args.dataset_name or get_dataset_name()

    # Display header
    console.print()
    console.print(
        Panel.fit(
            "[bold blue]Full Evaluation Workflow[/bold blue]",
            border_style="blue",
        )
    )
    console.print()

    # Show configuration
    console.print("  [dim]Download[/dim]   GCS → data/documents/")
    console.print("  [dim]Index[/dim]      Upload docs to KB")
    console.print("  [dim]Generate[/dim]   Synthetic dataset")
    console.print("  [dim]Curate[/dim]     LLM-assisted curation")
    console.print("  [dim]Phoenix[/dim]    Upload dataset")
    console.print("  [dim]Compare[/dim]    Multi-model evaluation")
    console.print("  [dim]Report[/dim]     Upload to GCS")
    if args.with_surfaces:
        console.print("  [dim]Surfaces[/dim]   Per-surface rubric (post-017)")
        if not args.skip_vertex:
            console.print("  [dim]Vertex[/dim]     Vertex PointwiseMetric grading")
    console.print()
    console.print(f"  [dim]Models:[/dim]    {models}")
    console.print(f"  [dim]Dataset:[/dim]   {dataset_name}")
    if not args.no_auto:
        console.print("  [dim]Mode:[/dim]      Smart caching enabled")
    else:
        console.print("  [dim]Mode:[/dim]      Manual (no smart caching)")
    console.print()

    if args.dry_run:
        console.print("[yellow]Dry run - showing workflow steps[/yellow]")
        console.print()

    # Analyze smart skip decisions
    console.print("[dim]Analyzing workflow state...[/dim]")
    try:
        smart_flags, manifest = await analyze_smart_skip(
            dataset_name,
            args.force_download,
            args.force_regenerate,
            args.force_upload,
            args.no_auto,
        )
    except Exception as e:
        console.print(f"[yellow]Smart caching disabled: {e}[/yellow]")
        from retrieval_agent.evaluation.workflow_state import WorkflowManifest

        smart_flags = SmartSkipFlags()
        manifest = WorkflowManifest.empty()

    console.print()

    # Build combined skip flags (manual OR smart)
    skip_flags = {
        "skip_download": args.skip_download or smart_flags.download.skip,
        "skip_index": args.skip_index,  # KB indexing (no smart caching yet)
        "skip_generate": args.skip_generate or smart_flags.generate.skip,
        "skip_curate": args.skip_curate or smart_flags.curate.skip,
        "skip_phoenix": args.skip_phoenix or smart_flags.phoenix.skip,
        "skip_compare": args.skip_compare,
        "skip_upload": args.skip_upload,
        "skip_surfaces": args.skip_surfaces,
        "skip_vertex": args.skip_vertex,
    }

    # Filter the workflow down to what the user actually opted into.
    # Default behaviour: the post-017 surface steps are excluded entirely,
    # preserving byte-for-byte parity with the pre-017 orchestrator.
    if args.with_surfaces:
        active_steps = list(WORKFLOW_STEPS)
    else:
        active_steps = [s for s in WORKFLOW_STEPS if s.name not in OPTIONAL_SURFACE_STEPS]

    # Map step names to smart decisions for display
    smart_decisions = {
        "Download documents": smart_flags.download,
        "Generate dataset": smart_flags.generate,
        "Curate dataset": smart_flags.curate,
        "Upload to Phoenix": smart_flags.phoenix,
    }

    # Track results
    start_time = time.time()
    results: dict[str, tuple[bool, str]] = {}
    report_path: Path | None = None
    steps_skipped_by_auto: list[str] = []

    # Prepare dynamic args for steps
    step_extra_args: dict[str, list[str]] = {
        "Generate dataset": ["--count", str(args.samples)],
        "Upload to Phoenix": ["--name", dataset_name],
        "Model comparison": ["--dataset", dataset_name, "--models", models],
    }
    if args.with_surfaces:
        step_extra_args["Per-surface rubric"] = [
            "--surface",
            args.surfaces,
            "--models",
            models,
            "--reasoning-effort",
            args.reasoning_effort,
        ]
        # Step 9's --input is resolved at runtime from step 8's output.

    # Execute workflow
    total_steps = len(active_steps)
    completed_steps = 0
    skipped_steps = 0
    # Populated after the per-surface step so the Vertex step can point
    # at the freshly-written raw_results.json. None if we haven't run
    # the per-surface step (skipped or failed).
    per_surface_raw_results: Path | None = None

    # Import state manager for updates
    from retrieval_agent.evaluation.workflow_state import WorkflowStateManager

    state_manager = WorkflowStateManager()

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        TimeElapsedColumn(),
        console=console,
        transient=not args.dry_run,
    ) as progress:
        for i, step in enumerate(active_steps, 1):
            # Check if step should be skipped
            if skip_flags.get(step.skip_flag, False):
                smart_decision = smart_decisions.get(step.name)
                console.print(f"Step {i}/{total_steps}: {step.name}")

                if smart_decision and smart_decision.skip and smart_decision.is_auto:
                    # Auto-skipped
                    console.print(
                        f"          [green]● Skipped (auto):[/green] {smart_decision.reason}"
                    )
                    steps_skipped_by_auto.append(step.name)
                else:
                    # Manually skipped
                    console.print("          [yellow]⊘ Skipped (manual)[/yellow]")

                console.print()
                skipped_steps += 1
                results[step.name] = (True, "Skipped")
                continue

            task = progress.add_task(
                f"[cyan]Step {i}/{total_steps}: {step.name}",
                total=None,
            )

            # Get extra args for this step
            extra_args = step_extra_args.get(step.name, [])

            # Special handling for Vertex grading: needs the raw_results.json
            # produced by the per-surface rubric step that ran just before it.
            if step.name == "Vertex grading":
                if per_surface_raw_results is None:
                    console.print(f"Step {i}/{total_steps}: {step.name}")
                    console.print(
                        "          [yellow]⊘ No per-surface raw_results.json to grade[/yellow]"
                    )
                    console.print()
                    skipped_steps += 1
                    results[step.name] = (True, "No per-surface output to grade")
                    progress.remove_task(task)
                    continue
                extra_args = ["--input", str(per_surface_raw_results)]

            # Special handling for report upload (needs report path)
            if step.name == "Upload report":
                # Find the latest report
                reports_dir = Path("data/reports")
                if reports_dir.exists():
                    reports = sorted(reports_dir.glob("comparison-report-*.md"))
                    if reports:
                        report_path = reports[-1]
                        extra_args = [str(report_path)]
                    else:
                        console.print(f"Step {i}/{total_steps}: {step.name}")
                        console.print("          [yellow]⊘ No report found to upload[/yellow]")
                        console.print()
                        skipped_steps += 1
                        results[step.name] = (True, "No report found")
                        progress.remove_task(task)
                        continue

            # Special handling for model comparison - call directly for Rich progress bars
            if step.name == "Model comparison":
                # Remove the spinner task - model comparison has its own progress display
                progress.remove_task(task)

                # Run model comparison directly (not as subprocess)
                # This allows Rich progress bars to render correctly
                success, message = await run_model_comparison_direct(
                    dataset_name=dataset_name,
                    models=models,
                    dry_run=args.dry_run,
                )
                results[step.name] = (success, message)
            else:
                # Run other steps as subprocess (stream output for long-running steps)
                stream_output = step.name in ("Generate dataset", "Curate dataset")
                success, message = run_step(
                    step, extra_args, args.dry_run, stream_output=stream_output
                )
                results[step.name] = (success, message)

                progress.remove_task(task)

            # Display result (skip for model comparison - it has its own output)
            if step.name != "Model comparison":
                console.print(f"Step {i}/{total_steps}: {step.name}")
            if success:
                if step.name != "Model comparison":
                    console.print(f"          [green]✓ {message}[/green]")
                completed_steps += 1

                # After a successful per-surface run, resolve the path of
                # the raw_results.json it just wrote so Vertex grading can
                # consume it. The runner writes under
                #   tests/golden/results/<run-id>/raw_results.json
                # so pick the newest run directory by mtime.
                if step.name == "Per-surface rubric" and not args.dry_run:
                    try:
                        candidates = sorted(
                            Path("tests/golden/results").glob("*/raw_results.json"),
                            key=lambda p: p.stat().st_mtime,
                            reverse=True,
                        )
                        if candidates:
                            per_surface_raw_results = candidates[0]
                            console.print(
                                f"          [dim]→ raw_results: {per_surface_raw_results}[/dim]"
                            )
                    except OSError:
                        # Best effort — Vertex step will gracefully skip if
                        # we can't find a raw_results.json.
                        pass

                # Update manifest after successful step (not dry run)
                if not args.dry_run:
                    if step.name == "Download documents":
                        # Re-list documents to get accurate state
                        try:
                            from retrieval_agent.gcs import GCSClient, GCSConfig

                            async def update_docs_state() -> None:
                                config = GCSConfig()
                                async with GCSClient(config) as client:
                                    gcs_docs = await client.list_documents()
                                    state_manager.update_documents_state(manifest, gcs_docs)

                            await update_docs_state()
                        except Exception:
                            pass  # Best effort
                    elif step.name == "Generate dataset":
                        state_manager.update_silver_state(manifest)
                    elif step.name == "Curate dataset":
                        state_manager.update_gold_state(manifest)
                    elif step.name == "Upload to Phoenix":
                        state_manager.update_phoenix_state(manifest, dataset_name)

                    # Save manifest after each successful step
                    state_manager.save_manifest(manifest)
            else:
                # Print step header if we didn't already (for model comparison)
                if step.name == "Model comparison":
                    console.print(f"Step {i}/{total_steps}: {step.name}")
                console.print(f"          [red]✗ {message}[/red]")
                console.print()
                console.print(
                    f"[red]Workflow stopped at step {i}. Exit code: {step.exit_code_base}[/red]"
                )
                console.print()
                console.print("[dim]Recovery guidance:[/dim]")
                console.print("[dim]  • Fix the issue and re-run[/dim]")
                console.print(
                    f"[dim]  • Or skip this step with --{step.skip_flag.replace('_', '-')}[/dim]"
                )
                return step.exit_code_base

            console.print()

    # Save manifest after successful workflow (not dry run)
    if not args.dry_run:
        state_manager.save_manifest(manifest)

    # Calculate elapsed time
    elapsed = time.time() - start_time
    elapsed_str = (
        f"{int(elapsed // 60)}m {int(elapsed % 60)}s" if elapsed >= 60 else f"{elapsed:.1f}s"
    )

    # Summary
    console.print("═" * 60)
    console.print()
    console.print(f"[green]Workflow complete![/green] ({elapsed_str})")
    console.print()
    console.print("Summary:")

    # Count documents (if downloaded)
    docs_dir = Path("data/documents")
    doc_count = len(list(docs_dir.glob("*.pdf"))) if docs_dir.exists() else 0
    console.print(f"  Documents:  {doc_count} files")

    # Silver/Gold sample counts from manifest
    if manifest.silver_sample_count > 0:
        console.print(f"  Silver:     {manifest.silver_sample_count} samples")
    if manifest.gold_sample_count > 0:
        console.print(f"  Gold:       {manifest.gold_sample_count} samples")

    # Dataset info
    console.print(f"  Dataset:    {dataset_name}")

    # Models
    console.print(f"  Models:     {models}")

    # Report location
    if report_path:
        console.print(f"  Report:     {report_path}")

    console.print()

    # Show smart caching savings
    if steps_skipped_by_auto:
        console.print("[dim]Smart caching saved time by skipping:[/dim]")
        for step_name in steps_skipped_by_auto:
            console.print(f"[dim]  • {step_name}[/dim]")
        console.print()

    # Links
    phoenix_url = os.environ.get("OBSERVABILITY__ENDPOINT", "http://localhost:6006")
    phoenix_url = phoenix_url.replace("/v1/traces", "")
    console.print(f"[dim]Phoenix:[/dim]   {phoenix_url}/experiments")

    console.print()

    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
