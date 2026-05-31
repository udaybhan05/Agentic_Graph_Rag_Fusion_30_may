"""Tavily extract tool — structured URL parameter, no NL parsing.

Accepts a list of URLs directly via native function calling.
The agent provides URLs explicitly (e.g. from tavily_search results)
instead of embedding them in a natural language query string.

Previous design accepted a `query: str` and internally parsed URLs
from it, which caused schema mismatches: the LLM naturally tried to
pass `url='...'` (which didn't exist in the schema) instead of
embedding the URL inside a `query` string.
"""

import asyncio
import os
from typing import Any

import structlog
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

logger = structlog.get_logger()


class TavilyExtractInput(BaseModel):
    """Input schema for the Tavily extract tool.

    Accepts ``urls`` (list) **or** ``url`` (single string).
    LLMs often guess ``url`` (singular) on first attempt, so we
    accept both forms and normalise internally.
    """

    urls: list[str] = Field(
        default_factory=list,
        description=(
            "List of URLs to extract content from. "
            "Example: ['https://example.com/article']. "
            "Pass URLs obtained from tavily_search results or "
            "provided by the user."
        ),
    )
    url: str | None = Field(
        default=None,
        description="Single URL (convenience alias — prefer urls list).",
    )


def create_tavily_extract_tool(api_key: str | None = None) -> BaseTool | None:
    """Create Tavily extract tool with structured URL input.

    Args:
        api_key: Tavily API key (defaults to TAVILY_API_KEY env var)

    Returns:
        StructuredTool instance, or None if unavailable
    """
    key = api_key or os.environ.get("TAVILY_API_KEY")
    if not key:
        logger.info(
            "tavily_tool_disabled",
            tool="tavily_extract",
            reason="TAVILY_API_KEY not set",
        )
        return None

    try:
        from langchain_tavily import TavilyExtract

        from ....core.config import get_tools_config

        extract_cfg = get_tools_config().web_search.tavily_extract
        timeout_secs = getattr(extract_cfg, "timeout_seconds", 25.0)

        extract_api = TavilyExtract(
            tavily_api_key=key,
            extract_depth="advanced",
            include_images=False,
        )

        async def _extract(
            urls: list[str] | None = None,
            url: str | None = None,
        ) -> dict[str, Any]:
            """Extract full text content from web page URLs.

            Args:
                urls: List of URLs to extract content from
                url: Single URL (convenience alias)

            Returns:
                Extracted content from the URLs with metadata
            """
            # Normalise: merge url (singular) into urls (list)
            all_urls = list(urls or [])
            if url and url not in all_urls:
                all_urls.append(url)

            if not all_urls:
                logger.warning("tavily_extract_no_urls")
                return {
                    "error": "No URLs provided",
                    "results": [],
                }

            # Clean URLs (strip trailing punctuation)
            cleaned = [u.rstrip(".,;:!?") for u in all_urls if u.strip()]
            if not cleaned:
                logger.warning("tavily_extract_no_valid_urls")
                return {
                    "error": "No valid URLs after cleaning",
                    "results": [],
                }

            logger.info(
                "tavily_extract_start",
                url_count=len(cleaned),
                urls=cleaned[:3],
            )

            try:
                async with asyncio.timeout(timeout_secs):
                    result = await asyncio.to_thread(extract_api.invoke, {"urls": cleaned})

                logger.info(
                    "tavily_extract_complete",
                    url_count=len(cleaned),
                    result_count=(
                        len(result.get("results", [])) if isinstance(result, dict) else 0
                    ),
                )

                return result

            except TimeoutError:
                logger.warning(
                    "tavily_extract_timeout",
                    timeout=timeout_secs,
                    urls=cleaned,
                )
                return {
                    "error": f"URL extraction timed out after {timeout_secs}s",
                    "results": [],
                }
            except Exception as e:
                logger.error(
                    "tavily_extract_failed",
                    error=str(e),
                    urls=cleaned,
                )
                return {"error": str(e), "results": []}

        return StructuredTool.from_function(
            coroutine=_extract,
            name="tavily_extract",
            description=(
                "Extract the full text content from one or more web page URLs. "
                "WHEN TO USE: after tavily_search returned promising URLs that you "
                "want to read in full, or when the user provides a specific URL and "
                "asks 'what does this page say?' or 'summarise this article'. "
                "Pass the URL(s) directly in the urls list."
            ),
            args_schema=TavilyExtractInput,
        )

    except ImportError:
        logger.warning("langchain_tavily_not_installed")
        return None
    except Exception as e:
        logger.error("tavily_extract_tool_creation_failed", error=str(e))
        return None
