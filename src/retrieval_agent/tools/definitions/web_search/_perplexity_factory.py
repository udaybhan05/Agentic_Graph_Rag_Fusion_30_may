"""Shared factory for Perplexity Sonar tools.

All four Perplexity tools follow the same pattern — resolve API key,
read model/timeout from config, call the shared streaming client, and
format output.  This module extracts that shared logic so each tool
file becomes a thin re-export.
"""

import os

import structlog
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

logger = structlog.get_logger()


class PerplexityInput(BaseModel):
    """Shared input schema for all Perplexity tools."""

    query: str = Field(description="The query or question to send to Perplexity AI")


def _create_perplexity_tool(
    api_key: str | None,
    *,
    name: str,
    config_attr: str,
    default_model: str,
    default_timeout: float,
    description: str,
    stream_progress: bool = False,
) -> BaseTool | None:
    """Parameterized factory shared by all Perplexity tools.

    Args:
        api_key: Perplexity API key (falls back to ``PERPLEXITY_API_KEY`` env var).
        name: Tool name registered with LangGraph (e.g. ``perplexity_search``).
        config_attr: Attribute name on ``ToolsConfig.web_search`` (e.g. ``perplexity_search``).
        default_model: Sonar model ID used when config is missing.
        default_timeout: Timeout in seconds used when config is missing.
        description: LLM-facing tool description.
        stream_progress: When ``True``, use Perplexity's concise stream mode
            and emit ``tool_call_progress`` AG-UI custom events with
            intermediate reasoning steps (thoughts, search keywords).

    Returns:
        A ``StructuredTool`` instance, or ``None`` if no API key is available.
    """
    key = api_key or os.environ.get("PERPLEXITY_API_KEY") or ""
    if not key:
        logger.info("perplexity_tool_disabled", tool=name, reason="PERPLEXITY_API_KEY not set")
        return None

    async def _invoke(query: str) -> str:
        from ....core.config import get_tools_config
        from ._perplexity_client import format_perplexity_output, get_perplexity_client

        cfg = getattr(get_tools_config().web_search, config_attr)
        model = getattr(cfg, "model", default_model)
        timeout = float(getattr(cfg, "timeout_seconds", default_timeout))
        endpoint = getattr(cfg, "endpoint", "/v1/sonar")
        search_type = getattr(cfg, "search_type", None) or None
        progress_enabled = stream_progress and getattr(cfg, "stream_progress", True)

        on_reasoning = None
        if progress_enabled:

            async def on_reasoning(thought: str, keywords: list[str]) -> None:
                await adispatch_custom_event(
                    "tool_call_progress",
                    {
                        "tool_name": name,
                        "thought": thought,
                        "search_keywords": keywords,
                    },
                )

        client = get_perplexity_client(key)
        result = await client.complete_stream(
            model=model,
            query=query,
            timeout=timeout,
            endpoint=endpoint,
            search_type=search_type,
            stream_mode="concise" if progress_enabled else "full",
            on_reasoning_step=on_reasoning,
        )

        if isinstance(result, str):
            return result

        # --- Spec 022: capture Perplexity cost via contextvar ---
        usage = result.get("usage") or {}
        if usage:
            from ....graph.cost_tracking import (
                attach_tool_cost_to_current_span,
                build_cost_entry,
                collect_tool_cost_entry,
                compute_llm_cost,
            )

            # Try direct API cost first, fall back to token-based
            api_cost = (usage.get("cost") or {}).get("total_cost")
            in_tok = usage.get("prompt_tokens", 0)
            out_tok = usage.get("completion_tokens", 0)
            if api_cost is not None:
                cost_usd, cost_source = float(api_cost), "api_response"
            else:
                cost_usd, cost_source = compute_llm_cost(f"perplexity/{model}", in_tok, out_tok)

            collect_tool_cost_entry(
                build_cost_entry(
                    provider="perplexity",
                    model=model,
                    node_name="tool",
                    tool_name=name,
                    # Spec 022 semantic fix: Perplexity is an external
                    # vendor API, not LRA's own LLM. Tagging it
                    # ``origin="perplexity"`` keeps ``origin="lra"``
                    # restricted to LRA-side LLM calls (gate / agent /
                    # direct_response / judge), which makes
                    # ``SUM(cost_usd) WHERE origin='lra'`` match the
                    # ``lra_cost_usd`` shown on ``ExecutionMeta``.
                    origin="perplexity",
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cost_usd=cost_usd,
                    cost_source=cost_source,
                )
            )
            # Spec 022 Phoenix follow-up — also stamp the active LangChain
            # tool span so per-call cost is filterable in Phoenix UI without
            # going through the finalize aggregate.
            attach_tool_cost_to_current_span(
                tool_name=name,
                cost_usd=cost_usd,
                cost_source=cost_source,
                model=model,
            )

        return format_perplexity_output(result)

    return StructuredTool.from_function(
        coroutine=_invoke,
        name=name,
        description=description,
        args_schema=PerplexityInput,
    )


# ---- Public factory functions (one per tool) ----


def create_perplexity_search_tool(api_key: str | None = None) -> BaseTool | None:
    """Create Perplexity quick search tool (Sonar model)."""
    return _create_perplexity_tool(
        api_key,
        name="perplexity_search",
        config_attr="perplexity_search",
        default_model="sonar",
        default_timeout=10,
        description=(
            "Fast web search returning concise, cited answers to factual queries. "
            "Use for current events, news, prices, people, companies, or any "
            "question requiring up-to-date web information. Returns an answer "
            "with numbered source URLs."
        ),
    )


def create_perplexity_ask_tool(api_key: str | None = None) -> BaseTool | None:
    """Create Perplexity ask tool (Sonar Pro model)."""
    return _create_perplexity_tool(
        api_key,
        name="perplexity_ask",
        config_attr="perplexity_ask",
        default_model="sonar-pro",
        default_timeout=30,
        description=(
            "Comprehensive Q&A returning detailed, structured answers with citations. "
            "Use for explanatory or conceptual questions needing more depth than a "
            "quick search. Returns a thorough answer with numbered source URLs."
        ),
    )


def create_perplexity_reason_tool(api_key: str | None = None) -> BaseTool | None:
    """Create Perplexity reasoning tool (Sonar Reasoning Pro model)."""
    return _create_perplexity_tool(
        api_key,
        name="perplexity_reason",
        config_attr="perplexity_reason",
        default_model="sonar-reasoning-pro",
        default_timeout=45,
        stream_progress=True,
        description=(
            "Reasoning-enhanced web search combining evidence with step-by-step "
            "logical analysis. Use for analytical questions requiring inference, "
            "trend analysis, or evaluating claims with supporting data. Returns "
            "an analytical answer with numbered source URLs."
        ),
    )


def create_perplexity_research_tool(api_key: str | None = None) -> BaseTool | None:
    """Create Perplexity deep research tool (Sonar Deep Research model)."""
    return _create_perplexity_tool(
        api_key,
        name="perplexity_research",
        config_attr="perplexity_research",
        default_model="sonar-deep-research",
        stream_progress=True,
        default_timeout=360,
        description=(
            "Deep multi-source web research producing comprehensive synthesis with "
            "citations. Use for complex, multi-faceted research questions requiring "
            "investigation across many sources. Slower than other search tools "
            "(up to 5 minutes). Returns a detailed report with numbered source URLs."
        ),
    )
