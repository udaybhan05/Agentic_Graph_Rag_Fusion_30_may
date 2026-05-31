"""Data chart tool - LLM-generated structured charts from natural language.

Accepts a natural language description and produces validated JSON chart
specifications that the frontend can render with a data chart component.
This tool is intended for numeric and categorical data visualisations;
structural diagrams remain the responsibility of ``mermaid_chart``.
"""

import json
import re
from typing import Any, Literal

import structlog
from langchain_core.tools import tool
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

from ._llm_helpers import (
    compute_litellm_completion_cost,
    extract_litellm_usage,
    get_tool_llm_config,
)

logger = structlog.get_logger()


# ──────────────────────────────────────────────────────────────────
# Structured chart schema
# ──────────────────────────────────────────────────────────────────

ChartType = Literal["bar", "line", "area", "pie", "scatter", "radar", "composed"]
ChartColor = Literal[
    "accent",
    "primary",
    "muted",
    "destructive",
    "series-1",
    "series-2",
    "series-3",
    "series-4",
    "series-5",
    "series-6",
    "series-7",
    "series-8",
]
SeriesAxis = Literal["left", "right"]
SeriesRender = Literal["bar", "line", "area"]
ChartValue = str | int | float | bool | None
ChartRecord = dict[str, ChartValue]

_SUPPORTED_CHART_TYPES = {"bar", "line", "area", "pie", "scatter", "radar", "composed"}
_DEFAULT_CHART_COLOR: ChartColor = "series-1"
_NUMERIC_STRING_RE = re.compile(r"^-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?$")
_VALUE_FORMAT_RE = re.compile(r"^(currency:[A-Z]{3}|percent|number(:compact)?)$")


class ChartSeries(BaseModel):
    """A single data series rendered by the frontend chart component."""

    key: str = Field(
        description="Data record key containing the numeric value for this series",
    )
    label: str = Field(
        default="",
        description="Human-readable series label",
    )
    color: ChartColor = Field(
        default=_DEFAULT_CHART_COLOR,
        description="Frontend palette token used for this series",
    )
    axis: SeriesAxis | None = Field(
        default=None,
        description="Axis assignment for composed charts: left or right",
    )
    render: SeriesRender | None = Field(
        default=None,
        description="Composed-chart renderer for this series: bar, line, or area",
    )

    @field_validator("color", mode="before")
    @classmethod
    def _default_blank_color(cls, value: object) -> object:
        """Treat blank model output as the FE default palette token."""
        if value is None:
            return _DEFAULT_CHART_COLOR
        if isinstance(value, str) and not value.strip():
            return _DEFAULT_CHART_COLOR
        if isinstance(value, str):
            return value.strip()
        return value

    @model_validator(mode="after")
    def _default_blank_label(self) -> "ChartSeries":
        """FE requires a non-empty label; derive one from the series key."""
        if not self.label.strip():
            self.label = self.key.replace("_", " ").title()
        return self


class ChartOptions(BaseModel):
    """Rendering hints for a structured data chart."""

    model_config = ConfigDict(populate_by_name=True)

    stacked: bool = Field(
        default=False,
        description="Whether compatible series should be rendered stacked",
    )
    grid: bool = Field(
        default=True,
        description="Whether the chart should display grid lines",
    )
    legend: bool = Field(
        default=True,
        description="Whether the chart should display a legend",
    )
    value_format: str = Field(
        default="",
        validation_alias=AliasChoices("value_format", "valueFormat"),
        serialization_alias="valueFormat",
        description="Optional FE value format: currency:XXX, percent, number, or number:compact",
    )
    y_domain: list[float] = Field(
        default_factory=list,
        validation_alias=AliasChoices("y_domain", "yDomain"),
        serialization_alias="yDomain",
        description="Optional y-axis domain hint, e.g. [0, 100]",
    )


class DataChartSpec(BaseModel):
    """Structured output from the data chart generation LLM call."""

    model_config = ConfigDict(populate_by_name=True)

    type: ChartType = Field(  # noqa: A003 - Chart payload field is named "type".
        description="Chart family to render",
    )
    title: str = Field(
        default="",
        description="Short title describing the chart",
    )
    data: list[ChartRecord] = Field(
        description="Rows of chart data keyed by x_key and series keys",
    )
    x_key: str = Field(
        validation_alias=AliasChoices("x_key", "xKey"),
        serialization_alias="xKey",
        description="Data record key used for the x-axis or category labels",
    )
    series: list[ChartSeries] = Field(
        description="One or more numeric series to render",
    )
    options: ChartOptions = Field(
        default_factory=ChartOptions,
        description="Optional frontend rendering hints",
    )


# ──────────────────────────────────────────────────────────────────
# Data chart prompt guidance
# ──────────────────────────────────────────────────────────────────

DATA_CHART_SYSTEM_PROMPT = """\
You are a data visualization expert. Given a natural language request,
generate a structured JSON chart specification for numeric or categorical
data that can be rendered by a frontend chart component.

CRITICAL RULES:
- Output ONLY JSON matching the DataChartSpec schema. No markdown fences,
  no prose, no comments.
- Use the schema field names. The final frontend payload serializes multi-word
  fields as camelCase: xKey, valueFormat, and yDomain.
- Choose one chart type: bar, line, area, pie, scatter, radar, or composed.
- Use this tool only for data visualizations: values over time, category
  comparisons, distributions, correlations, scores, shares, and mixed
  metric charts.
- Do NOT create process diagrams, architecture diagrams, sequence diagrams,
  mindmaps, relationship maps, or flowcharts. Those belong to mermaid_chart.
- Include enough data rows and series definitions for the chart to render
  without additional inference by the frontend.

Chart type selection:
- line: trends over time or ordered continuous values.
- area: cumulative trends or magnitude over time where filled area helps.
- bar: category comparisons, rankings, grouped or stacked comparisons.
- pie: simple part-to-whole share with at most seven slices.
- scatter: correlation between two numeric variables.
- radar: multiple entities scored across shared attributes.
- composed: mixed chart encodings, such as bars plus a line. For composed
  charts, set BOTH axis and render on every series. The first series is
  typically render="bar" with axis="left"; the second is typically
  render="line" with axis="right".

Schema requirements:
- type: one of bar, line, area, pie, scatter, radar, composed.
- title: short human-readable title.
- data: non-empty list of records. Every record must include x_key and all
  series keys.
- x_key: record key used for categories, time, or x-axis labels.
- series: one or more entries with key, non-empty label, color, optional axis,
  and optional render. Label must be descriptive; if unsure, capitalize the
  series key. Color must be one of: accent, primary, muted, destructive,
  series-1, series-2, series-3, series-4, series-5, series-6, series-7,
  series-8. If unsure, use series-1.
- options: include stacked, grid, legend, value_format, and y_domain when
  useful. value_format must be one of: "currency:XXX" where XXX is a
  3-letter ISO code such as currency:USD, currency:EUR, or currency:PLN;
  "percent"; "number"; or "number:compact". If unsure, use an empty string
  so value_format is omitted from the frontend payload. Use an empty y_domain
  list unless a numeric [min, max] domain is needed.

Data quality rules:
- Series values must be numbers, not strings like "n/a" or "unknown".
- Numeric-looking input may be represented as numbers in the JSON output.
- Keep pie charts readable by using seven or fewer rows.
- Prefer clear labels and compact datasets over overly large generated data.
"""

DATA_CHART_FIX_PROMPT = """\
The following data chart JSON has validation issues. Fix the JSON while
preserving the user's requested chart intent and the meaning of the data.

ISSUES FOUND:
{issues}

ORIGINAL JSON:
{chart_json}

Return only corrected JSON matching the DataChartSpec schema. Do not include
markdown fences, explanations, comments, or Mermaid syntax.
If you produced "currency" without a code, change it to "currency:USD".
For composed charts, every series must include both axis and render.
Labels must be non-empty and colors must be valid palette tokens.
"""


# ──────────────────────────────────────────────────────────────────
# Server-side sanitization & validation
# ──────────────────────────────────────────────────────────────────


def _strip_markdown_fences(raw: str) -> str:
    """Remove an outer markdown code fence from a JSON payload if present."""
    text = raw.strip()
    if not text.startswith("```"):
        return text

    lines = text.splitlines()
    if lines and lines[0].strip().startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _coerce_numeric_string(value: str) -> str | int | float:
    """Coerce safe numeric-looking strings while preserving placeholders."""
    text = value.strip()
    if not text:
        return text
    if not _NUMERIC_STRING_RE.fullmatch(text):
        return text

    normalized = text.replace(",", "")
    if "." in normalized:
        return float(normalized)
    return int(normalized)


def _sanitize_value(value: object) -> object:
    """Recursively trim strings and coerce numeric strings in JSON-like data."""
    if isinstance(value, str):
        return _coerce_numeric_string(value)
    if isinstance(value, list):
        return [_sanitize_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key).strip(): _sanitize_value(item) for key, item in value.items()}
    return value


def _sanitize_data_chart(chart: DataChartSpec | dict[str, Any] | str) -> DataChartSpec:
    """Sanitize a generated chart payload before validation.

    Handles both parsed Instructor output and raw JSON-like values so unit
    tests and retry prompts can exercise the same normalization path.
    """
    if isinstance(chart, DataChartSpec):
        payload: object = chart.model_dump()
    elif isinstance(chart, str):
        try:
            payload = json.loads(_strip_markdown_fences(chart))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid data chart JSON: {exc}") from exc
    else:
        payload = chart

    return DataChartSpec.model_validate(_sanitize_value(payload))


def _frontend_chart_payload(chart: DataChartSpec) -> dict[str, Any]:
    """Serialize a chart spec to FE-compatible camelCase JSON payload."""
    payload = chart.model_dump(by_alias=True)

    for series in payload.get("series", []):
        if isinstance(series, dict):
            if series.get("axis") is None:
                series.pop("axis", None)
            if series.get("render") is None:
                series.pop("render", None)

    options = payload.get("options")
    if isinstance(options, dict):
        if options.get("valueFormat") == "":
            options.pop("valueFormat")
        if options.get("yDomain") == []:
            options.pop("yDomain")

    return payload


def _frontend_chart_json(chart: DataChartSpec, *, indent: int | None = None) -> str:
    """Dump a chart spec as JSON accepted by the FE Zod schema."""
    return json.dumps(_frontend_chart_payload(chart), indent=indent)


def _is_numeric_value(value: ChartValue) -> bool:
    """Return True for chartable numeric values, excluding bools."""
    return isinstance(value, int | float) and not isinstance(value, bool)


def _validate_data_chart(chart: DataChartSpec) -> list[str]:
    """Validate a structured data chart for frontend renderability."""
    issues: list[str] = []

    if chart.type not in _SUPPORTED_CHART_TYPES:
        issues.append(f"Unsupported chart type: {chart.type}")

    if not chart.data:
        issues.append("Chart data must contain at least one row")

    x_key = chart.x_key.strip()
    if not x_key:
        issues.append("x_key must not be empty")

    if not chart.series:
        issues.append("At least one series is required")

    if chart.type == "pie" and len(chart.data) > 7:
        issues.append("Pie charts must contain seven rows or fewer")

    if chart.type == "composed":
        missing_axes = [series.key for series in chart.series if series.axis is None]
        if missing_axes:
            issues.append(f"Composed chart series must declare axis: {missing_axes}")
        missing_render = [series.key for series in chart.series if series.render is None]
        if missing_render:
            issues.append(f"Composed chart series must declare render: {missing_render}")

    for row_index, row in enumerate(chart.data, start=1):
        if x_key and x_key not in row:
            issues.append(f"Row {row_index} is missing x_key '{x_key}'")

        for series in chart.series:
            series_key = series.key.strip()
            if not series_key:
                issues.append("Series key must not be empty")
                continue
            if not series.label.strip():
                issues.append(f"Series '{series_key}' label must not be empty")
            if series_key not in row:
                issues.append(f"Row {row_index} is missing series key '{series_key}'")
                continue
            if not _is_numeric_value(row[series_key]):
                issues.append(
                    f"Row {row_index} series '{series_key}' must be numeric; "
                    f"got {row[series_key]!r}"
                )

    value_format = chart.options.value_format.strip()
    if value_format and not _VALUE_FORMAT_RE.fullmatch(value_format):
        issues.append(f"Invalid value_format: {chart.options.value_format!r}")

    if chart.options.y_domain and len(chart.options.y_domain) != 2:
        issues.append("y_domain must be empty or contain exactly two numeric values")

    return issues


# ──────────────────────────────────────────────────────────────────
# LLM generation defaults
# ──────────────────────────────────────────────────────────────────

_DEFAULT_TEMPERATURE = 0.2
_DEFAULT_MAX_ATTEMPTS = 2


def _emit_data_chart_cost(
    *,
    model: str,
    usage: dict[str, int],
    completion: object,
) -> None:
    """Emit one Spec 022 cost entry for a data-chart LLM attempt."""
    from ....graph.cost_tracking import build_cost_entry, collect_tool_cost_entry, infer_provider

    try:
        cost_usd, cost_source = compute_litellm_completion_cost(
            model=model,
            completion=completion,
            tool_name="data_chart",
        )
        collect_tool_cost_entry(
            build_cost_entry(
                provider=infer_provider(model),
                model=model,
                node_name="tool",
                tool_name="data_chart",
                operation="chart_generation",
                origin="lra",
                input_tokens=usage["input_tokens"],
                output_tokens=usage["output_tokens"],
                cost_usd=cost_usd,
                cost_source=cost_source,
            )
        )
    except Exception as exc:
        logger.warning(
            "data_chart_cost_emission_failed",
            model=model,
            error=str(exc)[:200],
        )


async def _generate_data_chart(
    query: str,
    max_attempts: int = 0,
) -> DataChartSpec:
    """Generate a structured data chart with validation and retry feedback."""
    config = get_tool_llm_config()
    from ....core.config import get_tools_config

    utility_cfg = get_tools_config().utility
    dcfg = getattr(utility_cfg, "data_chart", None)
    cfg_temp: float = getattr(dcfg, "temperature", _DEFAULT_TEMPERATURE)
    if max_attempts <= 0:
        max_attempts = int(getattr(dcfg, "max_attempts", _DEFAULT_MAX_ATTEMPTS))

    messages: list[dict[str, str]] = [
        {"role": "system", "content": DATA_CHART_SYSTEM_PROMPT},
        {"role": "user", "content": query},
    ]

    last_result: DataChartSpec | None = None
    last_issues: list[str] = []

    for attempt in range(max_attempts):
        temp = cfg_temp if attempt == 0 else max(0.1, cfg_temp - 0.1)
        create_kwargs: dict[str, Any] = {
            "model": config.model,
            "messages": messages,
            "response_model": DataChartSpec,
            "temperature": temp,
            "max_retries": 2,
            **config.vertex_kwargs,
        }
        result, completion = await config.instructor_client.chat.completions.create_with_completion(
            **create_kwargs,
        )
        usage = extract_litellm_usage(completion)
        _emit_data_chart_cost(model=config.model, usage=usage, completion=completion)

        logger.debug(
            "data_chart_generated",
            query=query[:80],
            chart_type=result.type,
            rows=len(result.data),
            series_count=len(result.series),
            attempt=attempt + 1,
            input_tokens=usage["input_tokens"],
            output_tokens=usage["output_tokens"],
        )

        sanitized = _sanitize_data_chart(result)
        last_result = sanitized
        last_issues = _validate_data_chart(sanitized)

        if not last_issues:
            logger.debug("data_chart_validation_passed", attempt=attempt + 1)
            return sanitized

        logger.warning(
            "data_chart_validation_issues",
            issues=last_issues,
            attempt=attempt + 1,
        )

        if attempt < max_attempts - 1:
            fix_prompt = DATA_CHART_FIX_PROMPT.format(
                issues="\n".join(f"- {issue}" for issue in last_issues),
                chart_json=_frontend_chart_json(sanitized, indent=2),
            )
            messages = [
                {"role": "system", "content": DATA_CHART_SYSTEM_PROMPT},
                {"role": "user", "content": fix_prompt},
            ]

    if last_result is None:
        raise RuntimeError("Data chart generation failed: no result produced")

    raise ValueError(
        "Data chart validation failed: " + "; ".join(last_issues),
    )


@tool("data_chart")
async def data_chart_tool(query: str) -> dict[str, Any]:
    """Generate a structured data chart from a natural language description.

    WHEN TO USE: numeric or categorical data visualization requests such as
    trends, category comparisons, distributions, correlations, scores,
    market share, or mixed metric charts.

    DO NOT USE for structural diagrams such as flows, sequences, mindmaps,
    architecture, or relationship diagrams; those belong to mermaid_chart.

    Args:
        query: Natural language description of the chart to generate.

    Returns:
        Dictionary with chart_type, title, and chart_json wrapped in a
        fenced data-chart code block.
    """
    try:
        output = await _generate_data_chart(query)

        chart_json = _frontend_chart_json(output, indent=2)
        fenced = f"```data-chart\n{chart_json}\n```"

        logger.info(
            "data_chart_tool_success",
            chart_type=output.type,
            title=output.title,
            rows=len(output.data),
            series_count=len(output.series),
        )

        return {
            "chart_type": output.type,
            "title": output.title or "Data Chart",
            "chart_json": fenced,
        }

    except Exception as e:
        logger.error("data_chart_tool_error", error=str(e), query=query[:80])
        return {
            "error": f"Failed to generate data chart: {e}",
            "query": query[:200],
        }
