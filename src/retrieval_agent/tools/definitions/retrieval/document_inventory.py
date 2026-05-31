"""Document inventory tool — deterministic listing of documents per category.

Vector search returns chunks ranked by relevance, not documents ranked
by date. For "latest / most recent / newest X" questions about a
document category (annual reports, policies, contracts), BM25 latches
onto whatever year appears in the user's query and infers "latest
available" from a chunk header — which produces inconsistent,
contradictory claims across turns of the same conversation.

This tool wraps ``KnowledgeBaseClient.list_documents`` so the agent
can ask "what documents exist in category X, sorted by processed
date" deterministically. Output is short, numbered, and free of
ranked content — it is a planning tool, NOT a citation source: the
agent should follow up with vector search for the actual content
once the inventory pins down which document is "latest".

Domain-agnostic: the category arg is validated against the live AKB
``InstanceMetadataStore`` per-instance — there are no hardcoded
category strings ("annual_reports", etc.) anywhere in this module.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

import structlog
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from ....context.request_context import get_current_user_id
from ....core.http_client import KnowledgeBaseClient
from ....core.instance_metadata import get_metadata_store
from ....core.types import Failure, Success
from .._wallclock import with_wallclock

logger = structlog.get_logger()


_DEFAULT_LIMIT = 20
_MAX_LIMIT = 100


class SortBy(str, Enum):
    """Sort keys honored by ``GET /api/v1/documents``.

    The values mirror the AKB ``_VALID_SORT_BY`` allowlist in
    ``agentic-knowledge-base/src/app/features/document_processing/``
    ``shared/api/document_endpoints.py`` — keep them in sync. Using an
    ``Enum`` here means Pydantic v2 emits a JSON schema with the
    allowed values, so the LLM sees a constrained choice and stray
    values raise ``ValidationError`` before we ever issue an HTTP call.
    """

    PROCESSED_TIMESTAMP = "processed_timestamp"
    FILENAME = "filename"


class SortOrder(str, Enum):
    """Sort directions honored by ``GET /api/v1/documents``."""

    DESC = "desc"
    ASC = "asc"


class DocumentInventoryInput(BaseModel):
    """Input schema for the document inventory tool."""

    category: str = Field(
        description=(
            "Document category to enumerate. MUST be one of the categories "
            "exposed by the knowledge base (the available list is shown in "
            "this tool's description). Free-form values are rejected — the "
            "tool returns an explicit 'unknown category' message instead of "
            "silently degrading to a corpus-wide listing."
        ),
    )
    limit: int = Field(
        default=_DEFAULT_LIMIT,
        ge=1,
        le=_MAX_LIMIT,
        description="Maximum number of documents to list (1-100).",
    )
    sort_by: SortBy = Field(
        default=SortBy.PROCESSED_TIMESTAMP,
        description=(
            "Sort key. 'processed_timestamp' is the storage timestamp "
            "(use this to find the most recently uploaded document — best "
            "default for 'latest / most recent X' questions). 'filename' "
            "is alphabetical."
        ),
    )
    sort_order: SortOrder = Field(
        default=SortOrder.DESC,
        description="Sort direction: 'desc' (newest first) or 'asc'.",
    )


def _format_inventory_as_numbered_text(
    items: list[dict[str, Any]],
    *,
    category: str,
    domain_id: str,
    total_count: int | None,
) -> str:
    """Render the inventory list as a numbered text block.

    The shape is intentionally similar to ``domain_search``'s numbered
    output so the agent can read both with one mental model. The
    inventory is NOT a citation source though — the FE's
    ``parseDomainSources`` regex won't be applied to its output (it's
    surfaced as a planning tool, not a retrieval source).

    Empty input returns a single explicit line so the LLM doesn't
    confuse "no documents" with "tool errored".
    """
    if not items:
        return (
            f"No documents found in category '{category}'. "
            f"This category is empty in the {domain_id} knowledge base, "
            f"or no documents have been ingested yet."
        )

    lines: list[str] = []
    header = (
        f"Inventory for category '{category}' (domain: {domain_id}). "
        f"{len(items)} document(s) shown"
    )
    if total_count is not None and total_count != len(items):
        header += f" of {total_count} total"
    header += ", sorted newest-first by processed_timestamp."
    lines.append(header)
    lines.append("")

    for idx, item in enumerate(items, 1):
        filename = str(item.get("filename") or "<unknown>").strip() or "<unknown>"
        document_id = str(item.get("document_id") or "").strip() or "<unknown>"
        processed_at = str(item.get("processed_timestamp") or "").strip() or "—"
        status = str(item.get("processing_status") or "").strip()

        line = (
            f"[{idx}] Filename: {filename} | "
            f"ProcessedAt: {processed_at} | "
            f"DocumentId: {document_id}"
        )
        if status:
            line += f" | Status: {status}"
        lines.append(line)

    return "\n".join(lines)


def create_document_inventory_tool(
    domain_id: str,
    description: str,
    base_url: str,
    *,
    timeout_seconds: float = 10.0,
    tool_name: str | None = None,
) -> BaseTool:
    """Create a domain-scoped document-inventory tool.

    The returned tool is bound to a single AKB ``base_url`` and exposes
    a ``category`` arg that is validated at runtime against the
    categories cached for that ``base_url`` in
    ``InstanceMetadataStore``. Unknown categories produce a structured
    error string the agent can read; they NEVER silently degrade to a
    corpus-wide listing.

    Args:
        domain_id: Domain identifier (e.g. ``"emagine"``). Tool name
            is ``f"{domain_id}_inventory_search"`` unless overridden.
        description: Model-facing description (already includes the
            list of available categories — the loader formats it via
            ``description_template`` like the SQL/graph capabilities).
        base_url: AKB instance base URL.
        timeout_seconds: Wall-clock cap for the inventory call. AKB's
            list endpoint is sub-second on a healthy instance; 10s
            leaves headroom for cold starts without burning budget on
            a stuck pod.
        tool_name: Optional override for the registered tool name.
            Defaults to ``f"{domain_id}_inventory_search"``.

    Returns:
        A ``StructuredTool`` whose call signature accepts
        ``category``, ``limit``, ``sort_by``, ``sort_order``.
    """
    resolved_name = tool_name or f"{domain_id}_inventory_search"

    async def _list(
        category: str,
        limit: int = _DEFAULT_LIMIT,
        sort_by: SortBy | str = SortBy.PROCESSED_TIMESTAMP,
        sort_order: SortOrder | str = SortOrder.DESC,
    ) -> str:
        # Defense-in-depth: when invoked through the tool wrapper,
        # Pydantic enforces ``sort_by`` / ``sort_order`` against the
        # ``SortBy`` / ``SortOrder`` enums via ``args_schema``. Direct
        # callers (unit tests, ad-hoc scripts) may still pass a raw
        # string, so we coerce here and emit a friendly error string
        # the agent's reflect loop can read instead of an HTTP 400.
        try:
            sort_by_enum = SortBy(sort_by) if not isinstance(sort_by, SortBy) else sort_by
        except ValueError:
            return (
                f"Invalid sort_by '{sort_by}'. Use one of: "
                f"{', '.join(m.value for m in SortBy)}."
            )
        try:
            sort_order_enum = (
                SortOrder(sort_order) if not isinstance(sort_order, SortOrder) else sort_order
            )
        except ValueError:
            return (
                f"Invalid sort_order '{sort_order}'. Use one of: "
                f"{', '.join(m.value for m in SortOrder)}."
            )

        store = get_metadata_store()
        # Fall back gracefully when the metadata store hasn't been
        # initialized (unit tests, very early lifespan, etc.). In that
        # case we trust the AKB to validate — but we lose the cheap
        # client-side rejection of typos. Production initializes the
        # store at lifespan startup, so this path is rare.
        known_categories = store.get_categories(base_url) if store.is_initialized else []
        if known_categories:
            category_lower = category.casefold()
            matches = [c for c in known_categories if c.casefold() == category_lower]
            if not matches:
                return (
                    f"Unknown category '{category}'. Available categories in the "
                    f"{domain_id} knowledge base: {', '.join(known_categories)}."
                )
            # Use the canonical spelling from the store so the AKB query
            # matches case-sensitively.
            category = matches[0]

        user_id = get_current_user_id() or None
        client = KnowledgeBaseClient(base_url=base_url, user_id=user_id)
        try:
            result = await client.list_documents(
                category=category,
                sort_by=sort_by_enum.value,
                sort_order=sort_order_enum.value,
                page_size=limit,
            )
        finally:
            await client.close()

        if isinstance(result, Failure):
            logger.warning(
                "document_inventory_failed",
                domain=domain_id,
                category=category,
                error=result.error,
            )
            return (
                f"Failed to list documents in category '{category}' from the "
                f"{domain_id} knowledge base: {result.error}"
            )

        if not isinstance(result, Success):
            return (
                f"Unexpected result type from inventory call for category "
                f"'{category}'."
            )

        payload = result.value if isinstance(result.value, dict) else {}
        items_raw = payload.get("items")
        items = items_raw if isinstance(items_raw, list) else []
        total_count_raw = payload.get("total_count")
        total_count = int(total_count_raw) if isinstance(total_count_raw, int) else None

        logger.info(
            "document_inventory_complete",
            domain=domain_id,
            category=category,
            sort_by=sort_by_enum.value,
            sort_order=sort_order_enum.value,
            returned=len(items),
            total_count=total_count,
        )

        return _format_inventory_as_numbered_text(
            items,
            category=category,
            domain_id=domain_id,
            total_count=total_count,
        )

    async def _list_guarded(
        category: str,
        limit: int = _DEFAULT_LIMIT,
        sort_by: SortBy | str = SortBy.PROCESSED_TIMESTAMP,
        sort_order: SortOrder | str = SortOrder.DESC,
    ) -> str:
        return await with_wallclock(
            lambda: _list(
                category=category, limit=limit, sort_by=sort_by, sort_order=sort_order
            ),
            tool_name=resolved_name,
            timeout_seconds=timeout_seconds,
            log_extra={"domain": domain_id, "category": (category or "")[:80]},
        )

    return StructuredTool.from_function(
        coroutine=_list_guarded,
        name=resolved_name,
        description=description,
        args_schema=DocumentInventoryInput,
    )
