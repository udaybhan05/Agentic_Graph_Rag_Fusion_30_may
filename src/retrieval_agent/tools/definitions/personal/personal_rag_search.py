"""Personal RAG search tool – searches user's uploaded documents.

Factory creates a ``StructuredTool`` that calls the personal-mini-rag
service's ``/api/v1/retrieval/vector-search`` endpoint.

User identity and document filtering are read from ``ContextVar``s
(set by the ``tool_node`` wrapper before execution).  The LLM provides
``query`` and ``search_strategy`` via native function calling.

No internal LLM calls – this is a pure HTTP proxy.

Results are formatted as numbered text (``[1] Score: ... Source: ...``)
so the LLM can cite deterministic ``[1]`` references and both frontends
can parse them with their existing ``parseDomainSources`` regex.
"""

import json
from typing import Any

import httpx
import structlog
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from ....context.request_context import get_current_user_id, get_personal_rag_doc_ids
from ....core.correlation import CORRELATION_HEADER, get_correlation_id
from .._metadata import extract_document_title

logger = structlog.get_logger()

_DEFAULT_MAX_CHARS_PER_CHUNK = 3000


class PersonalRagSearchInput(BaseModel):
    """Input schema for the personal RAG search tool.

    The LLM fills these fields via native function calling:
    - ``query``: always required
    - ``search_strategy``: chosen by the LLM based on query intent
    """

    query: str = Field(description="Search query for personal documents")
    search_strategy: str = Field(
        default="hybrid",
        description="Search strategy: 'hybrid' (default), 'semantic' (meaning-based), or 'keyword' (exact-match)",
    )


def _format_results_as_numbered_text(
    results: list[dict[str, Any]],
    max_chars_per_chunk: int = _DEFAULT_MAX_CHARS_PER_CHUNK,
) -> str:
    """Format personal RAG results as numbered text for deterministic citations.

    Args:
        results: Normalised result dicts from the personal-mini-rag API
        max_chars_per_chunk: Per-result content cap

    Returns:
        Numbered text string, or "No results found." if empty
    """
    if not results:
        return "No results found."

    blocks: list[str] = []
    for i, r in enumerate(results, 1):
        content = r.get("content", "")
        if len(content) > max_chars_per_chunk:
            content = (
                content[:max_chars_per_chunk]
                + f"\n[… truncated from {len(r['content']):,} to {max_chars_per_chunk:,} chars]"
            )
        meta = r.get("metadata", {})
        doc_id = meta.get("document_id", "")
        chunk_idx = meta.get("chunk_index", "")
        score = r.get("score", 0.0)
        header = f"[{i}] Score: {score:.4f} Source: personal_rag"
        if doc_id:
            header += f" DocumentID: {doc_id}"
        if chunk_idx != "":
            header += f" ChunkIndex: {chunk_idx}"
        if isinstance(meta, dict):
            document_title = extract_document_title(meta)
            if document_title:
                header += f" DocumentTitle: {document_title}"
        blocks.append(f"{header}\n{content}")

    return "\n\n".join(blocks)


def create_personal_rag_search_tool(
    base_url: str,
    default_strategy: str = "hybrid",
    top_k: int = 20,
    alpha: float = 0.5,
) -> BaseTool:
    """Create a personal RAG search tool.

    Args:
        base_url: Base URL of the personal-mini-rag service
        default_strategy: Default search strategy
        top_k: Number of results to retrieve
        alpha: Hybrid search alpha (balance between keyword and semantic)

    Returns:
        A StructuredTool ready for registration
    """

    async def _search(
        query: str,
        search_strategy: str = default_strategy,
    ) -> str:
        """Search personal documents via personal-mini-rag.

        Returns numbered text so the LLM can cite deterministic ``[1]``
        references and both frontends can parse them.
        """
        user_id = get_current_user_id()
        doc_ids = get_personal_rag_doc_ids()

        if not user_id:
            logger.warning("personal_rag_no_user_id")
            return json.dumps({"error": "No user_id provided. Please sign in."})

        body: dict[str, Any] = {
            "query": query,
            "top_k": top_k,
            "search": {
                "strategy": search_strategy,
                "hybrid": {"alpha": alpha},
            },
        }

        if doc_ids:
            body["filters"] = {"document_ids": doc_ids}

        logger.info(
            "personal_rag_search",
            query=query[:50],
            strategy=search_strategy,
            user_id=user_id[:16],
            doc_ids_count=len(doc_ids) if doc_ids else 0,
        )

        try:
            from ....core.config import get_tools_config

            rag_cfg = get_tools_config().personal_rag
            async with httpx.AsyncClient(timeout=rag_cfg.timeout_seconds) as client:
                resp = await client.post(
                    f"{base_url}/api/v1/retrieval/vector-search",
                    json=body,
                    headers={
                        "X-User-ID": user_id,
                        CORRELATION_HEADER: get_correlation_id(),
                    },
                )
                resp.raise_for_status()
                data = resp.json()

            try:
                from ....graph.cost_tracking import capture_akb_usage

                capture_akb_usage(data, tool_name="personal_rag")
            except Exception:  # noqa: BLE001
                logger.debug("akb_cost_capture_failed", tool="personal_rag", exc_info=True)

        except httpx.HTTPStatusError as exc:
            error_msg = f"Personal RAG API error: {exc.response.status_code}"
            logger.error("personal_rag_http_error", status=exc.response.status_code)
            return json.dumps({"error": error_msg})

        except httpx.RequestError as exc:
            error_msg = f"Personal RAG connection error: {type(exc).__name__}"
            logger.error("personal_rag_connection_error", error=str(exc))
            return json.dumps({"error": error_msg})

        results: list[dict[str, Any]] = []
        for r in data.get("results", []):
            results.append(
                {
                    "content": r.get("content", ""),
                    "score": r.get("relevance_score", 0.0),
                    "source": "personal_rag",
                    "data_source": "personal_rag",
                    "retrieval_method": data.get("metadata", {}).get(
                        "strategy_used", search_strategy
                    ),
                    "metadata": {
                        "document_id": str(r.get("document_id", "")),
                        "chunk_id": str(r.get("chunk_id", "")),
                        "chunk_index": r.get("chunk_index", 0),
                        **r.get("metadata", {}),
                    },
                }
            )

        logger.info(
            "personal_rag_results",
            result_count=len(results),
            strategy_used=data.get("metadata", {}).get("strategy_used", "unknown"),
        )

        return _format_results_as_numbered_text(results)

    return StructuredTool.from_function(
        coroutine=_search,
        name="personal_rag",
        description=(
            "Search your uploaded personal documents using hybrid retrieval. "
            "Supports keyword, semantic, and hybrid search strategies."
        ),
        args_schema=PersonalRagSearchInput,
    )
