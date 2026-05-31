"""Vertex AI Evaluation scoring layer for per-surface golden test results.

Takes ``raw_results.json`` from a previous ``run_per_surface_eval.py``
run and re-scores each (surface, effort, model) combo using Vertex AI
``PointwiseMetric`` with surface-specific rubric criteria from
``tests/golden/rubrics.yaml``.

This replaces the pre-017 ``scripts/run_vertex_eval.py`` (removed in
commit 6c3db78).  It is **decoupled** from the runner — it consumes
a raw results file, so the agent is never re-invoked.

The evaluator runs each combo in an isolated process (``ProcessPoolExecutor``)
since Vertex AI's SDK registers per-process experiments and its auth
state is not thread-safe.

Requires the ``evaluation`` extra::

    uv sync --extra evaluation

Usage::

    uv run --env-file .env python scripts/run_vertex_eval.py \\
        --input tests/golden/results/latest/raw_results.json

    uv run --env-file .env python scripts/run_vertex_eval.py \\
        --input tests/golden/results/20260417-123456/raw_results.json \\
        --concurrency 6
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
import warnings
from datetime import UTC, datetime
from pathlib import Path

warnings.filterwarnings("ignore", category=UserWarning)
warnings.filterwarnings("ignore", category=FutureWarning)
logging.getLogger("google").setLevel(logging.ERROR)
logging.getLogger("urllib3").setLevel(logging.ERROR)
logging.getLogger("grpc").setLevel(logging.ERROR)

import yaml  # noqa: E402

_ROOT = Path(__file__).resolve().parent.parent
RUBRICS_PATH = _ROOT / "tests" / "golden" / "rubrics.yaml"

SURFACE_EMOJI = {
    "conversational_gate": "🚪",
    "agent_tool_decision": "🧠",
    "finalize_self_report": "🏁",
    "judge_grounding": "⚖️",
    "analyze_and_plan": "🪞",
}


def _load_rubrics() -> dict:
    with open(RUBRICS_PATH) as f:
        return yaml.safe_load(f) or {}


def _build_criteria_description(surface_rubric: dict) -> str:
    """Build a single criteria description string from rubric YAML.

    The resulting string is embedded verbatim into the Vertex
    ``metric_prompt_template`` so the judge model sees both the
    criteria and the 1-5 scoring ladder on every call.
    """
    criteria = surface_rubric.get("criteria", {})
    rating_rubric = surface_rubric.get("rating_rubric", {})

    parts = ["Evaluate the LLM response on these criteria:\n"]
    for name, desc in criteria.items():
        parts.append(f"- {name}: {desc}")

    parts.append("\nRating scale:")
    for score, desc in sorted(rating_rubric.items(), reverse=True):
        parts.append(f"  {score}: {desc}")

    return "\n".join(parts)


def _eval_single_combo(args: tuple) -> tuple[str, str, str, dict | None, str]:
    """Evaluate one (surface, effort, model) combo in an isolated process.

    Each worker re-imports Vertex AI and runs a fresh
    ``vertexai.init`` with a unique experiment name, so multiple
    combos don't collide on Vertex's per-experiment state.
    """
    surface, effort, model, cases, criteria_desc, metric_name, project, location = args

    import uuid

    os.environ.setdefault("GOOGLE_CLOUD_PROJECT", project)
    warnings.filterwarnings("ignore")
    logging.getLogger("google").setLevel(logging.ERROR)
    logging.getLogger("urllib3").setLevel(logging.ERROR)

    import pandas as pd
    import vertexai
    from vertexai.evaluation import EvalTask, PointwiseMetric

    short_model = model.rsplit("/", 1)[-1] if "/" in model else model
    safe_model = re.sub(r"[^a-z0-9-]", "-", short_model.lower()).strip("-")
    safe_surface = re.sub(r"[^a-z0-9-]", "-", surface.lower()).strip("-")
    uid = uuid.uuid4().hex[:6]
    experiment_name = f"{safe_surface}-{safe_model}-{effort}-{uid}"[:60]

    vertexai.init(project=project, location=location, experiment=experiment_name)

    rows = []
    for case in cases:
        prompt_data = json.dumps(case.get("expected", {}), default=str)[:500]
        response_data = json.dumps(case.get("actual", {}), default=str)[:500]
        rows.append(
            {
                "prompt": prompt_data,
                "response": response_data,
                "criteria": criteria_desc,
            }
        )

    df = pd.DataFrame(rows)
    metric = PointwiseMetric(
        metric=metric_name,
        metric_prompt_template=(
            "You are an expert LLM evaluation judge.\n\n"
            "{criteria}\n\n"
            "# Input\n{prompt}\n\n"
            "# Response\n{response}\n\n"
            "Score the response on a scale of 1-5 based on the criteria above."
        ),
    )

    try:
        eval_task = EvalTask(
            dataset=df,
            metrics=[metric],
            experiment=experiment_name,
        )
        result = eval_task.evaluate()
        return surface, effort, model, result.summary_metrics, ""
    except Exception as exc:  # noqa: BLE001
        return surface, effort, model, None, str(exc)[:200]


def run_vertex_eval(input_path: str, concurrency: int = 4) -> None:
    """Run Vertex AI PointwiseMetric scoring over raw_results.json."""
    try:
        import vertexai
    except ImportError:
        print(
            "ERROR: Vertex AI Evaluation SDK not installed.\n"
            "Install with: uv sync --extra evaluation"
        )
        sys.exit(1)

    project = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
    location = os.environ.get("GOOGLE_CLOUD_LOCATION", "europe-west4")
    if not project:
        print("ERROR: GOOGLE_CLOUD_PROJECT not set in environment.")
        sys.exit(1)

    vertexai.init(project=project, location=location)

    raw_path = Path(input_path).resolve()
    if not raw_path.exists():
        print(f"ERROR: Input file not found: {raw_path}")
        sys.exit(1)

    with open(raw_path) as f:
        raw = json.load(f)

    rubrics = _load_rubrics()
    results_dir = raw_path.parent

    combos: list[tuple[str, str, str, list[dict], str, str]] = []
    for surface in sorted(raw.keys()):
        surface_rubric = rubrics.get(surface)
        if not surface_rubric:
            print(f"  [{surface}] No rubric defined, skipping.")
            continue

        criteria_desc = _build_criteria_description(surface_rubric)
        metric_name = f"{surface}_quality"

        for effort in sorted(raw[surface].keys()):
            for model in sorted(raw[surface][effort].keys()):
                cases = raw[surface][effort][model]
                if cases:
                    combos.append((surface, effort, model, cases, criteria_desc, metric_name))

    print()
    print("  Vertex AI Evaluation (post-017)")
    print("  ──────────────────────────────────────")
    print(f"  Input:       {raw_path.name}")
    print(f"  Project:     {project}")
    print(f"  Location:    {location}")
    print(f"  Combos:      {len(combos)}")
    print(f"  Concurrency: {concurrency}")
    print(flush=True)

    pool_args = [
        (surface, effort, model, cases, criteria_desc, metric_name, project, location)
        for surface, effort, model, cases, criteria_desc, metric_name in combos
    ]
    total = len(pool_args)
    bar_start = time.monotonic()
    bar_done = 0

    def _bar_print() -> None:
        pct = 100 * bar_done / max(total, 1)
        filled = int(pct / 2.5)
        bar_str = "█" * filled + "░" * (40 - filled)
        elapsed = time.monotonic() - bar_start
        sys.stderr.write(
            f"\r  Vertex Eval |{bar_str}| {bar_done}/{total} ({pct:.0f}%) [{elapsed:.0f}s]"
        )
        sys.stderr.flush()

    _bar_print()

    from concurrent.futures import ProcessPoolExecutor, as_completed

    results: list[tuple[str, str, str, dict | None, str]] = []
    with ProcessPoolExecutor(max_workers=concurrency) as pool:
        futures = {pool.submit(_eval_single_combo, a): a for a in pool_args}
        for future in as_completed(futures):
            result = future.result()
            results.append(result)
            bar_done += 1
            _bar_print()

    sys.stderr.write("\n")
    sys.stderr.flush()

    for surface_r, effort_r, model_r, _summary_r, error_r in sorted(
        results, key=lambda r: (r[0], r[1], r[2])
    ):
        short = model_r.rsplit("/", 1)[-1] if "/" in model_r else model_r
        tag = f"{surface_r}/{effort_r}/{short}"
        if error_r:
            print(f"  ✗ {tag}: ERROR {error_r[:80]}", flush=True)
        else:
            print(f"  ✓ {tag}", flush=True)

    _save_report(results, raw_path, project, concurrency, results_dir)


def _save_report(
    results: list[tuple[str, str, str, dict | None, str]],
    raw_path: Path,
    project: str,
    concurrency: int,
    results_dir: Path,
) -> None:
    eval_data: dict[str, dict[str, dict[str, tuple[dict | None, str]]]] = {}
    for surface, effort, model, summary, error in results:
        eval_data.setdefault(surface, {}).setdefault(effort, {})[model] = (summary, error)

    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    total_combos = sum(1 for sd in eval_data.values() for ef in sd.values() for _ in ef.values())
    errors_count = sum(
        1 for sd in eval_data.values() for ef in sd.values() for _, (_, err) in ef.items() if err
    )

    lines = [
        "# 🔬 Vertex AI Rubric Evaluation Report",
        "",
        "> Generated from `raw_results.json` of a previous per-surface golden run.",
        "> Surfaces are the post-017 lean-graph LLM-driven decision points.",
        "",
        "---",
        "",
        "## 🔍 Run Overview",
        "",
        "| | |",
        "|---|---|",
        f"| **Timestamp** | `{ts}` |",
        f"| **Input** | `{raw_path.name}` |",
        f"| **Project** | `{project}` |",
        f"| **Concurrency** | `{concurrency}` |",
        f"| **Combos Evaluated** | {total_combos} |",
        f"| **Errors** | {'🔴 ' + str(errors_count) if errors_count else '🟢 0'} |",
        "",
        "---",
        "",
    ]

    for surface in sorted(eval_data.keys()):
        emoji = SURFACE_EMOJI.get(surface, "📋")
        lines.append(f"## {emoji} Surface: `{surface}`")
        lines.append("")

        has_any_data = False
        combo_rows: list[tuple[str, str, dict]] = []
        for effort in sorted(eval_data[surface].keys()):
            for model in sorted(eval_data[surface][effort].keys()):
                summary, error = eval_data[surface][effort][model]
                if error:
                    short = model.rsplit("/", 1)[-1] if "/" in model else model
                    lines.append(f"> ❌ `{short}` @ `{effort}`: {error[:100]}")
                    lines.append("")
                elif summary:
                    has_any_data = True
                    combo_rows.append((effort, model, summary))

        if has_any_data:
            all_metrics: set[str] = set()
            for _, _, s in combo_rows:
                all_metrics.update(s.keys())
            sorted_metrics = sorted(all_metrics)

            header = "| Model | Effort |"
            sep = "|---|---|"
            for m in sorted_metrics:
                header += f" {m} |"
                sep += "---:|"
            lines.append(header)
            lines.append(sep)

            for effort, model, summary in combo_rows:
                short = model.rsplit("/", 1)[-1] if "/" in model else model
                row = f"| `{short}` | `{effort}` |"
                for m in sorted_metrics:
                    val = summary.get(m)
                    if isinstance(val, float):
                        grade = "🟢" if val >= 4.0 else "🟡" if val >= 3.0 else "🔴"
                        row += f" {grade} {val:.2f} |"
                    elif val is not None:
                        row += f" {val} |"
                    else:
                        row += " - |"
                lines.append(row)
            lines.append("")

            if len(combo_rows) >= 2:
                avg_scores = []
                for effort, model, summary in combo_rows:
                    floats = [v for v in summary.values() if isinstance(v, float)]
                    avg = sum(floats) / len(floats) if floats else 0.0
                    avg_scores.append((effort, model, avg))
                best = max(avg_scores, key=lambda x: x[2])
                short = best[1].rsplit("/", 1)[-1] if "/" in best[1] else best[1]
                lines.append(
                    f"> 🏆 **Best quality**: `{short}` @ `{best[0]}` (avg score: {best[2]:.2f})"
                )
                lines.append("")

        lines.append("---")
        lines.append("")

    report_path = results_dir / "vertex_eval_report.md"
    report_path.write_text("\n".join(lines))
    print(f"\n  Saved: {report_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Vertex AI rubric evaluation on raw results")
    parser.add_argument(
        "--input",
        required=True,
        help="Path to raw_results.json from run_per_surface_eval.py",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=120,
        help="Max parallel Vertex AI experiment evaluations (default: 120)",
    )
    args = parser.parse_args()
    run_vertex_eval(args.input, args.concurrency)
