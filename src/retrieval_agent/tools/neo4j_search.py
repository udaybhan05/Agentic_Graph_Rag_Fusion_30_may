"""Neo4j graph search tool adapters for AKB graph endpoints."""

from typing import Any

import structlog

from ..core.http_client import KnowledgeBaseClient
from ..core.types import Failure, Result, RetrievalResult, failure, success
from ..observability import retriever

logger = structlog.get_logger()


def _resolve_field(item: dict[str, Any], field: str, default: Any = None) -> Any:
    """Resolve field from top-level item, then raw_columns fallback."""
    value = item.get(field)
    if value is not None:
        return value

    raw_columns = item.get("raw_columns", {})
    if isinstance(raw_columns, dict):
        raw_value = raw_columns.get(field)
        if raw_value is not None:
            return raw_value

    return default


def _format_raw_columns_content(raw_columns: dict[str, Any]) -> str:
    """Create readable fallback content from generic Cypher/raw row columns."""
    if not raw_columns:
        return ""

    return "\n".join(f"{key}: {value}" for key, value in raw_columns.items())


def _parse_score(value: Any) -> float:
    """Parse score defensively from API payload values."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _to_retrieval_result(item: dict[str, Any]) -> RetrievalResult:
    """Convert AKB graph result row to normalized RetrievalResult."""
    raw_columns = item.get("raw_columns", {})
    if not isinstance(raw_columns, dict):
        raw_columns = {}

    content = str(_resolve_field(item, "content", "") or "")
    if not content:
        content = _format_raw_columns_content(raw_columns)

    result_id = str(_resolve_field(item, "node_id", _resolve_field(item, "id", "")) or "")
    if not result_id:
        result_id = content[:120]

    score = _parse_score(
        _resolve_field(item, "relevance_score", _resolve_field(item, "score", 0.0))
    )

    metadata: dict[str, Any] = {}
    item_metadata = item.get("metadata", {})
    if isinstance(item_metadata, dict):
        metadata.update(item_metadata)

    metadata["document_id"] = _resolve_field(item, "document_id", "")
    metadata["chunk_index"] = _resolve_field(item, "chunk_index")

    if raw_columns:
        metadata["raw_columns"] = raw_columns

    return RetrievalResult(
        id=result_id,
        content=content,
        score=score,
        source="neo4j",
        metadata=metadata,
    )


@retriever(name="neo4j-fulltext-search", source="neo4j")
async def neo4j_fulltext_search(
    query: str,
    client: KnowledgeBaseClient,
    limit: int = 10,
) -> Result[list[RetrievalResult], str]:
    """Execute fulltext search against Neo4j (schema-agnostic mode).

    This mode searches across all indexed node properties without
    requiring knowledge of the graph schema.

    Args:
        query: Search query string
        client: HTTP client instance for API calls
        limit: Maximum results to return

    Returns:
        Result containing list of RetrievalResult or error message

    Example:
        >>> client = KnowledgeBaseClient()
        >>> result = await neo4j_fulltext_search("Client X billing", client)
        >>> if result.is_success():
        ...     for item in result.value:
        ...         print(item.content)
    """
    result = await client.search_neo4j(
        query=query,
        mode="fulltext",
        limit=limit,
    )

    # Handle API failure
    if isinstance(result, Failure):
        return failure(result.error)

    try:
        from ..graph.cost_tracking import capture_akb_usage

        capture_akb_usage(result.value, tool_name="graph_search")
    except Exception:  # noqa: BLE001
        logger.debug("akb_cost_capture_failed", tool="graph_search", exc_info=True)

    retrieval_results: list[RetrievalResult] = []

    api_results = result.value.get("results", [])
    for item in api_results:
        if isinstance(item, dict):
            retrieval_results.append(_to_retrieval_result(item))

    # Extract metadata from response
    response_metadata = result.value.get("metadata", {})
    logger.info(
        "neo4j_search_results",
        query=query[:50],
        result_count=len(retrieval_results),
        mode_used=response_metadata.get("mode_used"),
        search_time_ms=response_metadata.get("search_time_ms"),
    )

    # Decorator handles: tool attributes, retrieval documents, span creation
    return success(retrieval_results)


@retriever(name="neo4j-cypher-search", source="neo4j", query_param="cypher_query")
async def neo4j_cypher_search(
    cypher_query: str,
    client: KnowledgeBaseClient,
    limit: int = 10,
) -> Result[list[RetrievalResult], str]:
    """Execute custom Cypher query against Neo4j.

    Use this when you have a specific graph traversal pattern
    that requires schema knowledge.

    Note: Only read-only Cypher queries are allowed. Mutations
    (CREATE, SET, DELETE, MERGE, REMOVE) are blocked by the
    knowledge-base API.

    Args:
        cypher_query: Cypher query string (read-only)
        client: HTTP client instance for API calls
        limit: Maximum results to return

    Returns:
        Result containing list of RetrievalResult or error message

    Example:
        >>> cypher = '''
        ... MATCH (c:SimpleChunk)
        ... WHERE c.confidence_score > 0.8
        ... RETURN c
        ... '''
        >>> result = await neo4j_cypher_search(cypher, client)
    """
    result = await client.search_neo4j(
        mode="cypher",
        limit=limit,
        cypher=cypher_query,
    )

    if isinstance(result, Failure):
        return failure(result.error)

    try:
        from ..graph.cost_tracking import capture_akb_usage

        capture_akb_usage(result.value, tool_name="graph_search")
    except Exception:  # noqa: BLE001
        logger.debug("akb_cost_capture_failed", tool="graph_search", exc_info=True)

    retrieval_results: list[RetrievalResult] = []

    api_results = result.value.get("results", [])
    for item in api_results:
        if isinstance(item, dict):
            retrieval_results.append(_to_retrieval_result(item))

    response_metadata = result.value.get("metadata", {})
    logger.info(
        "neo4j_cypher_results",
        result_count=len(retrieval_results),
        mode_used=response_metadata.get("mode_used"),
        search_time_ms=response_metadata.get("search_time_ms"),
    )

    # Decorator handles: tool attributes, retrieval documents, span creation
    return success(retrieval_results)
