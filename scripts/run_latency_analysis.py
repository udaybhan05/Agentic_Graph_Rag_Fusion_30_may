"""Latency analysis runner — deterministic stats + LLM-generated narrative.

Consumes a finished per-surface-eval run directory (the one that already
contains ``raw_results.json`` + ``summaries.json`` + ``consolidated.md`` +
``judge_summary.md``) and emits an executive-style ``latency_analysis.md``
**into the same directory**.

Shape deliberately mirrors ``scripts/run_per_surface_eval.py`` so the
generated file slots in next to ``consolidated.md`` / ``judge_summary.md``:

* Layer 1 — deterministic latency roll-up (p50 / p90 / p95 / p99, tool-call
  dispersion, hybrid-architecture total, worst N cases).
* Layer 2 — LLM-as-judge narrative layered on top, opinionated, emoji-rich,
  matching the same voice as ``_generate_llm_judge_report``.

Usage::

    # Analyse the most recent run
    uv run --env-file .env python scripts/run_latency_analysis.py

    # Analyse a specific run directory
    uv run --env-file .env python scripts/run_latency_analysis.py \\
        --run-dir tests/golden/results/20260417-102605

    # Skip the LLM narrative (stats only — no Vertex/OpenAI/etc calls)
    uv run --env-file .env python scripts/run_latency_analysis.py \\
        --run-dir tests/golden/results/20260417-102605 --skip-llm

The resulting ``latency_analysis.md`` lives with the raw data on purpose —
each run is a self-contained artifact. Historical snapshots belong on the
filesystem (or in object storage), not in ``docs/``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# ── Constants (mirrored from run_per_surface_eval.py for a consistent voice) ──

SURFACE_EMOJI: dict[str, str] = {
    "conversational_gate": "🚪",
    "agent_tool_decision": "🤖",
    "finalize_self_report": "🏁",
    "judge_grounding": "⚖️",
    "analyze_and_plan": "🧠",
}

SURFACE_ORDER: list[str] = [
    "conversational_gate",
    "agent_tool_decision",
    "finalize_self_report",
    "judge_grounding",
    "analyze_and_plan",
]


def _short_model(model: str) -> str:
    return model.rsplit("/", 1)[-1] if "/" in model else model


def _pct(xs: list[float], p: float) -> float:
    """Linear-interpolation percentile (matches numpy's default).

    For small samples nearest-rank collapses p90 and p95 onto the same
    index; the interpolated form distinguishes them correctly.
    """
    if not xs:
        return 0.0
    s = sorted(xs)
    if len(s) == 1:
        return s[0]
    idx = p * (len(s) - 1)
    lo = int(idx)
    hi = min(lo + 1, len(s) - 1)
    frac = idx - lo
    return s[lo] + (s[hi] - s[lo]) * frac


def _fmt_ms(v: float) -> str:
    return f"{v:,.0f}ms"


# ── Data model ──────────────────────────────────────────────────────────────


@dataclass(slots=True)
class LatencyCell:
    """Latency stats for one (surface, effort, model) cell."""

    surface: str
    effort: str
    model: str
    n: int
    avg_ms: float
    p50_ms: float
    p90_ms: float
    p95_ms: float
    p99_ms: float
    min_ms: float
    max_ms: float
    stdev_ms: float
    avg_tool_calls: float
    p95_tool_calls: float
    pass_rate: float
    rubric_overall: float
    latencies: list[float] = field(default_factory=list)


@dataclass(slots=True)
class WorstCase:
    surface: str
    effort: str
    model: str
    case_id: str
    latency_ms: float
    passed: bool
    tool_calls_made: int | None


# ── Layer 1 — deterministic rollup ───────────────────────────────────────────


def _compute_cells(raw: dict[str, Any]) -> list[LatencyCell]:
    cells: list[LatencyCell] = []
    for surface, by_effort in raw.items():
        for effort, by_model in by_effort.items():
            for model, cases in by_model.items():
                if not isinstance(cases, list) or not cases:
                    continue
                lats = [float(c.get("latency_ms") or 0.0) for c in cases]
                lats = [x for x in lats if x > 0]
                if not lats:
                    continue
                n = len(lats)
                mean = sum(lats) / n
                var = sum((x - mean) ** 2 for x in lats) / n if n > 1 else 0.0
                stdev = var**0.5

                tool_calls = [
                    int(c.get("actual", {}).get("tool_calls_made") or 0)
                    for c in cases
                    if isinstance(c.get("actual"), dict)
                ]
                avg_tc = sum(tool_calls) / len(tool_calls) if tool_calls else 0.0
                p95_tc = float(_pct([float(x) for x in tool_calls], 0.95)) if tool_calls else 0.0

                passed = sum(1 for c in cases if c.get("passed"))
                rubrics = [float(c.get("rubric_overall") or 0.0) for c in cases]
                rubrics = [x for x in rubrics if x > 0]
                rubric_overall = sum(rubrics) / len(rubrics) if rubrics else 0.0

                cells.append(
                    LatencyCell(
                        surface=surface,
                        effort=effort,
                        model=model,
                        n=n,
                        avg_ms=mean,
                        p50_ms=_pct(lats, 0.50),
                        p90_ms=_pct(lats, 0.90),
                        p95_ms=_pct(lats, 0.95),
                        p99_ms=_pct(lats, 0.99),
                        min_ms=min(lats),
                        max_ms=max(lats),
                        stdev_ms=stdev,
                        avg_tool_calls=avg_tc,
                        p95_tool_calls=p95_tc,
                        pass_rate=passed / n,
                        rubric_overall=rubric_overall,
                        latencies=sorted(lats),
                    )
                )
    return cells


def _worst_cases(raw: dict[str, Any], limit: int) -> list[WorstCase]:
    flat: list[WorstCase] = []
    for surface, by_effort in raw.items():
        for effort, by_model in by_effort.items():
            for model, cases in by_model.items():
                if not isinstance(cases, list):
                    continue
                for c in cases:
                    lat = float(c.get("latency_ms") or 0.0)
                    if lat <= 0:
                        continue
                    actual = c.get("actual") if isinstance(c.get("actual"), dict) else {}
                    flat.append(
                        WorstCase(
                            surface=surface,
                            effort=effort,
                            model=model,
                            case_id=str(c.get("case_id") or "?"),
                            latency_ms=lat,
                            passed=bool(c.get("passed")),
                            tool_calls_made=(
                                int(actual.get("tool_calls_made"))
                                if actual.get("tool_calls_made") is not None
                                else None
                            ),
                        )
                    )
    flat.sort(key=lambda w: w.latency_ms, reverse=True)
    return flat[:limit]


# ── Markdown rendering ──────────────────────────────────────────────────────


def _sorted_surfaces(cells: list[LatencyCell]) -> list[str]:
    present = {c.surface for c in cells}
    ordered = [s for s in SURFACE_ORDER if s in present]
    ordered.extend(sorted(present - set(ordered)))
    return ordered


def _hybrid_pick_per_surface(cells: list[LatencyCell]) -> dict[str, LatencyCell]:
    """Pick the best (pass_rate, rubric, -avg_latency) cell per surface."""
    picks: dict[str, LatencyCell] = {}
    for c in cells:
        current = picks.get(c.surface)
        score = (c.pass_rate, c.rubric_overall, -c.avg_ms)
        if current is None or score > (current.pass_rate, current.rubric_overall, -current.avg_ms):
            picks[c.surface] = c
    return picks


def _render_deterministic(
    run_id: str,
    cells: list[LatencyCell],
    worst: list[WorstCase],
    overall_total_cases: int,
    overall_passed: int,
) -> str:
    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    surfaces = _sorted_surfaces(cells)
    models = sorted({c.model for c in cells})
    efforts = sorted({c.effort for c in cells})
    overall_pct = 100 * overall_passed / max(overall_total_cases, 1)

    # Aggregate across cells for the headline
    all_lats = [x for c in cells for x in c.latencies]
    headline_avg = sum(all_lats) / len(all_lats) if all_lats else 0.0
    headline_p50 = _pct(all_lats, 0.50)
    headline_p95 = _pct(all_lats, 0.95)
    headline_p99 = _pct(all_lats, 0.99)

    hybrid = _hybrid_pick_per_surface(cells)
    hybrid_total_ms = sum(h.avg_ms for h in hybrid.values())

    lines: list[str] = []
    lines += [
        "# 📈 Latency Analysis Report",
        "",
        "> Deterministic latency roll-up for a single per-surface eval run.",
        "> Layered with an LLM-generated narrative below for executive review.",
        "",
        "---",
        "",
        "## 🔍 Run Overview",
        "",
        "| | |",
        "|---|---|",
        f"| **Run ID** | `{run_id}` |",
        f"| **Generated** | `{ts}` |",
        f"| **Surfaces** | {', '.join(f'`{s}`' for s in surfaces)} |",
        f"| **Models** | {', '.join(f'`{_short_model(m)}`' for m in models)} |",
        f"| **Effort Levels** | {', '.join(f'`{e}`' for e in efforts)} |",
        f"| **Total Cases** | {overall_total_cases:,} |",
        f"| **Overall Pass Rate** | **{overall_passed}/{overall_total_cases} ({overall_pct:.0f}%)** |",
        f"| **Global Avg Latency** | **{_fmt_ms(headline_avg)}** |",
        f"| **Global P50 / P95 / P99** | {_fmt_ms(headline_p50)} / {_fmt_ms(headline_p95)} / {_fmt_ms(headline_p99)} |",
        "",
        "---",
        "",
        "## ⏱️ Latency Matrix (by surface)",
        "",
    ]

    for surface in surfaces:
        emoji = SURFACE_EMOJI.get(surface, "📋")
        cells_here = [c for c in cells if c.surface == surface]
        if not cells_here:
            continue
        cells_here.sort(key=lambda c: (c.effort, _short_model(c.model)))

        lines.append(f"### {emoji} `{surface}`")
        lines.append("")
        lines.append(
            "| Model | Effort | N | Avg | P50 | P90 | P95 | P99 | Min | Max | σ | Avg Tools |"
        )
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for c in cells_here:
            lines.append(
                f"| `{_short_model(c.model)}` | `{c.effort}` | {c.n} "
                f"| {_fmt_ms(c.avg_ms)} | {_fmt_ms(c.p50_ms)} | {_fmt_ms(c.p90_ms)} "
                f"| {_fmt_ms(c.p95_ms)} | {_fmt_ms(c.p99_ms)} "
                f"| {_fmt_ms(c.min_ms)} | {_fmt_ms(c.max_ms)} "
                f"| {_fmt_ms(c.stdev_ms)} | {c.avg_tool_calls:.1f} |"
            )

        # Speed vs quality picks for this surface
        fastest = min(cells_here, key=lambda c: c.avg_ms)
        best = max(cells_here, key=lambda c: (c.pass_rate, c.rubric_overall, -c.avg_ms))
        lines.append("")
        lines.append(
            f"> ⚡ **Fastest**: `{_short_model(fastest.model)}` @ `{fastest.effort}` — "
            f"avg {_fmt_ms(fastest.avg_ms)}, p95 {_fmt_ms(fastest.p95_ms)}, "
            f"pass {fastest.pass_rate * 100:.0f}%"
        )
        lines.append(">")
        lines.append(
            f"> 🏆 **Quality winner**: `{_short_model(best.model)}` @ `{best.effort}` — "
            f"avg {_fmt_ms(best.avg_ms)}, p95 {_fmt_ms(best.p95_ms)}, "
            f"pass {best.pass_rate * 100:.0f}%, rubric {best.rubric_overall:.1f}/5"
        )
        lines.append("")
        lines.append("---")
        lines.append("")

    # Hybrid total
    lines += [
        "## 🎯 Hybrid Architecture Cost",
        "",
        "Picking the quality winner per surface (same tie-breaker as",
        "`consolidated.md`) and summing average latency gives a worst-case",
        "sequential estimate — useful as an upper bound while the graph",
        "still runs some of these surfaces serially.",
        "",
        "| Surface | Model | Effort | Pass | Rubric | Avg | P50 | P95 |",
        "|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for surface in surfaces:
        h = hybrid.get(surface)
        if h is None:
            continue
        emoji = SURFACE_EMOJI.get(surface, "📋")
        lines.append(
            f"| {emoji} `{surface}` | `{_short_model(h.model)}` | `{h.effort}` "
            f"| {h.pass_rate * 100:.0f}% | {h.rubric_overall:.1f}/5 "
            f"| {_fmt_ms(h.avg_ms)} | {_fmt_ms(h.p50_ms)} | {_fmt_ms(h.p95_ms)} |"
        )
    lines.append("")
    lines.append(
        f"> 📐 **Sequential upper bound**: **{_fmt_ms(hybrid_total_ms)}** "
        f"({hybrid_total_ms / 1000:.1f}s) summed across all surfaces."
    )
    lines.append("")
    lines.append("---")
    lines.append("")

    # Worst cases
    if worst:
        lines += [
            "## 🐢 Slowest Individual Cases",
            "",
            "| # | Surface | Model | Effort | Case | Latency | Passed | Tool calls |",
            "|---:|---|---|---|---|---:|---:|---:|",
        ]
        for i, w in enumerate(worst, 1):
            emoji = SURFACE_EMOJI.get(w.surface, "📋")
            passed_cell = "✅" if w.passed else "❌"
            tc_cell = str(w.tool_calls_made) if w.tool_calls_made is not None else "—"
            lines.append(
                f"| {i} | {emoji} `{w.surface}` | `{_short_model(w.model)}` "
                f"| `{w.effort}` | `{w.case_id}` | {_fmt_ms(w.latency_ms)} "
                f"| {passed_cell} | {tc_cell} |"
            )
        lines.append("")
        lines.append("---")
        lines.append("")

    return "\n".join(lines)


# ── Layer 2 — LLM-generated narrative ────────────────────────────────────────


_TABLE_SEP_RE = re.compile(r"^\s*\|[\s:\-|]+$")


def _sanitize_markdown(text: str) -> str:
    """Defensive cleanup of LLM-generated markdown.

    Some models (Gemini especially) occasionally emit absurdly long hyphen
    runs inside a table separator row — renders fine but looks broken in
    the raw file. We normalise any separator row to a tidy ``:---:`` form
    while preserving the column count inferred from the header row above.
    """

    lines = text.splitlines()
    for i, line in enumerate(lines):
        if not _TABLE_SEP_RE.match(line):
            continue
        # Only rewrite if it's suspiciously long (>200 chars) — otherwise trust it.
        if len(line) <= 200:
            continue
        # Infer column count from the nearest preceding non-blank line
        # that looks like a table header.
        header = ""
        for j in range(i - 1, -1, -1):
            prev = lines[j].strip()
            if not prev:
                break
            if prev.startswith("|") and prev.endswith("|"):
                header = prev
                break
        if not header:
            continue
        cols = header.strip().strip("|").split("|")
        if not cols:
            continue
        # Preserve original alignment intent when obvious (first char of original
        # cell), default to centred.
        original_cells = [c.strip() for c in line.strip().strip("|").split("|")]
        rebuilt: list[str] = []
        for idx in range(len(cols)):
            orig = original_cells[idx] if idx < len(original_cells) else ""
            left = orig.startswith(":")
            right = orig.endswith(":")
            if left and right:
                rebuilt.append(":---:")
            elif right:
                rebuilt.append("---:")
            elif left:
                rebuilt.append(":---")
            else:
                rebuilt.append("---")
        lines[i] = "| " + " | ".join(rebuilt) + " |"
    return "\n".join(lines)


async def _generate_llm_narrative(
    deterministic: str,
    cells: list[LatencyCell],
    worst: list[WorstCase],
    judge_model: str,
) -> str:
    """LLM-as-judge layer. Mirrors the pattern in
    ``run_per_surface_eval._generate_llm_judge_report`` so tone/format
    stay consistent across the whole results bundle.
    """

    import litellm

    # Compact structured summary for the prompt so the model does not have
    # to re-derive numbers from the markdown tables.
    compact: list[dict[str, Any]] = []
    for c in cells:
        compact.append(
            {
                "surface": c.surface,
                "effort": c.effort,
                "model": _short_model(c.model),
                "n": c.n,
                "avg_ms": round(c.avg_ms, 1),
                "p50_ms": round(c.p50_ms, 1),
                "p95_ms": round(c.p95_ms, 1),
                "p99_ms": round(c.p99_ms, 1),
                "stdev_ms": round(c.stdev_ms, 1),
                "avg_tool_calls": round(c.avg_tool_calls, 2),
                "pass_rate": round(c.pass_rate, 3),
                "rubric_overall": round(c.rubric_overall, 2),
            }
        )

    worst_lines = [
        f"[{w.surface}/{w.effort}] {_short_model(w.model)} / {w.case_id}: "
        f"{w.latency_ms:.0f}ms (pass={w.passed}, tool_calls={w.tool_calls_made})"
        for w in worst
    ]
    worst_text = "\n".join(worst_lines) or "(none)"

    user_prompt = (
        "You are a senior ML/performance engineer writing an executive latency "
        "analysis for technical leadership.\n"
        "The audience already has the deterministic stats — your job is to add "
        "opinionated interpretation.\n\n"
        "FORMAT REQUIREMENTS:\n"
        "- Emojis for scannability (⏱️ 🚀 ⚠️ 🔴 🟡 🟢 💡 🎯 ⚡ 🧠 🪞 ✅ 🏁 🚪 🤖 ⚖️ 🐢 📈 etc.)\n"
        "- Blockquotes (>) for callouts\n"
        "- Horizontal rules (---) between major sections\n"
        "- Bold the most important numbers\n"
        "- No walls of text — keep each block scannable\n\n"
        "CONTEXT: Five LLM-driven surfaces of a lean retrieval-agent graph:\n"
        "1. `conversational_gate` — binary conversational-vs-substantive classifier\n"
        "2. `agent_tool_decision` — the main agent LLM's tool-vs-direct routing\n"
        "3. `finalize_self_report` — the agent's own grounding/confidence envelope\n"
        "4. `judge_grounding` — a parallel judge over (question, answer, tool trace)\n"
        "5. `analyze_and_plan` — the agent's strategic reasoning tool\n\n"
        "REQUIRED SECTIONS (use these exact headings):\n\n"
        "# ⏱️ Latency Executive Summary\n"
        "3 sentences: the headline p50/p95 numbers, the single worst bottleneck, "
        "and the main takeaway.\n\n"
        "---\n\n"
        "# 🔥 Top Bottlenecks\n"
        "Rank the 3 highest-impact latency contributors. For each: which "
        "(surface, model, effort), how bad (cite avg + p95), and **why** you "
        "think it is slow (reasoning effort? tool fan-out? model? prompt size?).\n\n"
        "---\n\n"
        "# ⚡ Speed vs Quality Trade-offs\n"
        "For each surface, state the fastest cell, the quality winner, and a "
        "single recommendation (lean one way, lean the other, or split).\n\n"
        "---\n\n"
        "# 🎯 Recommended Latency-Tuned Hybrid\n"
        "One-line per surface: model, effort, justification. Close with the "
        "expected end-to-end latency (sum of chosen avgs) and call out any risky "
        "p95 outliers.\n\n"
        "---\n\n"
        "# 🧪 Variance & Tail-Risk\n"
        "Where is σ or p99 > 2× the median? Flag those surfaces as tail-heavy "
        "and suggest a mitigation (timeouts, retries, streaming, caching, "
        "tool-call budget).\n\n"
        "---\n\n"
        "# 🚀 Next Steps\n"
        "3-5 prioritised, concrete latency actions. Every recommendation must "
        "cite exact numbers from the data.\n\n"
        "CRITICAL: Be opinionated. No hedging. Reference specific case IDs "
        "from the slow-case list when discussing bottlenecks.\n\n"
        "MARKDOWN HYGIENE (strict):\n"
        "- Table separator rows MUST use the minimal form `| :--- | :--- | ... |` "
        "— NEVER emit long dash runs (no separator cell longer than ~10 dashes).\n"
        "- Every table must include at least one data row after the separator.\n"
        "- No column in any cell should exceed ~120 characters.\n"
        "- Never repeat the same character more than 15 times in a row.\n\n"
        f"=== COMPACT LATENCY STATS (one row per cell) ===\n"
        f"{json.dumps(compact, indent=2)}\n\n"
        f"=== DETERMINISTIC REPORT (for context) ===\n{deterministic}\n\n"
        f"=== SLOWEST CASES ===\n{worst_text}\n"
    )

    vertex_kwargs: dict[str, Any] = {}
    if judge_model.startswith("vertex_ai/"):
        vertex_kwargs["vertex_project"] = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
        vertex_kwargs["vertex_location"] = os.environ.get(
            "GENERATION__GOOGLE__LOCATION", "europe-west1"
        )

    is_claude = "claude" in judge_model.lower()
    temp = 1.0 if is_claude else 0.2

    try:
        response = await litellm.acompletion(
            model=judge_model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a senior ML/performance engineer writing executive "
                        "latency reports. Your reports are crisp, visual, emoji-rich, "
                        "and opinionated. You never hedge — you commit to recommendations "
                        "backed by exact numbers. You use markdown masterfully: tables "
                        "for comparisons, blockquotes for callouts, bold for emphasis, "
                        "horizontal rules for section breaks."
                    ),
                },
                {"role": "user", "content": user_prompt},
            ],
            temperature=temp,
            max_tokens=12288,
            reasoning_effort="medium",
            **vertex_kwargs,
        )
        answer = response.choices[0].message.content or ""
        answer = _sanitize_markdown(answer)
        return (
            "# LLM-as-Judge Latency Narrative\n\n"
            f"*Generated by `{judge_model}` at "
            f"{datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}*\n\n"
            f"{answer}\n"
        )
    except Exception as exc:  # noqa: BLE001 — best-effort narrative layer
        return f"# LLM-as-Judge Latency Narrative\n\n*Failed to generate: {str(exc)[:200]}*\n"


# ── IO helpers ──────────────────────────────────────────────────────────────


def _resolve_run_dir(cli_arg: str | None) -> Path:
    """Pick the run dir: CLI arg → ``latest`` symlink → most recent timestamped dir."""
    base = Path(__file__).resolve().parent.parent / "tests" / "golden" / "results"
    if cli_arg:
        p = Path(cli_arg)
        if not p.is_absolute():
            p = Path(os.getcwd()) / p
        p = p.resolve()
        if not p.exists():
            raise SystemExit(f"  ✗ Run dir not found: {p}")
        return p
    latest = base / "latest"
    if latest.exists():
        return latest.resolve()
    candidates = [d for d in base.iterdir() if d.is_dir() and d.name != "latest"]
    if not candidates:
        raise SystemExit(f"  ✗ No run directories under {base}")
    return sorted(candidates, key=lambda d: d.name, reverse=True)[0]


def _load_raw_and_summaries(
    run_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any], int, int]:
    raw_path = run_dir / "raw_results.json"
    if not raw_path.exists():
        raise SystemExit(f"  ✗ Missing {raw_path}. Run `make per-surface-eval` first.")
    raw = json.loads(raw_path.read_text())

    summaries_path = run_dir / "summaries.json"
    summaries = json.loads(summaries_path.read_text()) if summaries_path.exists() else {}

    total = 0
    passed = 0
    for _surface, by_effort in summaries.items():
        for _effort, by_model in by_effort.items():
            for _model, s in by_model.items():
                total += int(s.get("total_cases") or 0)
                passed += int(s.get("passed") or 0)

    if total == 0:
        # fall back to counting raw — summaries.json might be absent
        for by_effort in raw.values():
            for by_model in by_effort.values():
                for cases in by_model.values():
                    if isinstance(cases, list):
                        total += len(cases)
                        passed += sum(1 for c in cases if c.get("passed"))
    return raw, summaries, total, passed


# ── Entry point ─────────────────────────────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate a latency analysis report from a per-surface eval run.",
    )
    parser.add_argument(
        "--run-dir",
        type=str,
        default=None,
        help="Path to a results directory (default: tests/golden/results/latest/)",
    )
    parser.add_argument(
        "--judge-model",
        type=str,
        default=os.environ.get("EVAL_JUDGE_MODEL", "vertex_ai/gemini-2.5-flash"),
        help="Model for the LLM narrative (same as per-surface-eval judge).",
    )
    parser.add_argument(
        "--skip-llm",
        action="store_true",
        help="Emit only the deterministic roll-up (no model call).",
    )
    parser.add_argument(
        "--worst-n",
        type=int,
        default=15,
        help="How many slowest cases to list in the report (default: 15).",
    )
    parser.add_argument(
        "--output",
        type=str,
        default="latency_analysis.md",
        help="Output filename inside the run dir (default: latency_analysis.md).",
    )
    args = parser.parse_args()

    run_dir = _resolve_run_dir(args.run_dir)
    raw, _summaries, total_cases, overall_passed = _load_raw_and_summaries(run_dir)

    cells = _compute_cells(raw)
    if not cells:
        raise SystemExit(f"  ✗ raw_results.json in {run_dir} contained no usable cases")
    worst = _worst_cases(raw, args.worst_n)

    run_id = run_dir.name
    deterministic = _render_deterministic(run_id, cells, worst, total_cases, overall_passed)

    if args.skip_llm:
        narrative = (
            "# LLM-as-Judge Latency Narrative\n\n"
            "*Skipped (`--skip-llm`). Run again without the flag to generate.*\n"
        )
    else:
        narrative = asyncio.run(
            _generate_llm_narrative(deterministic, cells, worst, args.judge_model)
        )

    out_path = run_dir / args.output
    out_path.write_text(deterministic + "\n" + narrative)
    sys.stderr.write(f"\n  ✓ Wrote {out_path}\n")
    sys.stderr.write(f"  RUN_DIR={run_dir}\n")


if __name__ == "__main__":
    main()
