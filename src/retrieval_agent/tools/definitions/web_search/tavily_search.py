"""Tavily web search tool - quick internet search for current information."""

import os

import structlog
from langchain_core.tools import BaseTool

logger = structlog.get_logger()


def create_tavily_search_tool(api_key: str | None = None) -> BaseTool | None:
    """Create Tavily web search tool.

    This tool performs quick web searches for current information.

    Args:
        api_key: Tavily API key (defaults to TAVILY_API_KEY env var)

    Returns:
        TavilySearch tool instance, or None if unavailable
    """
    key = api_key or os.environ.get("TAVILY_API_KEY")
    if not key:
        logger.info(
            "tavily_tool_disabled",
            tool="tavily_search",
            reason="TAVILY_API_KEY not set",
        )
        return None

    try:
        from langchain_tavily import TavilySearch

        from ....core.config import get_tools_config

        cfg = get_tools_config().web_search.tavily_search
        return TavilySearch(
            tavily_api_key=key,
            max_results=getattr(cfg, "max_results", 5),
            search_depth=getattr(cfg, "search_depth", "basic"),
            include_answer=True,
            include_raw_content=False,
            name="tavily_search",
            description=(
                "Search the web for current, real-time information. "
                "WHEN TO USE: any question about recent events, news, current prices, "
                "live data, facts that change over time, people, companies, or topics "
                "where your training data may be outdated. Also use when the user says "
                "'latest', 'current', 'today', 'recent', or asks about anything that "
                "happened after your knowledge cutoff. Returns up to 5 results with "
                "titles, URLs, and content snippets. For deeper research needing more "
                "sources, use tavily_deep instead."
            ),
        )
    except ImportError:
        logger.warning("langchain_tavily_not_installed")
        return None
    except Exception as e:
        logger.error("tavily_tool_creation_failed", error=str(e))
        return None
