"""Domain search tool - vector-focused document retrieval per domain.

Each domain tool executes Weaviate hybrid search against one knowledge
base instance and returns numbered document results for deterministic
citations.

Graph relationship reasoning is intentionally handled by dedicated
domain graph tools (NL->Cypher), not by domain search.
"""

import asyncio
from typing import Any

import structlog
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from ....context.request_context import get_current_user_id
from ....core.http_client import KnowledgeBaseClient
from ....core.types import Failure, RetrievalResult, Success
from ...weaviate_search import weaviate_hybrid_search
from .._formatting import format_confidence_tag, format_metadata_line
from .._metadata import (
    extract_document_id,
    extract_document_title,
    extract_vector_metadata_tags,
    validate_document_id,
)
from .._wallclock import with_wallclock

logger = structlog.get_logger()

_DEFAULT_FUSED_TOP_K = 10


class DomainSearchInput(BaseModel):
    """Input schema for domain search tools."""

    query: str = Field(description="The search query describing what to find")
    limit: int = Field(
        default=10,
        description="Maximum number of results per retrieval method",
    )
    category: str | None = Field(
        default=None,
        description=("Optional document category filter. Leave empty to search all categories."),
    )


_DEFAULT_MAX_CHARS_PER_CHUNK = 3000

_MAX_TITLE_LOOKUPS = 5
_TITLE_LOOKUP_TIMEOUT_SECONDS = 5.0


async def _populate_missing_document_titles(
    results: list[RetrievalResult],
    client: KnowledgeBaseClient,
    domain_id: str,
) -> None:
    """Backfill ``document_title`` using AKB document details when missing.

    Some AKB retrieval payloads include only ``document_id`` in metadata.
    Frontend citation rendering needs a stable title; this helper resolves it
    from ``GET /api/v1/documents/{id}`` and stores it in ``metadata``.

    At most ``_MAX_TITLE_LOOKUPS`` unique document IDs are fetched to bound
    N+1 cost on the critical path.  A dedicated shorter timeout prevents a
    slow AKB from stalling the entire search response for cosmetic metadata.
    """
    pending_ids: dict[str, list[dict[str, Any]]] = {}
    for result in results:
        if not isinstance(result.metadata, dict):
            continue
        if extract_document_title(result.metadata):
            continue
        if not (document_id := extract_document_id(result.metadata)):
            continue
        if not validate_document_id(document_id):
            logger.debug(
                "domain_search_invalid_document_id",
                domain=domain_id,
                document_id=document_id[:60],
            )
            continue
        pending_ids.setdefault(document_id, []).append(result.metadata)

    if not pending_ids:
        return

    ids_to_fetch = dict(list(pending_ids.items())[:_MAX_TITLE_LOOKUPS])

    try:
        async with asyncio.timeout(_TITLE_LOOKUP_TIMEOUT_SECONDS):
            tasks = {
                document_id: asyncio.create_task(client.get_document(document_id))
                for document_id in ids_to_fetch
            }
            responses = await asyncio.gather(*tasks.values(), return_exceptions=True)
    except TimeoutError:
        logger.warning(
            "domain_search_title_lookup_timeout",
            domain=domain_id,
            pending=len(ids_to_fetch),
            timeout_s=_TITLE_LOOKUP_TIMEOUT_SECONDS,
        )
        return

    for document_id, response in zip(tasks.keys(), responses, strict=False):
        if isinstance(response, Exception):
            logger.debug(
                "domain_search_document_title_lookup_exception",
                domain=domain_id,
                document_id=document_id,
                error=str(response),
            )
            continue

        if isinstance(response, Failure):
            logger.debug(
                "domain_search_document_title_lookup_failed",
                domain=domain_id,
                document_id=document_id,
                error=response.error,
            )
            continue

        if not isinstance(response, Success):
            continue

        payload = response.value
        if not isinstance(payload, dict):
            continue
        if not (document_title := extract_document_title(payload)):
            continue

        for metadata in pending_ids[document_id]:
            metadata.setdefault("document_title", document_title)


def _format_results_as_numbered_text(
    results: list[RetrievalResult],
    errors: list[dict[str, Any]],
    domain_id: str,
    max_chars_per_chunk: int = _DEFAULT_MAX_CHARS_PER_CHUNK,
) -> str:
    """Format fused retrieval results as numbered text for deterministic citations.

    The numbered format ``[1] ID: ... Score: ... Source: ...`` serves two purposes:
      1. The LLM sees explicit reference numbers and cites them as ``[1]``, ``[2]``.
      2. Both frontends' ``parseDomainSources`` regex already parses this format.

    This guarantees the LLM's in-text ``[1]`` matches the frontend's source ``[1]``.

    Args:
        results: Fused RetrievalResult list (RRF-ordered)
        errors: Error dicts from failed retrieval sources
        domain_id: Domain identifier (e.g. "legal")
        max_chars_per_chunk: Per-result content cap (prevents context flooding)

    Returns:
        Formatted text string, or "No results found." if empty
    """
    if not results and not errors:
        return "No results found."

    blocks: list[str] = []
    for i, r in enumerate(results, 1):
        content = r.content
        if len(content) > max_chars_per_chunk:
            content = (
                content[:max_chars_per_chunk]
                + f"\n[… truncated from {len(r.content):,} to {max_chars_per_chunk:,} chars]"
            )
        header = f"[{i}] ID: {r.id} Score: {r.score:.4f} Source: {r.source} DataSource: {domain_id}"
        if isinstance(r.metadata, dict):
            document_title = extract_document_title(r.metadata)
            if document_title:
                header += f" DocumentTitle: {document_title}"

        tags: list[str] = []
        ct = format_confidence_tag(r)
        if ct:
            tags.append(ct)
        if isinstance(r.metadata, dict):
            tags.extend(extract_vector_metadata_tags(r.metadata))

        meta_line = format_metadata_line(tags)
        if meta_line:
            blocks.append(f"{header}\n{meta_line}\n{content}")
        else:
            blocks.append(f"{header}\n{content}")

    if errors:
        blocks.append("---")
        for err in errors:
            method = err.get("retrieval_method", "unknown")
            msg = err.get("error", "unknown error")
            blocks.append(f'Note: {method} search failed for domain "{domain_id}": {msg}')

    return "\n\n".join(blocks)


def create_domain_search_tool(
    domain_id: str,
    description: str,
    base_url: str,
    available_categories: list[str] | None = None,
) -> BaseTool:
    """Create a domain-specific document search tool (vector-focused).

    The domain tool is intentionally document/vector oriented. Graph
    traversal is delegated to dedicated graph capability tools to keep
    responsibilities clear and predictable.

    Args:
        domain_id: Unique identifier for this domain (e.g., "legal", "bids")
        description: Human-readable description of what this KB contains
        base_url: Base URL of the agentic-knowledge-base API instance

    Returns:
        A LangChain BaseTool that searches Weaviate for domain documents
    """

    category_hint = (
        ", ".join(sorted(set(available_categories or []))) if available_categories else ""
    )

    async def _domain_search(query: str, limit: int = 10, category: str | None = None) -> str:
        """Execute Weaviate hybrid search for domain documents.

        Returns numbered text so the LLM can cite deterministic ``[1]``
        references and both frontends can parse them with the existing
        ``parseDomainSources`` regex.
        """
        user_id = get_current_user_id() or None
        client = KnowledgeBaseClient(base_url=base_url, user_id=user_id)

        try:
            w_result = await weaviate_hybrid_search(
                query=query,
                client=client,
                limit=limit,
                filters={"document_category": category} if category else None,
            )
            results: list[RetrievalResult] = []
            errors: list[dict[str, Any]] = []

            if isinstance(w_result, Success):
                results = w_result.value
                logger.debug(
                    "domain_search_weaviate_ok",
                    domain=domain_id,
                    count=len(w_result.value),
                )
            elif isinstance(w_result, Failure):
                logger.warning(
                    "domain_search_weaviate_error",
                    domain=domain_id,
                    error=w_result.error,
                )
                errors.append(
                    {
                        "error": w_result.error,
                        "data_source": domain_id,
                        "retrieval_method": "weaviate",
                    }
                )
            elif isinstance(w_result, Exception):
                logger.warning(
                    "domain_search_weaviate_exception",
                    domain=domain_id,
                    error=str(w_result),
                )
                errors.append(
                    {
                        "error": str(w_result),
                        "data_source": domain_id,
                        "retrieval_method": "weaviate",
                    }
                )

            logger.info(
                "domain_search_complete",
                domain=domain_id,
                retrieval_method="weaviate_hybrid",
                result_count=len(results),
                errors=len(errors),
                category_filter=category or "",
            )

            top_results = results[:_DEFAULT_FUSED_TOP_K]
            await _populate_missing_document_titles(top_results, client, domain_id)

            result_text = _format_results_as_numbered_text(
                top_results,
                errors,
                domain_id,
            )
            if category and category_hint:
                return (
                    f"Category filter applied: {category}. "
                    f"Available categories: {category_hint}.\n\n{result_text}"
                )
            return result_text

        finally:
            await client.close()

    async def _domain_search_guarded(
        query: str, limit: int = 10, category: str | None = None
    ) -> str:
        """Wall-clock-bounded entry point. See ``_wallclock.with_wallclock``.

        Vector search on a healthy AKB returns sub-second; anything past
        5s is upstream degradation, not a slow query. Cap at 10s so a
        misbehaving KB pod can't cost the agent 30s × N parallel calls
        (we observed 60s of pure waste in a single turn from two stuck
        vector_search calls). The agent's reflect-and-retry loop already
        handles ``timeout`` cleanly; failing fast lets it adapt.
        """
        return await with_wallclock(
            lambda: _domain_search(query=query, limit=limit, category=category),
            tool_name=f"{domain_id}_vector_search",
            timeout_seconds=10.0,
            log_extra={"domain": domain_id, "query": (query or "")[:80]},
        )

    # Tool name is the bare domain_id (e.g. "legal", "hr") — previously
    # suffixed with "_vector_search".  Downstream consumers (AG-UI clients,
    # golden datasets, CI configs) must use the new names.
    return StructuredTool.from_function(
        coroutine=_domain_search_guarded,
        name=f"{domain_id}_vector_search",
        description=description,
        args_schema=DomainSearchInput,
    )
