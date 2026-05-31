"""Web research tool — autonomous deep web research via Tavily Research API."""

import asyncio
import os

import structlog
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

logger = structlog.get_logger()

_DEFAULT_TIMEOUT = 120.0


class WebResearchInput(BaseModel):
    """Input schema for the web research tool."""

    query: str = Field(description="Research topic or question to investigate in depth")


def create_web_research_tool(api_key: str | None = None) -> BaseTool | None:
    """Create web research tool for autonomous deep research.

    Performs autonomous, multi-step web research and produces a structured
    report. Significantly more thorough than web_search with advanced depth.

    Args:
        api_key: Tavily API key (defaults to TAVILY_API_KEY env var)

    Returns:
        StructuredTool instance with timeout protection, or None if unavailable
    """
    key = api_key or os.environ.get("TAVILY_API_KEY")
    if not key:
        logger.info("tavily_tool_disabled", tool="web_research", reason="TAVILY_API_KEY not set")
        return None

    try:
        from langchain_tavily import TavilyResearch

        from ....core.config import get_tools_config

        cfg = get_tools_config().web_search.web_research
        timeout_secs = getattr(cfg, "timeout_seconds", _DEFAULT_TIMEOUT)

        research_api = TavilyResearch(tavily_api_key=key)

        async def _research(query: str) -> str:
            logger.info("web_research_start", query=query[:80])
            try:
                async with asyncio.timeout(timeout_secs):
                    result = await research_api.ainvoke({"query": query})
                    return str(result)
            except TimeoutError:
                logger.warning("web_research_timeout", query=query[:80], timeout=timeout_secs)
                return (
                    f"Deep web research timed out after {timeout_secs}s. "
                    "Try a narrower research topic or use web_search for faster results."
                )

        return StructuredTool.from_function(
            coroutine=_research,
            name="web_research",
            description=(
                "Perform autonomous deep web research on a topic, producing a "
                "comprehensive research report with citations. WHEN TO USE: for "
                "complex research tasks that require synthesizing information from "
                "many sources, e.g. 'research the competitive landscape of AI "
                "consulting in Europe'. This is significantly slower and more "
                "expensive than web_search — use only for thorough investigations "
                "where depth matters more than speed."
            ),
            args_schema=WebResearchInput,
        )
    except ImportError:
        logger.warning("langchain_tavily_not_installed")
        return None
    except Exception as e:
        logger.error("web_research_tool_creation_failed", error=str(e))
        return None
