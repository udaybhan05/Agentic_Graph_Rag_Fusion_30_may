"""Static validation for chart-tool routing golden datasets."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import yaml

_DATASET_PATH = (
    Path(__file__).resolve().parent.parent / "golden" / "datasets" / "data_chart_goldens.yaml"
)

_ALLOWED_TOOLS = {"data_chart", "mermaid_chart"}
_ALLOWED_CHART_TYPES = {"area", "bar", "composed", "line", "pie", "radar", "scatter"}
_ALLOWED_DIAGRAM_TYPES = {"classDiagram", "flowchart", "mindmap", "sequenceDiagram"}
_REQUIRED_CASE_KEYS = {"id", "query", "expected_tool", "difficulty", "notes"}


def _load() -> dict[str, Any]:
    with open(_DATASET_PATH) as f:
        return cast(dict[str, Any], yaml.safe_load(f))


def test_chart_routing_dataset_loads_with_cases() -> None:
    """Chart routing golden YAML should load and contain cases."""
    data = _load()

    assert isinstance(data, dict)
    assert "cases" in data
    assert isinstance(data["cases"], list)
    assert data["cases"]


def test_chart_routing_cases_have_required_fields() -> None:
    """Every chart routing case should expose the common routing fields."""
    for case in _load()["cases"]:
        missing = _REQUIRED_CASE_KEYS - set(case)

        assert not missing, f"{case.get('id', '?')} missing: {missing}"
        assert isinstance(case["id"], str)
        assert isinstance(case["query"], str)
        assert case["query"]
        assert case["expected_tool"] in _ALLOWED_TOOLS


def test_chart_routing_cases_match_tool_specific_expectations() -> None:
    """Expected metadata should match the selected chart tool."""
    for case in _load()["cases"]:
        if case["expected_tool"] == "data_chart":
            assert case.get("expected_chart_type") in _ALLOWED_CHART_TYPES, case["id"]
            assert "expected_diagram_type" not in case, case["id"]
        else:
            assert case.get("expected_diagram_type") in _ALLOWED_DIAGRAM_TYPES, case["id"]
            assert "expected_chart_type" not in case, case["id"]


def test_chart_routing_regression_cases_define_wrong_tool() -> None:
    """Wrong-tool regression rows should name the tool that must not be selected."""
    regression_cases = [
        case for case in _load()["cases"] if case.get("case_type") == "regression"
    ]

    assert len(regression_cases) >= 2
    for case in regression_cases:
        assert case.get("not_expected_tool") in _ALLOWED_TOOLS, case["id"]
        assert case["not_expected_tool"] != case["expected_tool"], case["id"]


def test_chart_routing_dataset_has_expected_case_breakdown() -> None:
    """Dataset should cover positive data-chart, Mermaid, and regression rows."""
    cases = _load()["cases"]
    data_chart_positive = [
        case
        for case in cases
        if case["expected_tool"] == "data_chart" and case.get("case_type") != "regression"
    ]
    mermaid_positive = [
        case
        for case in cases
        if case["expected_tool"] == "mermaid_chart" and case.get("case_type") != "regression"
    ]
    regressions = [case for case in cases if case.get("case_type") == "regression"]

    assert len(data_chart_positive) == 7
    assert len(mermaid_positive) == 3
    assert len(regressions) == 2
