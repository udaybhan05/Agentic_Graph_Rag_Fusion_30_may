"""Unit tests for data-chart utility tool behavior."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from retrieval_agent.core.config import SingleToolConfig
from retrieval_agent.graph.cost_tracking import (
    start_tool_cost_collection,
    stop_tool_cost_collection,
)
from retrieval_agent.tools.definitions.utility import data_chart as data_module
from retrieval_agent.tools.definitions.utility import mermaid_chart as mermaid_module
from retrieval_agent.tools.definitions.utility._llm_helpers import ToolLLMConfig
from retrieval_agent.tools.registry.loader import _load_utility_tools
from retrieval_agent.tools.registry.registry import ToolRegistry

MODEL = "vertex_ai/gemini-2.5-flash"
CHART_TYPES = ["bar", "line", "area", "pie", "scatter", "radar", "composed"]
REQUIRED_ENTRY_KEYS = {
    "provider",
    "model",
    "node_name",
    "tool_name",
    "origin",
    "input_tokens",
    "output_tokens",
    "cost_usd",
    "cost_source",
}


def _chart_payload(chart_type: str) -> dict[str, Any]:
    """Return a valid DataChartSpec payload for a supported chart type."""
    if chart_type == "pie":
        return {
            "type": "pie",
            "title": "Market Share",
            "data": [
                {"region": "EMEA", "share": 42},
                {"region": "AMER", "share": 35},
                {"region": "APAC", "share": 23},
            ],
            "x_key": "region",
            "series": [{"key": "share", "label": "Share"}],
            "options": {
                "stacked": False,
                "grid": True,
                "legend": True,
                "value_format": "percent",
                "y_domain": [],
            },
        }

    if chart_type == "scatter":
        return {
            "type": "scatter",
            "title": "Price Demand",
            "data": [
                {"point": "A", "price": 10, "demand": 100},
                {"point": "B", "price": 12, "demand": 90},
            ],
            "x_key": "price",
            "series": [{"key": "demand", "label": "Demand"}],
            "options": _default_options(),
        }

    if chart_type == "radar":
        return {
            "type": "radar",
            "title": "Vendor Scores",
            "data": [
                {"attribute": "Quality", "vendor_a": 8, "vendor_b": 7},
                {"attribute": "Speed", "vendor_a": 6, "vendor_b": 9},
            ],
            "x_key": "attribute",
            "series": [
                {"key": "vendor_a", "label": "Vendor A"},
                {"key": "vendor_b", "label": "Vendor B"},
            ],
            "options": _default_options(),
        }

    if chart_type == "composed":
        return {
            "type": "composed",
            "title": "Revenue Growth",
            "data": [
                {"quarter": "Q1", "revenue": 100, "growth": 5},
                {"quarter": "Q2", "revenue": 110, "growth": 10},
            ],
            "x_key": "quarter",
            "series": [
                {"key": "revenue", "label": "Revenue", "axis": "left", "render": "bar"},
                {"key": "growth", "label": "Growth", "axis": "right", "render": "line"},
            ],
            "options": _default_options(),
        }

    return {
        "type": chart_type,
        "title": f"{chart_type.title()} Chart",
        "data": [
            {"month": "Jan", "value": 42},
            {"month": "Feb", "value": 45},
        ],
        "x_key": "month",
        "series": [{"key": "value", "label": "Value"}],
        "options": _default_options(),
    }


def _default_options() -> dict[str, Any]:
    """Return the default chart options used by test payloads."""
    return {
        "stacked": False,
        "grid": True,
        "legend": True,
        "value_format": "",
        "y_domain": [],
    }


def _valid_spec(chart_type: str) -> data_module.DataChartSpec:
    """Return a validated DataChartSpec for a supported chart type."""
    return data_module.DataChartSpec.model_validate(_chart_payload(chart_type))


def _spec_with(**updates: Any) -> data_module.DataChartSpec:
    """Return a bar-chart spec with targeted field overrides."""
    payload = _chart_payload("bar")
    payload.update(updates)
    return data_module.DataChartSpec.model_validate(payload)


class _Usage:
    """Fake LiteLLM usage payload."""

    prompt_tokens = 21
    completion_tokens = 13
    total_tokens = 34


class _Completion:
    """Fake LiteLLM completion payload."""

    usage = _Usage()


class _FakeCompletions:
    """Minimal Instructor completions stub for chart generation tests."""

    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def create_with_completion(self, **kwargs: Any) -> tuple[Any, _Completion]:
        self.calls.append(kwargs)
        return self.responses.pop(0), _Completion()


def _install_data_chart_client(
    monkeypatch: pytest.MonkeyPatch,
    fake: _FakeCompletions,
) -> None:
    """Install a fake internal LLM client for data-chart generation."""
    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=fake))
    fake_config = ToolLLMConfig(model=MODEL, vertex_kwargs={}, instructor_client=fake_client)
    monkeypatch.setattr(data_module, "get_tool_llm_config", lambda: fake_config)


def _install_mermaid_chart_client(
    monkeypatch: pytest.MonkeyPatch,
    fake: _FakeCompletions,
) -> None:
    """Install a fake internal LLM client for Mermaid generation."""
    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=fake))
    fake_config = ToolLLMConfig(model=MODEL, vertex_kwargs={}, instructor_client=fake_client)
    monkeypatch.setattr(mermaid_module, "get_tool_llm_config", lambda: fake_config)


def _invalid_missing_series_spec() -> data_module.DataChartSpec:
    """Return an invalid generated chart missing its declared series key."""
    return data_module.DataChartSpec(
        type="bar",
        title="Invalid",
        data=[{"quarter": "Q1"}],
        x_key="quarter",
        series=[data_module.ChartSeries(key="revenue", label="Revenue")],
        options=data_module.ChartOptions(),
    )


def _mermaid_output(code: str, title: str = "Simple Flow") -> mermaid_module.MermaidOutput:
    """Return a MermaidOutput with a flowchart diagram type."""
    return mermaid_module.MermaidOutput(
        diagram_type="flowchart",
        mermaid_code=code,
        title=title,
    )


def _assert_cost_entry(entry: dict[str, Any], tool_name: str) -> None:
    """Assert the common chart-tool cost entry contract."""
    missing = REQUIRED_ENTRY_KEYS - set(entry)
    assert not missing
    assert entry["provider"] == "vertex_ai"
    assert entry["model"] == MODEL
    assert entry["node_name"] == "tool"
    assert entry["tool_name"] == tool_name
    assert entry["origin"] == "lra"
    assert isinstance(entry["input_tokens"], int)
    assert entry["input_tokens"] == 21
    assert isinstance(entry["output_tokens"], int)
    assert entry["output_tokens"] == 13
    assert isinstance(entry["cost_usd"], float)
    assert entry["cost_usd"] >= 0
    assert isinstance(entry["cost_source"], str)
    assert entry["cost_source"]


def test_chart_payload_fixtures_cover_supported_chart_types() -> None:
    """Fixture helpers should provide valid payloads for all chart families."""
    for chart_type in CHART_TYPES:
        spec = _valid_spec(chart_type)

        assert spec.type == chart_type
        assert spec.data
        assert spec.series

    composed = _valid_spec("composed")
    assert [series.axis for series in composed.series] == ["left", "right"]
    assert [series.render for series in composed.series] == ["bar", "line"]


@pytest.mark.parametrize("chart_type", CHART_TYPES)
def test_data_chart_spec_round_trips_for_supported_chart_type(chart_type: str) -> None:
    """DataChartSpec should serialize and parse all supported chart families."""
    payload = _chart_payload(chart_type)
    spec = data_module.DataChartSpec.model_validate(payload)

    parsed = data_module.DataChartSpec.model_validate_json(spec.model_dump_json())

    assert parsed == spec
    assert parsed.model_dump() == spec.model_dump()
    if chart_type == "composed":
        assert [series.axis for series in parsed.series] == ["left", "right"]
        assert [series.render for series in parsed.series] == ["bar", "line"]


def test_data_chart_spec_serializes_frontend_aliases() -> None:
    """Public chart JSON should use FE camelCase keys while parsing snake_case input."""
    spec = _valid_spec("bar")

    dumped = data_module._frontend_chart_payload(spec)

    assert dumped["xKey"] == "month"
    assert "x_key" not in dumped
    assert dumped["series"][0]["color"] == "series-1"
    assert "valueFormat" not in dumped.get("options", {})
    assert "yDomain" not in dumped.get("options", {})

    reparsed = data_module.DataChartSpec.model_validate(
        {
            **dumped,
            "options": {"valueFormat": "currency:USD", "yDomain": [0, 100]},
        }
    )
    assert reparsed.x_key == "month"
    assert reparsed.options.value_format == "currency:USD"
    assert reparsed.options.y_domain == [0, 100]


def test_chart_series_enforces_frontend_color_tokens_and_label_default() -> None:
    """Series output should stay inside FE palette and keep labels non-empty."""
    blank = data_module.ChartSeries.model_validate(
        {"key": "gross_margin", "label": "", "color": ""}
    )
    assert blank.label == "Gross Margin"
    assert blank.color == "series-1"

    with pytest.raises(ValueError, match="color"):
        data_module.ChartSeries.model_validate(
            {"key": "value", "label": "Value", "color": "#4CAF50"}
        )


@pytest.mark.parametrize(
    ("name", "spec", "expected_issue"),
    [
        (
            "missing x_key",
            _spec_with(data=[{"value": 42}]),
            "missing x_key",
        ),
        (
            "missing series key",
            _spec_with(data=[{"month": "Jan"}]),
            "missing series key",
        ),
        (
            "non-numeric series value",
            _spec_with(data=[{"month": "Jan", "value": "abc"}]),
            "must be numeric",
        ),
        (
            "oversized pie",
            data_module.DataChartSpec.model_validate(
                {
                    **_chart_payload("pie"),
                    "data": [{"region": f"R{i}", "share": i} for i in range(8)],
                }
            ),
            "seven rows or fewer",
        ),
        (
            "invalid chart type",
            data_module.DataChartSpec.model_construct(
                type="histogram",
                title="Bad",
                data=[{"bucket": "A", "value": 1}],
                x_key="bucket",
                series=[data_module.ChartSeries(key="value")],
                options=data_module.ChartOptions(),
            ),
            "Unsupported chart type",
        ),
        (
            "invalid value_format",
            _spec_with(options={**_default_options(), "value_format": "currency:invalid"}),
            "Invalid value_format",
        ),
        (
            "invalid y_domain length",
            _spec_with(options={**_default_options(), "y_domain": [0]}),
            "exactly two numeric values",
        ),
    ],
)
def test_validate_data_chart_reports_expected_issues(
    name: str,
    spec: data_module.DataChartSpec,
    expected_issue: str,
) -> None:
    """Validator should report every known invalid chart branch."""
    issues = data_module._validate_data_chart(spec)

    assert any(expected_issue in issue for issue in issues), (name, issues)


def test_sanitize_data_chart_strips_fences_trims_and_coerces_values() -> None:
    """Sanitiser should normalize fenced JSON while preserving bad placeholders."""
    raw = """```json
{
  "type": "bar",
  "title": " Revenue ",
  "data": [
    {" month ": " Jan ", "value": "42"},
    {"month": "Feb", "value": "n/a"}
  ],
  "x_key": "month",
  "series": [{"key": "value", "label": " Value "}],
  "options": {
    "stacked": false,
    "grid": true,
    "legend": true,
    "value_format": "",
    "y_domain": []
  }
}
```"""

    sanitized = data_module._sanitize_data_chart(raw)

    assert sanitized.title == "Revenue"
    assert sanitized.data[0]["month"] == "Jan"
    assert sanitized.data[0]["value"] == 42
    assert sanitized.series[0].label == "Value"
    assert sanitized.data[1]["value"] == "n/a"

    issues = data_module._validate_data_chart(sanitized)
    assert any("must be numeric" in issue for issue in issues)


async def test_generate_data_chart_retries_validation_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validation failure should trigger one retry with lower temperature."""
    invalid = _invalid_missing_series_spec()
    valid = _valid_spec("bar")
    fake = _FakeCompletions([invalid, valid])
    _install_data_chart_client(monkeypatch, fake)

    result = await data_module._generate_data_chart("compare quarterly revenue", max_attempts=2)

    assert result == valid
    assert len(fake.calls) == 2
    assert [call["temperature"] for call in fake.calls] == [0.2, 0.1]
    assert "missing series key" in fake.calls[1]["messages"][1]["content"]


async def test_data_chart_tool_returns_error_after_retry_exhaustion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The public tool should return a structured error after max attempts."""
    fake = _FakeCompletions([_invalid_missing_series_spec(), _invalid_missing_series_spec()])
    _install_data_chart_client(monkeypatch, fake)

    result = await data_module.data_chart_tool.ainvoke({"query": "compare quarterly revenue"})

    assert len(fake.calls) == 2
    assert [call["temperature"] for call in fake.calls] == [0.2, 0.1]
    assert "error" in result
    assert "Data chart validation failed" in result["error"]
    assert result["query"] == "compare quarterly revenue"


async def test_data_chart_emits_cost_entry_for_successful_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Successful data-chart generation should emit one LRA tool cost entry."""
    fake = _FakeCompletions([_valid_spec("bar")])
    _install_data_chart_client(monkeypatch, fake)

    start_tool_cost_collection()
    result = await data_module.data_chart_tool.ainvoke({"query": "compare quarterly revenue"})
    entries = stop_tool_cost_collection()

    assert result["chart_json"].startswith("```data-chart\n")
    assert '"xKey": "month"' in result["chart_json"]
    assert '"x_key"' not in result["chart_json"]
    assert '"color": "series-1"' in result["chart_json"]
    assert '"valueFormat": ""' not in result["chart_json"]
    assert '"yDomain": []' not in result["chart_json"]
    assert len(entries) == 1
    _assert_cost_entry(entries[0], "data_chart")


async def test_data_chart_retry_attempts_emit_cost_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validation-failed retry attempts still consume tokens and emit costs."""
    fake = _FakeCompletions([_invalid_missing_series_spec(), _valid_spec("bar")])
    _install_data_chart_client(monkeypatch, fake)

    start_tool_cost_collection()
    result = await data_module._generate_data_chart("compare quarterly revenue", max_attempts=2)
    entries = stop_tool_cost_collection()

    assert result == _valid_spec("bar")
    assert len(entries) == 2
    for entry in entries:
        _assert_cost_entry(entry, "data_chart")


async def test_mermaid_chart_preserves_fenced_output_and_emits_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mermaid wrapper output shape should stay unchanged while emitting cost."""
    fake = _FakeCompletions(
        [_mermaid_output("flowchart TD\n    A[Start] --> B[Done]", title="Simple Flow")]
    )
    _install_mermaid_chart_client(monkeypatch, fake)

    start_tool_cost_collection()
    result = await mermaid_module.mermaid_chart_tool.ainvoke({"query": "draw a simple flowchart"})
    entries = stop_tool_cost_collection()

    assert result == {
        "diagram_type": "flowchart",
        "title": "Simple Flow",
        "mermaid_code": "```mermaid\nflowchart TD\n    A[Start] --> B[Done]\n```",
    }
    assert len(entries) == 1
    _assert_cost_entry(entries[0], "mermaid_chart")


async def test_mermaid_chart_retry_attempts_emit_cost_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mermaid validation-failed retry attempts should emit cost entries."""
    invalid = _mermaid_output("not a mermaid diagram")
    valid = _mermaid_output("flowchart TD\n    A[Start] --> B[Done]")
    fake = _FakeCompletions([invalid, valid])
    _install_mermaid_chart_client(monkeypatch, fake)

    start_tool_cost_collection()
    result = await mermaid_module._generate_mermaid("draw a simple flowchart", max_attempts=2)
    entries = stop_tool_cost_collection()

    assert result.mermaid_code == "flowchart TD\n    A[Start] --> B[Done]"
    assert [call["temperature"] for call in fake.calls] == [0.2, 0.1]
    assert len(entries) == 2
    for entry in entries:
        _assert_cost_entry(entry, "mermaid_chart")


def test_load_utility_tools_skips_disabled_data_chart() -> None:
    """Disabled data_chart config should keep the tool out of the registry."""
    registry = ToolRegistry()
    tools_config = SimpleNamespace(
        utility=SimpleNamespace(data_chart=SingleToolConfig(enabled=False))
    )

    _load_utility_tools(registry, tools_config)

    assert registry.get_tool("data_chart") is None


def test_load_utility_tools_registers_enabled_data_chart() -> None:
    """Enabled data_chart config should register the executable tool by ID."""
    registry = ToolRegistry()
    tools_config = SimpleNamespace(
        utility=SimpleNamespace(
            data_chart=SingleToolConfig(
                enabled=True,
                display_name="Data Chart",
                usage_guidance_for_llm="Use for numeric charts.",
            )
        )
    )

    _load_utility_tools(registry, tools_config)
    registered = registry.get("data_chart")

    assert registered is not None
    assert registered.tool is not None
    assert registered.tool.name == "data_chart"
    assert registered.metadata.display_name == "Data Chart"
    assert registered.metadata.usage_guidance_for_llm == "Use for numeric charts."
