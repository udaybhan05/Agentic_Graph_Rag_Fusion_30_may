"""Tavily crawl tool — structured site crawling from a root URL."""

import asyncio
import os

import structlog
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

logger = structlog.get_logger()

_DEFAULT_TIMEOUT = 60.0


class TavilyCrawlInput(BaseModel):
    """Input schema for the crawl tool."""

    url: str = Field(description="Starting URL to crawl from")
    max_depth: int = Field(default=2, description="Maximum crawl depth from the root URL")
    max_breadth: int = Field(
        default=5, description="Maximum number of pages to crawl per depth level"
    )


def create_tavily_crawl_tool(api_key: str | None = None) -> BaseTool | None:
    """Create Tavily crawl tool for structured website crawling.

    Starts from a root URL and follows links to discover and extract content
    across multiple pages of a website.

    Args:
        api_key: Tavily API key (defaults to TAVILY_API_KEY env var)

    Returns:
        StructuredTool instance with timeout protection, or None if unavailable
    """
    key = api_key or os.environ.get("TAVILY_API_KEY")
    if not key:
        logger.info("tavily_tool_disabled", tool="tavily_crawl", reason="TAVILY_API_KEY not set")
        return None

    try:
        from langchain_tavily import TavilyCrawl

        from ....core.config import get_tools_config

        cfg = get_tools_config().web_search.tavily_crawl
        timeout_secs = getattr(cfg, "timeout_seconds", _DEFAULT_TIMEOUT)

        crawl_api = TavilyCrawl(tavily_api_key=key)

        async def _crawl(url: str, max_depth: int = 2, max_breadth: int = 5) -> str:
            logger.info("tavily_crawl_start", url=url, max_depth=max_depth, max_breadth=max_breadth)
            try:
                async with asyncio.timeout(timeout_secs):
                    result = await crawl_api.ainvoke(
                        {
                            "url": url,
                            "max_depth": max_depth,
                            "max_breadth": max_breadth,
                        }
                    )
                    return str(result)
            except TimeoutError:
                logger.warning("tavily_crawl_timeout", url=url, timeout=timeout_secs)
                return f"Website crawl timed out after {timeout_secs}s. Try reducing max_depth or limit."

        return StructuredTool.from_function(
            coroutine=_crawl,
            name="tavily_crawl",
            description=(
                "Crawl a website starting from a root URL, following links to "
                "discover and extract content across multiple pages. WHEN TO USE: "
                "when you need information spread across several pages of the same "
                "website, e.g. 'crawl the emagine.com careers section and list all "
                "open roles'. Provide the starting URL and optionally set max_depth "
                "and limit to control scope."
            ),
            args_schema=TavilyCrawlInput,
        )
    except ImportError:
        logger.warning("langchain_tavily_not_installed")
        return None
    except Exception as e:
        logger.error("tavily_crawl_tool_creation_failed", error=str(e))
        return None
