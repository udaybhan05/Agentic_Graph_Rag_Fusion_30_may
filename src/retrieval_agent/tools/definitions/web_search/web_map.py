"""Web map tool — discover website URL structure via Tavily Map API."""

import asyncio
import os

import structlog
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

logger = structlog.get_logger()

_DEFAULT_TIMEOUT = 20.0


class WebMapInput(BaseModel):
    """Input schema for the web map tool."""

    url: str = Field(description="Root URL of the website to map")


def create_web_map_tool(api_key: str | None = None) -> BaseTool | None:
    """Create web map tool for discovering website URL structure.

    Maps out the URL hierarchy of a website without extracting full content,
    useful for understanding site structure before targeted crawling.

    Args:
        api_key: Tavily API key (defaults to TAVILY_API_KEY env var)

    Returns:
        StructuredTool instance with timeout protection, or None if unavailable
    """
    key = api_key or os.environ.get("TAVILY_API_KEY")
    if not key:
        logger.info("tavily_tool_disabled", tool="web_map", reason="TAVILY_API_KEY not set")
        return None

    try:
        from langchain_tavily import TavilyMap

        from ....core.config import get_tools_config

        cfg = get_tools_config().web_search.web_map
        timeout_secs = getattr(cfg, "timeout_seconds", _DEFAULT_TIMEOUT)

        map_api = TavilyMap(tavily_api_key=key)

        async def _map(url: str) -> str:
            logger.info("web_map_start", url=url)
            try:
                async with asyncio.timeout(timeout_secs):
                    result = await map_api.ainvoke({"url": url})
                    return str(result)
            except TimeoutError:
                logger.warning("web_map_timeout", url=url, timeout=timeout_secs)
                return f"URL mapping timed out after {timeout_secs}s. The site may be too large."

        return StructuredTool.from_function(
            coroutine=_map,
            name="web_map",
            description=(
                "Map out the URL structure of a website to discover available pages "
                "and sections. WHEN TO USE: before crawling a large site, to identify "
                "which sections are relevant. Also useful when the user wants to "
                "understand what content a website offers. Returns a structured list "
                "of URLs organized by path hierarchy."
            ),
            args_schema=WebMapInput,
        )
    except ImportError:
        logger.warning("langchain_tavily_not_installed")
        return None
    except Exception as e:
        logger.error("web_map_tool_creation_failed", error=str(e))
        return None
