"""Static validation for Spec-017 gray-area golden datasets.

These tests don't invoke the agent — that requires a live LLM — but they
guarantee the YAML schemas stay in sync with the spec so integration runs
can consume them safely.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

_DATASETS_DIR = Path(__file__).resolve().parent.parent / "golden" / "datasets"

_REQUIRED_CASE_KEYS = {"id", "query", "available_tools", "expected"}
_REQUIRED_EXPECTED_KEYS = {"min_tool_calls", "max_tool_calls"}


def _load(name: str) -> dict:
    with open(_DATASETS_DIR / name) as f:
        return yaml.safe_load(f)


@pytest.mark.parametrize(
    "filename",
    ["conversational_grounding.yaml", "diverse_query_coverage.yaml"],
)
def test_dataset_loads_and_has_cases(filename: str):
    data = _load(filename)
    assert isinstance(data, dict)
    assert "cases" in data
    cases = data["cases"]
    assert isinstance(cases, list), f"{filename} cases must be a list"
    assert cases, f"{filename} must have at least one case"


@pytest.mark.parametrize(
    "filename",
    ["conversational_grounding.yaml", "diverse_query_coverage.yaml"],
)
def test_cases_have_required_fields(filename: str):
    data = _load(filename)
    for case in data["cases"]:
        missing = _REQUIRED_CASE_KEYS - set(case.keys())
        assert not missing, f"{filename}::{case.get('id', '?')} missing: {missing}"

        expected = case["expected"]
        exp_missing = _REQUIRED_EXPECTED_KEYS - set(expected.keys())
        assert not exp_missing, (
            f"{filename}::{case['id']}.expected missing: {exp_missing}"
        )

        assert expected["min_tool_calls"] <= expected["max_tool_calls"], (
            f"{filename}::{case['id']} min_tool_calls > max_tool_calls"
        )
        assert isinstance(case["available_tools"], list)
        assert isinstance(case["query"], str)
        assert case["query"], f"{filename}::{case['id']} has empty query"


def test_diverse_covers_gray_areas():
    """Every gray-area row called out in spec.md must be present."""
    data = _load("diverse_query_coverage.yaml")
    ids = {case["id"] for case in data["cases"]}

    required = {
        "creative_persona_no_tools",
        "summarize_prior_no_tools",
        "greeting_plus_question_mix",
        "short_user_correction",
        "hybrid_creative_plus_retrieval",
        "common_knowledge_no_tools",
        "self_reference_no_tools",
        "partial_data_honest_gap",
        "refinement_reruns_tool",
    }
    missing = required - ids
    assert not missing, f"Missing gray-area rows: {missing}"


def test_conversational_grounding_rows():
    data = _load("conversational_grounding.yaml")
    ids = {case["id"] for case in data["cases"]}
    required = {
        "continuation_short_message",
        "tell_me_more",
        "polite_acknowledgment",
        "pure_greeting",
        "greeting_plus_question",
        "short_user_correction",
    }
    missing = required - ids
    assert not missing, f"Missing conversational-grounding rows: {missing}"
