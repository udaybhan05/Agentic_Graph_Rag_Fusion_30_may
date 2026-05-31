"""Unified web search tool — LLM adaptively chooses search depth.

Replaces the separate tavily_search and tavily_deep tools with a single tool
where the LLM controls the search_depth parameter based on query complexity.
"""

import asyncio
import os
from typing import Literal

import structlog
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

logger = structlog.get_logger()


class WebSearchInput(BaseModel):
    """Input schema for the unified web search tool."""

    query: str = Field(description="The search query")
    search_depth: Literal["basic", "advanced"] = Field(
        default="basic",
        description=(
            "Search depth. Use 'basic' (default) for quick factual lookups — "
            "returns up to 5 results with snippets. Use 'advanced' for complex "
            "research questions, multi-faceted topics, or when you need full "
            "page content from more sources — returns up to 10 results with "
            "raw content. Choose 'advanced' when: comparing multiple entities, "
            "analyzing trends, investigating a topic in depth, or when a previous "
            "basic search returned insufficient information."
        ),
    )


def create_web_search_tool(api_key: str | None = None) -> BaseTool | None:
    """Create unified web search tool with LLM-controlled search depth.

    Internally creates two TavilySearch instances (basic + advanced) and routes
    based on the LLM's search_depth parameter choice. This is necessary because
    ``include_raw_content`` is a constructor-only parameter on TavilySearch.

    Args:
        api_key: Tavily API key (defaults to TAVILY_API_KEY env var)

    Returns:
        StructuredTool instance, or None if API key unavailable
    """
    key = api_key or os.environ.get("TAVILY_API_KEY")
    if not key:
        logger.info("tavily_tool_disabled", tool="web_search", reason="TAVILY_API_KEY not set")
        return None

    try:
        from langchain_tavily import TavilySearch

        from ....core.config import get_tools_config

        cfg = get_tools_config().web_search.web_search

        basic = TavilySearch(
            tavily_api_key=key,
            max_results=getattr(cfg, "max_results_basic", 5),
            search_depth="basic",
            include_answer=True,
            include_raw_content=False,
        )

        advanced = TavilySearch(
            tavily_api_key=key,
            max_results=getattr(cfg, "max_results_advanced", 10),
            search_depth="advanced",
            include_answer=True,
            include_raw_content=True,
        )

        timeout_secs = getattr(cfg, "timeout_seconds", 20.0)

        async def _search(query: str, search_depth: str = "basic") -> str:
            engine = advanced if search_depth == "advanced" else basic
            logger.info("web_search_invoked", depth=search_depth, query=query[:80])
            try:
                async with asyncio.timeout(timeout_secs):
                    result = await engine.ainvoke({"query": query})
                    return str(result)
            except TimeoutError:
                logger.warning("web_search_timeout", depth=search_depth, timeout=timeout_secs)
                return f"Web search timed out after {timeout_secs}s. Try a simpler query."

        return StructuredTool.from_function(
            coroutine=_search,
            name="web_search",
            description=(
                "Search the web for current, real-time information. Adaptively choose "
                "search depth: 'basic' for quick factual lookups (5 results, snippets), "
                "'advanced' for complex research needing thorough coverage (10 results, "
                "full page content). Use 'basic' by default. Escalate to 'advanced' when "
                "the question is complex, multi-faceted, involves comparisons, or when "
                "you need detailed source material."
            ),
            args_schema=WebSearchInput,
        )
    except ImportError:
        logger.warning("langchain_tavily_not_installed")
        return None
    except Exception as e:
        logger.error("web_search_tool_creation_failed", error=str(e))
        return None
