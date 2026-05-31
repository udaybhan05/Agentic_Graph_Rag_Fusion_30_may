"""Tavily deep research tool - comprehensive web research with detailed analysis."""

import os

import structlog
from langchain_core.tools import BaseTool

logger = structlog.get_logger()


def create_tavily_deep_tool(api_key: str | None = None) -> BaseTool | None:
    """Create Tavily deep research tool.

    This tool performs comprehensive web research with more sources
    and detailed analysis.

    Args:
        api_key: Tavily API key (defaults to TAVILY_API_KEY env var)

    Returns:
        TavilySearch tool instance configured for deep search, or None
    """
    key = api_key or os.environ.get("TAVILY_API_KEY")
    if not key:
        logger.info(
            "tavily_tool_disabled",
            tool="tavily_deep",
            reason="TAVILY_API_KEY not set",
        )
        return None

    try:
        from langchain_tavily import TavilySearch

        from ....core.config import get_tools_config

        cfg = get_tools_config().web_search.tavily_deep
        return TavilySearch(
            tavily_api_key=key,
            max_results=getattr(cfg, "max_results", 10),
            search_depth=getattr(cfg, "search_depth", "advanced"),
            include_answer=True,
            include_raw_content=True,
            name="tavily_deep",
            description=(
                "Perform deep, comprehensive web research with up to 10 sources and "
                "full raw content. WHEN TO USE: complex research questions, multi-faceted "
                "topics, comparative analysis, or when tavily_search returned insufficient "
                "information. This is slower and more expensive than tavily_search but "
                "provides much richer and more detailed results. Use tavily_search first "
                "for simple factual queries; escalate to tavily_deep for thorough investigation."
            ),
        )
    except ImportError:
        logger.warning("langchain_tavily_not_installed")
        return None
    except Exception as e:
        logger.error("tavily_deep_tool_creation_failed", error=str(e))
        return None
