"""Schema guards for ``tests/golden/rubrics.yaml``.

These tests enforce the contract the per-surface runner
(``scripts/run_per_surface_eval.py``) and the Vertex re-scorer
(``scripts/run_vertex_eval.py``) both depend on:

1. Exactly five surface keys are defined, matching the post-017
   LLM-driven decision points (spec 017 baseline 024).
2. Every surface carries both ``criteria`` and ``rating_rubric``.
3. The rating rubric is a 1-5 integer scale in descending severity.

If this file ever drifts out of sync with the runner, the Layer-2
rubric scoring would silently skip the missing surface and the
Vertex re-scoring would emit an empty report. The unit tests catch
the drift before CI / production.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parent.parent.parent
RUBRICS_PATH = _ROOT / "tests" / "golden" / "rubrics.yaml"

EXPECTED_SURFACES = {
    "conversational_gate",
    "agent_tool_decision",
    "finalize_self_report",
    "judge_grounding",
    "analyze_and_plan",
}


@pytest.fixture(scope="module")
def rubrics() -> dict:
    assert RUBRICS_PATH.exists(), f"rubrics file missing: {RUBRICS_PATH}"
    return yaml.safe_load(RUBRICS_PATH.read_text())


def test_rubrics_has_exactly_five_surfaces(rubrics: dict) -> None:
    assert set(rubrics.keys()) == EXPECTED_SURFACES, (
        f"rubrics.yaml surfaces mismatch.\n"
        f"  expected: {sorted(EXPECTED_SURFACES)}\n"
        f"  got:      {sorted(rubrics.keys())}"
    )


@pytest.mark.parametrize("surface", sorted(EXPECTED_SURFACES))
def test_surface_has_criteria_and_rating_rubric(rubrics: dict, surface: str) -> None:
    block = rubrics[surface]
    assert "criteria" in block, f"{surface} missing 'criteria'"
    assert "rating_rubric" in block, f"{surface} missing 'rating_rubric'"
    assert isinstance(block["criteria"], dict), f"{surface}.criteria must be a mapping"
    assert block["criteria"], f"{surface}.criteria must be non-empty"
    assert isinstance(block["rating_rubric"], dict), f"{surface}.rating_rubric must be a mapping"
    assert block["rating_rubric"], f"{surface}.rating_rubric must be non-empty"


@pytest.mark.parametrize("surface", sorted(EXPECTED_SURFACES))
def test_rating_rubric_is_1_to_5_scale(rubrics: dict, surface: str) -> None:
    rating = rubrics[surface]["rating_rubric"]
    scores = set()
    for key in rating.keys():
        try:
            scores.add(int(key))
        except (TypeError, ValueError):
            pytest.fail(f"{surface}.rating_rubric key {key!r} is not an int-compatible score")
    assert scores == {1, 2, 3, 4, 5}, (
        f"{surface}.rating_rubric must cover the full 1-5 ladder; got {sorted(scores)}"
    )


@pytest.mark.parametrize("surface", sorted(EXPECTED_SURFACES))
def test_every_criterion_has_a_description(rubrics: dict, surface: str) -> None:
    for name, desc in rubrics[surface]["criteria"].items():
        assert isinstance(name, str), f"{surface}.criteria key must be a string"
        assert name.strip(), f"{surface}.criteria has a blank key"
        assert isinstance(desc, str), f"{surface}.criteria[{name!r}] must have a string description"
        assert desc.strip(), f"{surface}.criteria[{name!r}] has a blank description"
