"""Weaviate hybrid search tool for LangGraph."""

from typing import Any

import structlog

from ..core.http_client import KnowledgeBaseClient
from ..core.types import Failure, Result, RetrievalResult, failure, success
from ..observability import retriever

logger = structlog.get_logger()


# Allowlist of filter keys honored by the AKB
# ``/api/v1/retrieval/vector-search`` endpoint. The canonical source is
# ``SearchFilters`` in
# ``agentic-knowledge-base/src/app/features/content_retrieval/shared/api/schemas.py``.
# Keep these two in sync — the AKB silently drops unknown keys (Pydantic
# v2 default ``extra="ignore"``), so a typo or a newly-added field would
# otherwise be a silent NO-OP at the search boundary.  When AKB grows
# new filters (e.g. ``document_category``, ``valid_from`` range,
# ``processed_after``), append them here in lockstep with the schema PR.
_AKB_VECTOR_SEARCH_FILTER_ALLOWLIST: frozenset[str] = frozenset(
    {
        "document_id",
        "chunk_index",
        "confidence_score",
        "tags",
    }
)


def _filter_known_keys(
    filters: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Drop unknown filter keys before sending them to AKB.

    Returns the cleaned filters dict (``None`` if nothing remains) and
    the list of dropped keys for logging.  AKB's ``SearchFilters`` model
    silently ignores unknown fields — that is fine on the wire (no 400
    storm) but invisible to the caller, so a category-filtered query
    degrades to corpus-wide search without anyone noticing. We intercept
    the drop here, log a warning, and forward only the keys AKB will
    actually honor. The agent receives correct (un-filtered) results
    either way; it just gets a loud breadcrumb in logs when the filter
    contract drifts.
    """
    if not filters:
        return None, []

    kept: dict[str, Any] = {}
    dropped: list[str] = []
    for key, value in filters.items():
        if key in _AKB_VECTOR_SEARCH_FILTER_ALLOWLIST:
            kept[key] = value
        else:
            dropped.append(key)
    return (kept or None), dropped


@retriever(name="weaviate-hybrid-search", source="weaviate")
async def weaviate_hybrid_search(
    query: str,
    client: KnowledgeBaseClient,
    limit: int = 10,
    alpha: float = 0.5,
    filters: dict[str, Any] | None = None,
    rerank: dict[str, Any] | None = None,
) -> Result[list[RetrievalResult], str]:
    """Execute hybrid search against Weaviate via knowledge-base API.

    Hybrid search combines vector similarity with keyword matching,
    controlled by the alpha parameter. Optionally supports cross-encoder
    reranking for improved precision.

    Args:
        query: Search query string
        client: HTTP client instance for API calls
        limit: Maximum results to return
        alpha: Balance between keyword (0) and vector (1) search
        filters: Optional filters (e.g., {"document_id": "abc-123"})
        rerank: Optional reranking config:
                {"enabled": True, "model": "ms-marco"|"bge-reranker", "top_n": 10}

    Returns:
        Result containing list of RetrievalResult or error message.
        If reranking was applied, each result includes rerank_score.

    Example:
        >>> client = KnowledgeBaseClient()
        >>> result = await weaviate_hybrid_search("billing plans", client)
        >>> if result.is_success():
        ...     for item in result.value:
        ...         print(item.content, item.effective_score)

        >>> # With reranking for better precision:
        >>> result = await weaviate_hybrid_search(
        ...     "billing plans", client,
        ...     rerank={"enabled": True, "model": "ms-marco", "top_n": 5}
        ... )
    """
    safe_filters, dropped_filter_keys = _filter_known_keys(filters)
    if dropped_filter_keys:
        # Make the silent drop loud. Without this warning, a
        # ``filters={"document_category": "annual_reports"}`` call
        # silently degrades to corpus-wide vector search and the agent
        # never sees a hint that its scoping intent was lost. Once AKB
        # honors a new filter key (e.g. ``document_category``), add it
        # to ``_AKB_VECTOR_SEARCH_FILTER_ALLOWLIST`` to silence this
        # warning for that key.
        logger.warning(
            "weaviate_search_dropped_filter_keys",
            dropped_filter_keys=dropped_filter_keys,
            allowed=sorted(_AKB_VECTOR_SEARCH_FILTER_ALLOWLIST),
            query=query[:50],
        )

    result = await client.search_weaviate(
        query=query,
        limit=limit,
        alpha=alpha,
        strategy="hybrid",
        filters=safe_filters,
        rerank=rerank,
    )

    # Handle API failure
    if isinstance(result, Failure):
        return failure(result.error)

    # Spec 022 — capture AKB-reported cost (reranking, embeddings, etc.)
    try:
        from ..graph.cost_tracking import capture_akb_usage

        capture_akb_usage(result.value, tool_name="domain_search")
    except Exception:  # noqa: BLE001 — cost capture must never break retrieval
        logger.debug("akb_cost_capture_failed", tool="domain_search", exc_info=True)

    # Transform API response to RetrievalResult list
    # Response format from knowledge-base (v2025-01-21):
    # {
    #   "results": [
    #     {
    #       "content": "...",
    #       "document_id": "...",
    #       "chunk_id": "...",
    #       "chunk_index": 5,
    #       "relevance_score": 0.87,
    #       "confidence_score": 0.92,
    #       "rerank_score": 0.95,        # NEW: null if reranking not applied
    #       "metadata": {...}
    #     }
    #   ],
    #   "metadata": {
    #     "search_time_ms": 142.5,
    #     "strategy_used": "hybrid",
    #     "collection_searched": "...",
    #     "embedding_model": "...",
    #     "total_results": 1,
    #     "correlation_id": "...",
    #     "reranking_applied": true,     # NEW
    #     "reranking_model": "...",      # NEW
    #     "reranking_time_ms": 85.3      # NEW
    #   }
    # }

    retrieval_results: list[RetrievalResult] = []

    api_results = result.value.get("results", [])
    for item in api_results:
        # Extract rerank_score if present (null/None if reranking not applied)
        rerank_score_raw = item.get("rerank_score")
        rerank_score = float(rerank_score_raw) if rerank_score_raw is not None else None

        retrieval_results.append(
            RetrievalResult(
                id=item.get("chunk_id", item.get("id", "")),
                content=item.get("content", ""),
                score=float(item.get("relevance_score", item.get("score", 0.0))),
                source="weaviate",
                metadata={
                    "document_id": item.get("document_id", ""),
                    "chunk_index": item.get("chunk_index"),
                    "confidence_score": item.get("confidence_score"),
                    **item.get("metadata", {}),
                },
                rerank_score=rerank_score,
            )
        )

    # Extract metadata from response
    response_metadata = result.value.get("metadata", {})
    reranking_applied = response_metadata.get("reranking_applied", False)

    log_kwargs: dict[str, Any] = {
        "query": query[:50],
        "result_count": len(retrieval_results),
        "alpha": alpha,
        "strategy_used": response_metadata.get("strategy_used"),
        "search_time_ms": response_metadata.get("search_time_ms"),
    }

    # Add reranking info to logs if applied
    if reranking_applied:
        log_kwargs["reranking_applied"] = True
        log_kwargs["reranking_model"] = response_metadata.get("reranking_model")
        log_kwargs["reranking_time_ms"] = response_metadata.get("reranking_time_ms")

    logger.info("weaviate_search_results", **log_kwargs)

    # Decorator handles: tool attributes, retrieval documents, span creation
    return success(retrieval_results)
