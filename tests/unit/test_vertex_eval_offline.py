"""Offline guards for ``scripts/run_vertex_eval.py``.

These tests don't hit Vertex AI. They confirm that:

1. The rubric → criteria-description renderer produces a string that
   embeds every criterion name and the full 1-5 rating ladder.
2. The surface emoji table covers every supported surface (so the
   Markdown report always has a visual label).
3. The module refuses to run without ``GOOGLE_CLOUD_PROJECT`` / input
   file — we simulate both failure modes via ``sys.exit`` rather than
   letting a live run fail halfway through.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
_VERTEX_SCRIPT = _ROOT / "scripts" / "run_vertex_eval.py"


@pytest.fixture(scope="module")
def vertex_mod():
    if str(_ROOT / "src") not in sys.path:
        sys.path.insert(0, str(_ROOT / "src"))
    spec = importlib.util.spec_from_file_location("_vertex_under_test", _VERTEX_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_vertex_under_test"] = mod
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    yield mod
    sys.modules.pop("_vertex_under_test", None)


def test_surface_emoji_covers_all_supported_surfaces(vertex_mod) -> None:
    expected = {
        "conversational_gate",
        "agent_tool_decision",
        "finalize_self_report",
        "judge_grounding",
        "analyze_and_plan",
    }
    assert expected.issubset(set(vertex_mod.SURFACE_EMOJI.keys())), (
        f"SURFACE_EMOJI missing: {expected - set(vertex_mod.SURFACE_EMOJI)}"
    )


def test_criteria_description_embeds_every_criterion(vertex_mod) -> None:
    rubric = {
        "criteria": {
            "precision": "Recall is ignored; only precision counts.",
            "tone": "Be curt, not rude.",
        },
        "rating_rubric": {
            5: "Ideal",
            4: "Good",
            3: "Acceptable",
            2: "Poor",
            1: "Unusable",
        },
    }
    desc = vertex_mod._build_criteria_description(rubric)
    assert "precision" in desc
    assert "tone" in desc
    for score in (1, 2, 3, 4, 5):
        assert f"{score}:" in desc, f"rating ladder dropped score {score}"


def test_criteria_description_orders_ladder_descending(vertex_mod) -> None:
    rubric = {
        "criteria": {"x": "x"},
        "rating_rubric": {1: "worst", 5: "best", 3: "mid"},
    }
    desc = vertex_mod._build_criteria_description(rubric)
    # The ladder section must list 5 before 3 before 1 (descending).
    pos5 = desc.index("5:")
    pos3 = desc.index("3:")
    pos1 = desc.index("1:")
    assert pos5 < pos3 < pos1, f"rating ladder not descending: 5@{pos5} 3@{pos3} 1@{pos1}"


def test_missing_input_file_exits_with_error(vertex_mod, capsys, monkeypatch) -> None:
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "dummy-for-test")
    # Stub ``vertexai`` in sys.modules so the in-function ``import vertexai``
    # call inside run_vertex_eval resolves to a harmless fake without
    # exercising the real SDK's auth / network paths.
    fake_vertexai = type("FakeVertexAI", (), {"init": staticmethod(lambda **kw: None)})
    monkeypatch.setitem(sys.modules, "vertexai", fake_vertexai)

    with pytest.raises(SystemExit) as exc:
        vertex_mod.run_vertex_eval("/nonexistent/path/raw_results.json", concurrency=1)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Input file not found" in captured.out


def test_missing_project_env_exits_with_error(vertex_mod, capsys, monkeypatch) -> None:
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    fake_vertexai = type("FakeVertexAI", (), {"init": staticmethod(lambda **kw: None)})
    monkeypatch.setitem(sys.modules, "vertexai", fake_vertexai)

    with pytest.raises(SystemExit) as exc:
        vertex_mod.run_vertex_eval("/nonexistent/path/raw_results.json", concurrency=1)
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "GOOGLE_CLOUD_PROJECT not set" in captured.out
