"""Async HTTP client for knowledge-base API communication.

Optimized for parallel requests with connection pooling and HTTP/2 support.
"""

import asyncio
import re
import time
from typing import Any

import httpx
import structlog

from .config import get_settings
from .correlation import CORRELATION_HEADER, get_correlation_id
from .types import Result, failure, success

logger = structlog.get_logger()

# ---------------------------------------------------------------------------
# Named constants
# ---------------------------------------------------------------------------
_RETRY_BASE_DELAY = 0.5  # seconds — base for exponential backoff
_DEFAULT_COSINE_DISTANCE = 0.5  # default semantic search distance threshold

# Substring used by thinky-proxy in 503 bodies when the upstream AKB
# instance circuit breaker is open. Detection is case-insensitive and
# treated as authoritative — there is no point retrying against a known
# open breaker, so the request fails fast with the original 503.
_CIRCUIT_BREAKER_OPEN_MARKER = "circuit breaker is open"


def _is_circuit_breaker_open(response: httpx.Response) -> bool:
    """Return True if a 5xx response carries thinky-proxy's open-breaker marker."""
    try:
        body = response.text
    except Exception:  # pragma: no cover - defensive: body already consumed/closed
        return False
    return _CIRCUIT_BREAKER_OPEN_MARKER in body.lower()


# Cypher string-literal scrubber. ``X-Debug-Metadata`` surfaces the
# executed Cypher for triage, but the literals in ``WHERE name = 'Lars
# Bloch'`` carry user PII into structured logs. Scrub the contents while
# preserving the query shape so Cypher-generation bugs stay visible.
_CYPHER_STRING_LITERAL_RE = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")


def _scrub_cypher_literals(cypher: str) -> str:
    """Replace string-literal contents with ``'?'`` for log-safe display."""
    if not cypher:
        return cypher
    return _CYPHER_STRING_LITERAL_RE.sub("'?'", cypher)


class KnowledgeBaseClient:
    """
    HTTP client for knowledge-base API calls.

    Provides async methods to interact with the agentic-knowledge-base
    search and schema endpoints.

    Features:
    - Connection pooling for concurrent requests
    - HTTP/2 support for request multiplexing
    - Configurable retry with exponential backoff
    - Graceful error handling

    API Endpoints (as implemented in knowledge-base):
    - POST /api/v1/retrieval/vector-search  (Weaviate hybrid search)
    - POST /api/v1/retrieval/graph-search   (Neo4j fulltext/cypher search)
    - GET  /api/v1/documents                (Document inventory list)
    - GET  /api/v1/documents/{id}           (Document detail)
    - GET  /api/v1/documents/categories     (Available document categories)
    - GET  /health                          (Global health check)
    """

    def __init__(self, base_url: str | None = None, user_id: str | None = None) -> None:
        """
        Initialize the HTTP client with optimized settings.

        Args:
            base_url: Optional base URL override. If not provided, uses
                      the URL from settings. This allows creating separate
                      clients for different KB instances.
            user_id: Optional user ID for multi-tenant KB access. If provided,
                     will be sent as X-User-ID header in all requests.
        """
        settings = get_settings().knowledge_base

        # Use provided base_url (required for domain tools)
        if not base_url:
            raise ValueError(
                "base_url is required. Domain tools must provide a base_url "
                "from their data source configuration."
            )
        self._base_url = base_url.rstrip("/")
        self._user_id = user_id
        self._proxy_secret = settings.proxy_secret
        self._timeout = httpx.Timeout(
            timeout=settings.timeout_seconds,
            connect=settings.connect_timeout_seconds,
        )
        self._max_retries = settings.max_retries
        self._max_5xx_retries = settings.max_5xx_retries
        self._client: httpx.AsyncClient | None = None
        self._client_lock = asyncio.Lock()

        # Connection pool limits for parallel requests (from settings)
        self._limits = httpx.Limits(
            max_connections=settings.max_connections,
            max_keepalive_connections=settings.max_keepalive_connections,
            keepalive_expiry=settings.keepalive_expiry,
        )

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or create async HTTP client with connection pooling."""
        client = self._client
        if client is None or client.is_closed:
            async with self._client_lock:
                # Double-check after acquiring lock
                client = self._client
                if client is None or client.is_closed:
                    client = httpx.AsyncClient(
                        base_url=self._base_url,
                        timeout=self._timeout,
                        limits=self._limits,
                        http2=True,  # Enable HTTP/2 for multiplexing
                    )
                    self._client = client
        return client

    async def close(self) -> None:
        """Close the HTTP client connection."""
        client = self._client
        if client is not None and not client.is_closed:
            await client.aclose()
            self._client = None

    async def __aenter__(self) -> "KnowledgeBaseClient":
        """Async context manager entry."""
        return self

    async def __aexit__(self, *args: Any) -> None:
        """Async context manager exit."""
        await self.close()

    async def _request_with_retry(
        self,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> httpx.Response:
        """Execute request with exponential backoff retry."""
        client = await self._get_client()
        last_exception: Exception | None = None

        headers = kwargs.get("headers") or {}
        if self._user_id:
            headers["X-User-ID"] = self._user_id
        if self._proxy_secret:
            headers["X-Proxy-Secret"] = self._proxy_secret
            headers["X-DeepBE-Secret"] = self._proxy_secret
        headers[CORRELATION_HEADER] = get_correlation_id()
        kwargs["headers"] = headers

        # Network/connection errors use the generous ``max_retries`` budget
        # since they are usually transient. Upstream 5xx use the tighter
        # ``max_5xx_retries`` budget — a struggling upstream rarely
        # recovers within a 3.5 s exponential window and retrying just
        # amplifies the outage upstream and the user-visible latency.
        max_attempts = self._max_retries + 1
        for attempt in range(max_attempts):
            try:
                response = await client.request(method, url, **kwargs)
                response.raise_for_status()
                return response
            except httpx.HTTPStatusError as e:
                status = e.response.status_code
                # 4xx and 304 — never retry, agent/caller must adapt.
                if status == 304 or 400 <= status < 500:
                    raise
                # Open upstream circuit breaker — fail fast. Retrying
                # against a known-open breaker only burns time; the agent
                # gets a single clean error to react to.
                if status == 503 and _is_circuit_breaker_open(e.response):
                    logger.warning(
                        "request_circuit_breaker_open_failfast",
                        url=url,
                        method=method,
                        status_code=status,
                    )
                    raise
                last_exception = e
                # Tight retry budget for non-breaker 5xx.
                if attempt >= self._max_5xx_retries:
                    raise
            except httpx.RequestError as e:
                last_exception = e

            # Exponential backoff: 0.5s, 1s, 2s, ...
            if attempt < max_attempts - 1:
                wait_time = _RETRY_BASE_DELAY * (2**attempt)
                logger.warning(
                    "request_retry",
                    url=url,
                    attempt=attempt + 1,
                    max_retries=self._max_retries,
                    wait_seconds=wait_time,
                    error=str(last_exception),
                )
                await asyncio.sleep(wait_time)

        # All retries exhausted
        raise last_exception  # type: ignore

    async def search_weaviate(
        self,
        query: str,
        limit: int = 10,
        alpha: float = 0.5,
        strategy: str = "hybrid",
        filters: dict[str, Any] | None = None,
        rerank: dict[str, Any] | None = None,
    ) -> Result[dict[str, Any], str]:
        """
        Call Weaviate vector search endpoint.

        Uses the knowledge-base's /api/v1/retrieval/vector-search endpoint.

        Args:
            query: Search query string
            limit: Maximum results to return (maps to top_k)
            alpha: Balance between keyword (0) and vector (1) search
            strategy: Search strategy - "hybrid", "semantic", or "keyword"
            filters: Optional filters (e.g., document_id)
            rerank: Optional reranking config:
                    {"enabled": True, "model": "ms-marco"|"bge-reranker", "top_n": 10}

        Returns:
            Result containing API response dict or error message

        Note:
            Response may include reranking metadata if rerank was enabled:
            - rerank_score: Cross-encoder score for each result
            - reranking_applied: True if reranking was used
            - reranking_model: Model used (e.g., "cross-encoder/ms-marco-MiniLM-L-6-v2")
            - reranking_time_ms: Time spent on reranking
        """
        start_time = time.perf_counter()

        # Build request body matching knowledge-base API schema
        request_body: dict[str, Any] = {
            "query": query,
            "top_k": limit,
        }

        # Add search strategy configuration with optional reranking
        if strategy == "hybrid":
            hybrid_config: dict[str, Any] = {"alpha": alpha}
            if rerank:
                hybrid_config["rerank"] = rerank
            request_body["search"] = {
                "strategy": "hybrid",
                "hybrid": hybrid_config,
            }
        elif strategy == "semantic":
            semantic_config: dict[str, Any] = {"cosineDistance": _DEFAULT_COSINE_DISTANCE}
            if rerank:
                semantic_config["rerank"] = rerank
            request_body["search"] = {
                "strategy": "semantic",
                "semantic": semantic_config,
            }
        elif strategy == "keyword":
            # Note: Reranking not supported for keyword-only strategy
            request_body["search"] = {"strategy": "keyword"}

        # Add filters if provided
        if filters:
            request_body["filters"] = filters

        try:
            response = await self._request_with_retry(
                "POST",
                "/api/v1/retrieval/vector-search",
                json=request_body,
            )

            latency_ms = (time.perf_counter() - start_time) * 1000
            logger.info(
                "weaviate_search_complete",
                query=query[:50],
                limit=limit,
                strategy=strategy,
                latency_ms=round(latency_ms, 2),
            )

            return success(response.json())

        except httpx.HTTPStatusError as e:
            error_msg = f"HTTP {e.response.status_code}: {e.response.text[:200]}"
            logger.error("weaviate_search_http_error", error=error_msg, query=query[:50])

            return failure(error_msg)

        except httpx.RequestError as e:
            error_msg = f"Request failed: {str(e)}"
            logger.error("weaviate_search_request_error", error=error_msg, query=query[:50])

            return failure(error_msg)

    async def search_neo4j(
        self,
        query: str | None = None,
        mode: str = "fulltext",
        limit: int = 10,
        cypher: str | None = None,
        debug_metadata: bool = True,
    ) -> Result[dict[str, Any], str]:
        """
        Call Neo4j graph search endpoint.

        Uses the knowledge-base's /api/v1/retrieval/graph-search endpoint.

        Args:
            query: Search query string (required for fulltext mode)
            mode: Search mode - "fulltext", "cypher", or "auto"
            limit: Maximum results to return
            cypher: Cypher query (required for cypher mode)
            debug_metadata: When True, sends ``X-Debug-Metadata: true`` so
                AKB echoes the executed query back in ``metadata.query_executed``.
                Defaults to True: the payload is tiny, triage-critical, and
                Cypher generation bugs are otherwise invisible from logs.

        Returns:
            Result containing API response dict or error message
        """
        start_time = time.perf_counter()

        request_body: dict[str, Any] = {
            "mode": mode,
            "limit": limit,
        }

        if query:
            request_body["query"] = query
        if cypher:
            request_body["cypher"] = cypher

        extra_headers: dict[str, str] = {}
        if debug_metadata:
            extra_headers["X-Debug-Metadata"] = "true"

        try:
            response = await self._request_with_retry(
                "POST",
                "/api/v1/retrieval/graph-search",
                json=request_body,
                headers=extra_headers or None,
            )

            latency_ms = (time.perf_counter() - start_time) * 1000
            payload = response.json()

            # AKB attaches non-fatal notices (slow query, fallback, partial
            # result) in `warnings`, and the actually-executed Cypher in
            # `metadata.query_executed` when debug_metadata is on. Surface
            # both so silent truncations / wrong-query bugs are visible
            # without having to turn on a separate debug flag.
            warnings_list = payload.get("warnings") if isinstance(payload, dict) else None
            metadata_block = payload.get("metadata") if isinstance(payload, dict) else None
            executed = (
                metadata_block.get("query_executed") if isinstance(metadata_block, dict) else None
            )

            scrubbed_executed = _scrub_cypher_literals(executed or "")

            if warnings_list:
                logger.warning(
                    "neo4j_search_warnings",
                    mode=mode,
                    warnings=warnings_list,
                    query_executed=scrubbed_executed[:200],
                )

            log_kwargs: dict[str, Any] = {
                "query": _scrub_cypher_literals(query or cypher or "")[:50],
                "mode": mode,
                "latency_ms": round(latency_ms, 2),
            }
            if executed:
                log_kwargs["query_executed"] = scrubbed_executed[:200]
            logger.info("neo4j_search_complete", **log_kwargs)

            return success(payload)

        except httpx.HTTPStatusError as e:
            error_msg = f"HTTP {e.response.status_code}: {e.response.text[:200]}"
            # Surface the request mode + the Cypher we sent (scrubbed) on
            # failure so triage can correlate AKB 5xx with the exact query
            # shape that crashed. AKB does not echo the executed Cypher
            # in error responses, so this is the most precise signal we
            # can capture downstream from the proxy.
            logger.error(
                "neo4j_search_http_error",
                error=error_msg,
                status_code=e.response.status_code,
                mode=mode,
                query=(query or "")[:80],
                cypher=_scrub_cypher_literals(cypher or "")[:300],
            )

            return failure(error_msg)

        except httpx.RequestError as e:
            error_msg = f"Request failed: {str(e)}"
            logger.error(
                "neo4j_search_request_error",
                error=error_msg,
                mode=mode,
                query=(query or "")[:80],
                cypher=_scrub_cypher_literals(cypher or "")[:300],
            )

            return failure(error_msg)

    # -- Metadata endpoints --------------------------------------------------

    async def get_document(self, document_id: str) -> Result[dict[str, Any], str]:
        """Fetch document details from the AKB instance.

        Calls ``GET /api/v1/documents/{document_id}``.

        The *document_id* is validated against ``[a-zA-Z0-9_-]+`` to
        prevent path-traversal / SSRF attacks.

        Args:
            document_id: AKB document identifier.

        Returns:
            Result containing document payload or error message.
        """
        import re

        if not re.match(r"^[a-zA-Z0-9_\-]+$", document_id):
            return failure(f"Invalid document_id: {document_id!r}")

        try:
            response = await self._request_with_retry(
                "GET",
                f"/api/v1/documents/{document_id}",
            )
            return success(response.json())

        except httpx.HTTPStatusError as e:
            return failure(f"HTTP {e.response.status_code}: {e.response.text[:200]}")

        except httpx.RequestError as e:
            return failure(f"Request failed: {str(e)}")

    async def get_categories(self) -> Result[dict[str, Any], str]:
        """Fetch document categories from the AKB instance.

        Calls ``GET /api/v1/documents/categories``.

        Returns:
            Result containing ``{"categories": [...]}`` or error message.
        """
        try:
            response = await self._request_with_retry(
                "GET",
                "/api/v1/documents/categories",
            )

            logger.debug("categories_retrieved")
            return success(response.json())

        except httpx.HTTPStatusError as e:
            return failure(f"HTTP {e.response.status_code}: {e.response.text[:200]}")

        except httpx.RequestError as e:
            return failure(f"Request failed: {str(e)}")

    async def list_documents(
        self,
        *,
        category: str | None = None,
        sort_by: str = "processed_timestamp",
        sort_order: str = "desc",
        page_size: int = 50,
        page_no: int = 1,
        processing_status: str | None = None,
        filename: str | None = None,
    ) -> Result[dict[str, Any], str]:
        """List documents from the AKB instance with filtering and sorting.

        Calls ``GET /api/v1/documents``. The contract is documented in
        ``agentic-knowledge-base/src/app/features/document_processing/``
        ``shared/api/document_endpoints.py`` (``get_processing_documents``).

        This is the deterministic inventory primitive used by
        ``document_inventory_tool`` to answer "latest / most recent /
        newest X" questions about a document category. Vector retrieval
        ranks chunks by relevance, not documents by date — using vector
        hits to answer "which year is the latest annual report" produces
        BM25-rank-dependent answers that contradict each other across
        turns of the same conversation.

        Args:
            category: Optional ``document_category`` filter. Must match
                a category exposed by ``GET /api/v1/documents/categories``;
                callers should validate against the cached
                ``InstanceMetadataStore`` rather than passing free-form
                strings.
            sort_by: ``"processed_timestamp"`` (default) or ``"filename"``.
                AKB rejects other values with HTTP 400.
            sort_order: ``"desc"`` (default) or ``"asc"``. AKB rejects
                other values with HTTP 400.
            page_size: Items per page (1–100). AKB rejects values outside
                that range with HTTP 400.
            page_no: 1-based page number (≥ 1).
            processing_status: Optional workflow status filter
                (``Pending`` / ``Processing`` / ``Completed`` / ``Failed``).
            filename: Optional filename substring filter (case-insensitive).

        Returns:
            Result containing
            ``{"items": [...], "page_no": int, "page_size": int, "total_count": int}``
            on success, or an error message on failure. Each item carries
            ``document_id``, ``filename``, ``document_category``,
            ``processing_status``, ``processed_timestamp`` (ISO 8601 or
            ``None``).  Note: ``valid_from`` is NOT on this list response —
            fetch ``GET /api/v1/documents/{id}`` per item if needed.
        """
        params: dict[str, Any] = {
            "sort_by": sort_by,
            "sort_order": sort_order,
            "page_no": page_no,
            "page_size": page_size,
        }
        if category:
            params["category"] = category
        if processing_status:
            params["processing_status"] = processing_status
        if filename:
            params["filename"] = filename

        try:
            response = await self._request_with_retry(
                "GET",
                "/api/v1/documents",
                params=params,
            )
            payload = response.json()
            if isinstance(payload, dict):
                logger.debug(
                    "documents_listed",
                    category=category or "",
                    sort_by=sort_by,
                    sort_order=sort_order,
                    total_count=payload.get("total_count"),
                    returned=len(payload.get("items") or []),
                )
            return success(payload)

        except httpx.HTTPStatusError as e:
            return failure(f"HTTP {e.response.status_code}: {e.response.text[:200]}")

        except httpx.RequestError as e:
            return failure(f"Request failed: {str(e)}")

    async def get_static_schema(self) -> Result[dict[str, Any], str]:
        """Fetch unified static schema metadata from the AKB instance.

        Calls ``GET /api/v1/schema/static``.  Returns relational tables/columns/FKs,
        graph node labels/properties/relationship types, and vector collection schemas.
        """
        try:
            response = await self._request_with_retry("GET", "/api/v1/schema/static")
            logger.debug("static_schema_retrieved")
            return success(response.json())

        except httpx.HTTPStatusError as e:
            return failure(f"HTTP {e.response.status_code}: {e.response.text[:200]}")

        except httpx.RequestError as e:
            return failure(f"Request failed: {str(e)}")

    async def get_dynamic_schema(self) -> Result[dict[str, Any], str]:
        """Fetch dynamic schema metadata (runtime stats) from the AKB instance.

        Calls ``GET /api/v1/schema/dynamic``.  Returns graph node/relationship
        counts with sample entity names, and vector document counts.
        """
        try:
            response = await self._request_with_retry(
                "GET",
                "/api/v1/schema/dynamic",
            )
            logger.debug("dynamic_schema_retrieved")
            return success(response.json())

        except httpx.HTTPStatusError as e:
            return failure(f"HTTP {e.response.status_code}: {e.response.text[:200]}")

        except httpx.RequestError as e:
            return failure(f"Request failed: {str(e)}")

    async def health_check(self) -> Result[dict[str, Any], str]:
        """
        Check knowledge-base health status.

        Uses the knowledge-base's /health endpoint.

        Returns:
            Result containing health status dict or error message
        """
        try:
            response = await self._request_with_retry("GET", "/health")

            logger.debug("health_check_passed")
            return success(response.json())

        except httpx.HTTPStatusError as e:
            return failure(f"HTTP {e.response.status_code}: {e.response.text[:200]}")

        except httpx.RequestError as e:
            return failure(f"Request failed: {str(e)}")
