"""Shared LLM helpers for utility tools.

Provides a lightweight way to get an instructor-wrapped LiteLLM client
with the correct model and Vertex AI config from settings.yaml.
Utility tools use this for internal LLM calls (param extraction,
summarization, etc.) without duplicating config setup.
"""

import os
from dataclasses import dataclass

import instructor
import litellm
import structlog

from ....core.config import get_settings

logger = structlog.get_logger()


@dataclass(frozen=True)
class ToolLLMConfig:
    """LLM configuration resolved from settings for tool-internal use."""

    model: str
    vertex_kwargs: dict[str, str]
    instructor_client: instructor.AsyncInstructor


def get_tool_llm_config() -> ToolLLMConfig:
    """Build an instructor client + model config from settings.yaml.

    Uses the same generation model configured for the main pipeline.
    Handles Vertex AI project/location setup automatically.

    Returns:
        ToolLLMConfig with model name, vertex kwargs, and instructor client
    """
    settings = get_settings().generation

    vertex_kwargs: dict[str, str] = {}
    if settings.model.startswith("vertex_ai/"):
        project = settings.google.project or os.environ.get("GOOGLE_CLOUD_PROJECT", "")
        location = settings.google.location or os.environ.get(
            "GOOGLE_CLOUD_LOCATION", "europe-west4"
        )
        if project:
            vertex_kwargs["vertex_project"] = project
        if location:
            vertex_kwargs["vertex_location"] = location

    client = instructor.from_litellm(
        litellm.acompletion,
        mode=instructor.Mode.JSON,
    )

    return ToolLLMConfig(
        model=settings.model,
        vertex_kwargs=vertex_kwargs,
        instructor_client=client,
    )


def _non_negative_int(value: object, default: int = 0) -> int:
    """Best-effort conversion for provider token counts."""
    if not isinstance(value, int | float | str):
        return default
    try:
        return max(int(value or default), 0)
    except (TypeError, ValueError):
        return default


def extract_litellm_usage(completion: object) -> dict[str, int]:
    """Extract normalized token usage from a LiteLLM completion object.

    LiteLLM normalizes OpenAI-style ``usage`` onto provider responses, but
    mocks and some providers can still omit it. Missing or malformed fields
    are returned as zero rather than failing the chart generation path.
    """
    usage_obj = getattr(completion, "usage", None)
    input_tokens = _non_negative_int(getattr(usage_obj, "prompt_tokens", 0))
    output_tokens = _non_negative_int(getattr(usage_obj, "completion_tokens", 0))
    total_tokens = _non_negative_int(
        getattr(usage_obj, "total_tokens", input_tokens + output_tokens),
    )

    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
    }


def compute_litellm_completion_cost(
    *,
    model: str,
    completion: object,
    tool_name: str,
) -> tuple[float, str]:
    """Compute LiteLLM completion cost without failing utility generation."""
    try:
        cost_usd = float(litellm.completion_cost(completion_response=completion, model=model))
        return cost_usd, "computed"
    except Exception as exc:
        logger.warning(
            "utility_tool_cost_computation_failed",
            tool_name=tool_name,
            model=model,
            error=str(exc)[:200],
        )
        return 0.0, "zero_fallback"
