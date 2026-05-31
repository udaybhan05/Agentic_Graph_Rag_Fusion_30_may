"""Summarize tool - LLM-powered abstractive summarization.

Accepts a natural language query containing the text to summarize
(e.g. "summarize this: [long text]" or just raw text). Uses a single
LLM call that both infers the desired style and produces the summary.
"""

from typing import Any

import structlog
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from ._llm_helpers import get_tool_llm_config

logger = structlog.get_logger()

SUMMARIZE_SYSTEM_PROMPT = (
    "You are a precise summarization assistant. "
    "The user will provide text to summarize, possibly with style "
    "instructions (e.g. 'give me bullet points', 'detailed summary', "
    "'brief overview'). "
    "\n\nRules:"
    "\n- If no style is specified, produce a concise 2-3 sentence summary."
    "\n- If the user asks for bullets/points, use a bullet list."
    "\n- If the user asks for detail, write a thorough paragraph."
    "\n- Capture the key points, main arguments, and important details."
    "\n- Do NOT add information not present in the original text."
    "\n- Output only the summary, no preamble or meta-commentary."
)


class SummarizationResult(BaseModel):
    """Structured result from LLM summarization."""

    summary: str = Field(description="The generated summary text")
    detected_style: str = Field(
        description=("Style detected from the query: 'concise', 'detailed', or 'bullets'"),
    )


@tool("summarize")
async def summarize_text_tool(query: str) -> dict[str, Any]:
    """Summarize text using an LLM for high-quality abstractive summaries.

    WHEN TO USE: when the user provides a long block of text and asks for a
    summary, key points, TL;DR, or condensed version. Also useful after
    tavily_extract returns long page content that needs condensing. Supports
    different styles: concise (2-3 sentences), detailed (thorough paragraph),
    or bullet points.

    Args:
        query: Text to summarize, optionally prefixed with style instructions.
            Example: "give me bullet points of: [text]" or just raw text.

    Returns:
        Summary text with metadata (model used, original length, style)
    """
    if not query or not query.strip():
        return {"error": "Empty text provided", "summary": ""}

    # Truncate very long texts to stay within token limits
    from ....core.config import get_tools_config

    tool_cfg = get_tools_config().utility.summarize
    max_input_chars = getattr(tool_cfg, "max_input_chars", 30000)
    truncated = len(query) > max_input_chars
    input_text = query[:max_input_chars] if truncated else query

    try:
        config = get_tool_llm_config()

        # Single LLM call: style detection + summarization
        create_kwargs: dict[str, Any] = {
            "model": config.model,
            "messages": [
                {"role": "system", "content": SUMMARIZE_SYSTEM_PROMPT},
                {"role": "user", "content": input_text},
            ],
            "response_model": SummarizationResult,
            "max_tokens": getattr(tool_cfg, "max_tokens", 1024),
            "temperature": getattr(tool_cfg, "temperature", 0.1),
            "max_retries": 2,
            **config.vertex_kwargs,
        }
        result = await config.instructor_client.chat.completions.create(
            **create_kwargs,
        )

        logger.debug(
            "summarize_tool_success",
            style=result.detected_style,
            input_chars=len(input_text),
        )

        return {
            "summary": result.summary.strip(),
            "style": result.detected_style,
            "original_length": len(query),
            "truncated": truncated,
            "model": config.model,
        }

    except Exception as e:
        logger.error("summarize_tool_error", error=str(e))
        return {
            "error": f"Summarization failed: {str(e)}",
            "summary": "",
        }
