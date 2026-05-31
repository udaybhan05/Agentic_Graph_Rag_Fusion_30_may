"""Runtime guards for ``scripts/run_per_surface_eval.py``.

These tests load the runner module and pin a handful of invariants
that would otherwise only fail at eval time:

1. The evaluator dispatch table covers every supported surface.
2. Every supported surface points to a real dataset file.
3. The ``_HARVEST_SURFACES`` set is exactly the three LLM-indirect
   surfaces that share the graph/settings singleton (the same set
   the runner serialises to avoid a race on ``GenerationConfig``).
4. Dataset merging produces a non-empty case list for every surface
   (so ``--dry-run`` always shows a positive case count).

No live LLM calls happen here.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
_RUNNER = _ROOT / "scripts" / "run_per_surface_eval.py"


@pytest.fixture(scope="module")
def runner():
    """Load ``run_per_surface_eval`` as a top-level module.

    We register under an explicit module name so that
    :mod:`dataclasses` resolves correctly on Python 3.13 — using the
    naked ``importlib.util.module_from_spec`` pattern without
    registering in ``sys.modules`` triggers an AttributeError during
    dataclass metadata introspection.
    """
    if str(_ROOT / "src") not in sys.path:
        sys.path.insert(0, str(_ROOT / "src"))
    spec = importlib.util.spec_from_file_location("_runner_under_test", _RUNNER)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_runner_under_test"] = mod
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    yield mod
    sys.modules.pop("_runner_under_test", None)


def test_evaluator_table_covers_every_surface(runner) -> None:
    assert set(runner.EVALUATORS) == set(runner.SUPPORTED_SURFACES)


def test_rubric_keys_are_a_subset_of_supported_surfaces(runner) -> None:
    """Every rubric entry must correspond to a real surface — prevents
    typos in rubrics.yaml that would silently never fire.

    The reverse doesn't hold: structural-only surfaces (e.g. ``tool_lane``
    — see ``_eval_tool_lane``'s "Structural only; no rubric layer" note)
    deliberately have no rubric. ``_score_with_rubric`` no-ops when the
    surface is missing, matching that design.
    """
    rubrics = runner._load_rubrics()
    extra = set(rubrics.keys()) - set(runner.SUPPORTED_SURFACES)
    assert not extra, f"rubrics.yaml references unknown surface(s): {sorted(extra)}"


def test_harvest_surfaces_are_exactly_the_indirect_three(runner) -> None:
    assert runner._HARVEST_SURFACES == {
        "agent_tool_decision",
        "finalize_self_report",
        "analyze_and_plan",
    }


@pytest.mark.parametrize(
    "surface",
    [
        "conversational_gate",
        "agent_tool_decision",
        "finalize_self_report",
        "judge_grounding",
        "analyze_and_plan",
    ],
)
def test_dataset_loads_non_empty(runner, surface: str) -> None:
    cases = runner._load_dataset(surface)
    assert len(cases) > 0, f"{surface}: dataset merged to zero cases"
    for c in cases:
        assert "id" in c, f"{surface}: case missing id {c!r}"


def test_judge_dataset_cases_have_expected_schema(runner) -> None:
    """Judge cases must carry a ``question`` / ``answer`` pair the
    parallel judge prompt needs, plus an ``expected`` verdict block."""
    cases = runner._load_dataset("judge_grounding")
    assert cases, "judge_golden.yaml must have at least one case"
    for c in cases:
        assert c.get("question"), f"judge case {c.get('id')} missing question"
        assert c.get("answer"), f"judge case {c.get('id')} missing answer"
        exp = c.get("expected", {})
        assert exp.get("confidence"), f"judge case {c.get('id')} missing expected.confidence"
        assert exp.get("grounding"), f"judge case {c.get('id')} missing expected.grounding"


def test_adjacent_helpers_handle_lenient_band(runner) -> None:
    """Lenient band accepts one-step drift on the confidence ladder."""
    assert runner._adjacent_confidence("medium", "high") is True
    assert runner._adjacent_confidence("low", "high") is False
    assert runner._adjacent_confidence("high", "high") is True
    assert runner._adjacent_grounding("partial", "fully_grounded") is True
    assert runner._adjacent_grounding("not_applicable", "fully_grounded") is False


def test_surface_emoji_map_covers_every_supported_surface(runner) -> None:
    """Every surface we enumerate must have a glyph for the reports.

    Missing one would render as ``📋`` (the fallback) in the consolidated
    and per-combo reports, which is easy to miss on inspection.
    """
    assert set(runner._SURFACE_EMOJI) == set(runner.SUPPORTED_SURFACES)


def test_per_surface_report_contains_core_sections(runner, tmp_path) -> None:
    """Per-(surface, effort) report must carry the three fixed sections
    and show the per-case verdicts callers rely on."""

    results = [
        runner.CaseResult(
            case_id="GATE-01",
            model="vertex_ai/gemini-2.5-flash",
            surface="conversational_gate",
            latency_ms=800.0,
            passed=True,
            expected={"expected_classification": "conversational"},
            actual={"classification": "conversational", "confidence": 0.95},
        ),
        runner.CaseResult(
            case_id="GATE-02",
            model="vertex_ai/gemini-2.5-flash",
            surface="conversational_gate",
            latency_ms=1100.0,
            passed=False,
            expected={"expected_classification": "conversational"},
            actual={"classification": "substantive", "confidence": 0.61},
        ),
    ]
    summary = runner._compute_summary(
        results, "vertex_ai/gemini-2.5-flash", "conversational_gate", "medium"
    )
    md = runner._format_surface_effort_report(
        "conversational_gate",
        "medium",
        {"vertex_ai/gemini-2.5-flash": results},
        {"vertex_ai/gemini-2.5-flash": summary},
    )

    assert "Surface: `conversational_gate`" in md
    assert "## 📊 Summary" in md
    assert "## 📋 Per-Case Results" in md
    assert "GATE-01" in md
    assert "GATE-02" in md


def test_consolidated_report_lists_every_surface(runner) -> None:
    """Consolidated report must render one section per surface plus the
    'Recommended Hybrid Configuration' footer table."""

    def _mk_summary(surface: str, pct_passed: int) -> runner.SurfaceSummary:  # type: ignore[name-defined]
        return runner.SurfaceSummary(
            surface=surface,
            model="vertex_ai/gemini-2.5-flash",
            effort="medium",
            total_cases=10,
            passed=pct_passed,
            failed=10 - pct_passed,
            avg_latency_ms=1000.0,
            p50_latency_ms=950.0,
            p95_latency_ms=1500.0,
            min_latency_ms=500.0,
            max_latency_ms=1600.0,
            avg_rubric_overall=4.2,
        )

    all_summaries = {
        s: {"medium": {"vertex_ai/gemini-2.5-flash": _mk_summary(s, 8)}}
        for s in runner.SUPPORTED_SURFACES
    }
    md = runner._format_consolidated_report(all_summaries, "unit-run")

    for surface in runner.SUPPORTED_SURFACES:
        assert f"Surface: `{surface}`" in md, f"{surface} missing from consolidated report"
    assert "Recommended Hybrid Configuration" in md


def test_write_surface_effort_reports_creates_expected_paths(runner, tmp_path) -> None:
    """The writer helper lays out the pre-017 directory shape exactly."""

    result = runner.CaseResult(
        case_id="X",
        model="m",
        surface="conversational_gate",
        latency_ms=1.0,
        passed=True,
        expected={},
        actual={},
    )
    summary = runner._compute_summary([result], "m", "conversational_gate", "medium")
    all_results = {"conversational_gate": {"medium": {"m": [result]}}}
    all_summaries = {"conversational_gate": {"medium": {"m": summary}}}

    paths = runner._write_surface_effort_reports(tmp_path, all_results, all_summaries)
    assert len(paths) == 1
    assert paths[0] == tmp_path / "conversational_gate" / "medium.md"
    assert paths[0].read_text().startswith("# 🚪")
