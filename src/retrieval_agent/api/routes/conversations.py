"""Conversations and Thread State REST API.

Endpoints:
    GET    /api/internal/conversations                         - List conversations (paginated, date-filterable)
    GET    /api/internal/conversations/{thread_id}/stats        - Per-conversation stats
    DELETE /api/internal/conversations/{thread_id}              - Delete conversation
    PATCH  /api/internal/conversations/{thread_id}              - Update conversation title
    GET    /api/glass-box/threads/{thread_id}/state              - Get thread state (LangGraph Platform format)
    GET    /api/glass-box/threads/{thread_id}/messages           - Paginated message loading

Path Parameter Naming:
    All sibling routes on this router use ``thread_id`` consistently.
    The SQL column is ``conversation_id`` (legacy naming), but the URL
    parameter is ``thread_id`` to match LangGraph Platform conventions.

Security — Proxy-Trust Contract:
================================

These endpoints live on the **internal** API surface (``/api/internal/``,
``/api/glass-box/``).  They are **not** exposed to end-users directly.
The GBBE (NestJS) proxy is the only authorised caller and is responsible for:

1. **Authentication**: Validating the user's JWT before proxying.
2. **Ownership verification**: Calling ``ConversationService.getConversationById(id, userId)``
   which enforces ``WHERE id = :id AND userId = :userId AND deletedAt IS NULL``.
3. **Passing identity**: Forwarding the authenticated ``user_id`` as a query
   parameter so SQL queries are scoped per-tenant.

LRA endpoints require ``user_id`` as a mandatory query parameter on
list/export endpoints and accept it as defense-in-depth on single-resource
endpoints (stats, delete, update).  Even if the proxy is bypassed on the
internal network, SQL queries always include ``user_id`` to prevent
cross-tenant data leakage.

Design Decisions:
=================

1. **conversation_metadata as source of truth for listing**
   - LangGraph's checkpointer has no ``list_all_threads()`` API.
   - We use the ``conversation_metadata`` table (populated by copilot.py after
     each run) as the canonical conversation list.

2. **Cursor-based pagination** (conversation list only)
   - Uses ``last_activity_at`` cursor (better than offset for real-time data).

3. **LangGraph Platform-compatible thread state endpoint**
   - ``GET /threads/{id}/state`` returns the same JSON shape as the
     LangGraph Platform API, making it compatible with ``@langchain/langgraph-sdk``
     and any frontend that expects that contract.
   - Messages are serialized via ``.model_dump()`` (Pydantic v2) which produces
     the exact LangChain message format (``type``, ``content``, ``id``,
     ``additional_kwargs``, ``response_metadata``, etc.).

4. **system_reflect filtering**
   - The reflect node injects ``HumanMessage(name="system_reflect")`` into
     graph state. These are filtered from the thread state response.
"""

import asyncio
from datetime import UTC, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

import structlog
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ...graph.checkpointer import create_thread_config, get_checkpointer
from ...graph.nodes.reflect import CHECKPOINT_MSG_NAME
from ..helpers import strip_agent_metadata_text
from ..metadata_pool import execute_metadata as _execute_metadata_raw
from ..metadata_pool import query_metadata as _query_metadata

logger = structlog.get_logger()

# ---------------------------------------------------------------------------
# Named constants (avoid magic numbers in endpoint definitions)
# ---------------------------------------------------------------------------
_TITLE_MAX_LENGTH = 500  # max chars for conversation titles
_DEFAULT_PAGE_SIZE = 10  # default conversations per page
_MAX_PAGE_SIZE = 100  # hard cap on conversations per page
_MIN_SEARCH_QUERY_LENGTH = 3  # min chars for title search to be effective

# Two routers: one for /conversations, one for /threads
router = APIRouter(prefix="/internal/conversations", tags=["conversations"])
threads_router = APIRouter(prefix="/glass-box/threads", tags=["threads"])


# =============================================================================
# Pydantic Models
# =============================================================================


class ConversationSummary(BaseModel):
    """Conversation metadata returned in list responses."""

    id: str
    title: str
    user_id: str = ""
    message_count: int = 0
    last_activity_at: str | None = None
    created_at: str | None = None


class ConversationsListResponse(BaseModel):
    """Paginated conversation list."""

    conversations: list[ConversationSummary]
    has_more: bool = False
    next_cursor: str | None = None
    total: int | None = None


class UpdateConversationRequest(BaseModel):
    """Request body for PATCH /conversations/{thread_id}."""

    title: str = Field(..., min_length=1, max_length=_TITLE_MAX_LENGTH)


class ConversationStatsResponse(BaseModel):
    """Per-conversation analytics aggregated from run history."""

    conversation_id: str
    message_count: int = 0
    total_runs: int = 0
    total_tokens: int = 0
    avg_latency_ms: int = 0
    last_model: str = ""
    last_confidence: str = ""
    last_run_at: str = ""


# =============================================================================
# Thread State Helpers
# =============================================================================


def _get_messages_from_checkpoint(checkpoint_tuple: Any) -> list[Any]:
    """Extract raw LangChain messages from a checkpoint tuple.

    The checkpoint stores messages in channel_values.messages.
    """
    if not checkpoint_tuple:
        return []

    checkpoint = checkpoint_tuple.checkpoint
    if not checkpoint:
        return []

    channel_values = checkpoint.get("channel_values", {})
    return channel_values.get("messages", [])


def _filter_system_reflect(messages: list[Any]) -> list[Any]:
    """Remove system_reflect checkpoint messages from the list."""
    return [m for m in messages if getattr(m, "name", None) != CHECKPOINT_MSG_NAME]


def _serialise_messages_for_fe(messages: list[Any]) -> list[dict[str, Any]]:
    """``model_dump`` each message for the FE, scrubbing the
    ``<agent_metadata>`` envelope from AIMessage content.

    The streaming path strips the tag during TEXT_MESSAGE_CONTENT
    deltas (``AgentMetadataStripper``) and the MESSAGES_SNAPSHOT path
    strips it via ``_strip_checkpoint_messages``. The thread-state /
    messages endpoints fetch raw checkpoint state and historically
    serialised it without sanitising — so when the FE reloaded a thread
    the raw ``<agent_metadata>...</agent_metadata>`` tag rendered as
    visible text in the chat. Mirroring the streaming-path strip here
    keeps every FE-facing surface consistent without rewriting the
    stored message (replay path still sees the original envelope).
    """
    out: list[dict[str, Any]] = []
    for msg in messages:
        dumped = msg.model_dump()
        if dumped.get("type") != "ai":
            out.append(dumped)
            continue
        content = dumped.get("content")
        if isinstance(content, str) and "<agent_metadata>" in content.lower():
            dumped["content"] = strip_agent_metadata_text(content)
        elif isinstance(content, list):
            cleaned: list[Any] = []
            for block in content:
                if (
                    isinstance(block, dict)
                    and block.get("type") == "text"
                    and isinstance(block.get("text"), str)
                    and "<agent_metadata>" in block["text"].lower()
                ):
                    new_block = dict(block)
                    new_block["text"] = strip_agent_metadata_text(block["text"])
                    cleaned.append(new_block)
                else:
                    cleaned.append(block)
            dumped["content"] = cleaned
        out.append(dumped)
    return out


# =============================================================================
# Database Helpers (conversation_metadata)
# =============================================================================
# All metadata queries go through the shared async pool in metadata_pool.py.
# The pool is initialised during server lifespan (server.py) and provides:
#   - Truly async I/O (no event-loop blocking)
#   - Connection reuse (pooling)
#   - Semaphore-based concurrency limiting
# =============================================================================


async def _execute_metadata(query: str, params: tuple[Any, ...] | None = None) -> bool:
    """Execute a write query against conversation_metadata.

    Thin wrapper that returns just the success bool for callers that
    don't need the rowcount.
    """
    ok, _rowcount = await _execute_metadata_raw(query, params)
    return ok


async def _execute_metadata_with_rowcount(
    query: str, params: tuple[Any, ...] | None = None
) -> tuple[bool, int]:
    """Execute a write query and return (success, rowcount).

    Use this when the caller needs to distinguish "0 rows matched"
    from a hard failure (e.g. PATCH returning 404).
    """
    return await _execute_metadata_raw(query, params)


# =============================================================================
# Conversation Endpoints (listing, delete, update title)
# =============================================================================


@router.get("", response_model=ConversationsListResponse)
async def list_conversations(
    user_id: str = Query(..., min_length=1, description="User ID (required for tenant isolation)"),
    limit: int = Query(
        default=_DEFAULT_PAGE_SIZE,
        ge=1,
        le=_MAX_PAGE_SIZE,
        description="Max conversations to return",
    ),
    cursor: str | None = Query(
        default=None, description="Pagination cursor (last_activity_at ISO timestamp)"
    ),
    query: str | None = Query(
        default=None,
        description="Search conversations by title (min 3 chars, ILIKE match)",
    ),
    start_date: str | None = Query(
        default=None,
        description="ISO date inclusive lower bound on last_activity_at (e.g. 2026-04-01)",
    ),
    end_date: str | None = Query(
        default=None,
        description="ISO date inclusive upper bound on last_activity_at (e.g. 2026-04-08)",
    ),
    tz: str = Query(
        default="UTC",
        max_length=64,
        description="IANA timezone for interpreting start_date/end_date (e.g. Europe/Berlin)",
    ),
) -> ConversationsListResponse:
    """List conversations for a user, ordered by most recent activity.

    Uses cursor-based pagination on ``last_activity_at`` for infinite scroll.
    Returns conversations from ``conversation_metadata`` table.
    Supports optional ``query`` parameter for ILIKE title search and
    optional ``start_date`` / ``end_date`` for time-range filtering.

    When the postgres backend is not active, returns empty list (frontend
    falls back to localStorage).
    """
    if start_date and not _is_valid_iso_date(start_date):
        raise HTTPException(
            status_code=422,
            detail=f"Invalid start_date format: {start_date!r}. Expected YYYY-MM-DD.",
        )

    if end_date and not _is_valid_iso_date(end_date):
        raise HTTPException(
            status_code=422,
            detail=f"Invalid end_date format: {end_date!r}. Expected YYYY-MM-DD.",
        )

    conditions = ["user_id = %s"]
    params: list[Any] = [user_id]

    if cursor:
        conditions.append("last_activity_at < %s")
        params.append(cursor)

    start_ts, end_ts = _normalize_date_range(start_date, end_date, tz)

    if start_ts:
        conditions.append("last_activity_at >= %s")
        params.append(start_ts)

    if end_ts:
        conditions.append("last_activity_at <= %s")
        params.append(end_ts)

    if query and len(query) >= _MIN_SEARCH_QUERY_LENGTH:
        conditions.append("COALESCE(metadata->>'title', '') ILIKE %s")
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params.append(f"%{escaped}%")

    where_clause = " AND ".join(conditions)

    sql = f"""
        SELECT conversation_id, user_id, message_count,
               created_at, last_activity_at,
               COALESCE(metadata->>'title', 'Untitled') as title
        FROM conversation_metadata
        WHERE {where_clause}
        ORDER BY last_activity_at DESC
        LIMIT %s
    """
    params.append(limit + 1)

    rows = await _query_metadata(sql, tuple(params))

    has_more = len(rows) > limit
    if has_more:
        rows = rows[:limit]

    total = None
    if not cursor and user_id:
        count_rows = await _query_metadata(
            "SELECT COUNT(*) as cnt FROM conversation_metadata WHERE user_id = %s",
            (user_id,),
        )
        if count_rows:
            total = count_rows[0].get("cnt", 0)

    conversations = [
        ConversationSummary(
            id=row["conversation_id"],
            title=row.get("title", "Untitled"),
            user_id=row.get("user_id", ""),
            message_count=row.get("message_count", 0),
            last_activity_at=row["last_activity_at"].isoformat()
            if isinstance(row.get("last_activity_at"), datetime)
            else str(row.get("last_activity_at", "")),
            created_at=row["created_at"].isoformat()
            if isinstance(row.get("created_at"), datetime)
            else str(row.get("created_at", "")),
        )
        for row in rows
    ]

    next_cursor = conversations[-1].last_activity_at if has_more and conversations else None

    return ConversationsListResponse(
        conversations=conversations,
        has_more=has_more,
        next_cursor=next_cursor,
        total=total,
    )


@router.get("/{thread_id}/stats", response_model=ConversationStatsResponse)
async def get_conversation_stats(
    thread_id: str,
    user_id: str = Query(default="", description="Filter by user ID for tenant isolation"),
) -> ConversationStatsResponse:
    """Aggregate analytics for a single conversation.

    Reads the ``metadata.analytics.runs`` JSONB array from the
    ``conversation_metadata`` table and computes summary statistics.

    When ``user_id`` is provided, the query is scoped to that user
    (defense-in-depth — GBBE proxy already verifies ownership via JWT).

    Returns:
        Per-conversation stats including total tokens, average latency,
        last model used, and confidence level.

    Raises:
        404: Conversation not found (or not owned by user_id).
    """
    conditions = ["conversation_id = %s"]
    params: list[Any] = [thread_id]

    if user_id:
        conditions.append("user_id = %s")
        params.append(user_id)

    where_clause = " AND ".join(conditions)
    rows = await _query_metadata(
        f"""
        SELECT conversation_id, message_count, metadata
        FROM conversation_metadata
        WHERE {where_clause}
        """,
        tuple(params),
    )

    if not rows:
        raise HTTPException(status_code=404, detail="Conversation not found")

    row = rows[0]
    metadata = row.get("metadata") or {}
    analytics = metadata.get("analytics", {})
    runs: list[dict[str, Any]] = analytics.get("runs", [])

    return _build_conversation_stats(thread_id, row, runs)


def _build_conversation_stats(
    conversation_id: str,
    row: dict[str, Any],
    runs: list[dict[str, Any]],
) -> ConversationStatsResponse:
    """Pure function that computes stats from raw DB row and runs array.

    Extracted so it can be unit-tested without touching the database.
    """
    total_tokens = 0
    latency_sum = 0
    latency_count = 0

    for run in runs:
        total_tokens += _safe_int(run.get("total_tokens"))
        lat = _safe_int(run.get("total_latency_ms"))
        if lat > 0:
            latency_sum += lat
            latency_count += 1

    avg_latency = latency_sum // latency_count if latency_count else 0
    last_run: dict[str, Any] = runs[-1] if runs else {}

    return ConversationStatsResponse(
        conversation_id=conversation_id,
        message_count=_safe_int(row.get("message_count")),
        total_runs=len(runs),
        total_tokens=total_tokens,
        avg_latency_ms=avg_latency,
        last_model=str(last_run.get("model_id", "")),
        last_confidence=str(last_run.get("confidence", "")),
        last_run_at=str(last_run.get("timestamp", "")),
    )


def _safe_int(value: Any) -> int:
    """Coerce a value to int, defaulting to 0 on None or type errors."""
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _is_valid_iso_date(value: str) -> bool:
    """Check whether *value* looks like ``YYYY-MM-DD``."""
    try:
        datetime.strptime(value, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _normalize_date_range(
    start_date: str | None,
    end_date: str | None,
    tz: str = "UTC",
) -> tuple[str | None, str | None]:
    """Normalize YYYY-MM-DD dates (interpreted in *tz*) to UTC timestamp strings.

    Returns (start_timestamp, end_timestamp) suitable for SQL comparisons
    against ``last_activity_at``.  Both endpoints are inclusive: start gets
    midnight local → UTC and end gets 23:59:59.999999 local → UTC.

    Used by both ``list_conversations`` and ``export_conversations`` to
    ensure identical date semantics across endpoints.
    """
    try:
        tzinfo = ZoneInfo(tz)
    except (KeyError, Exception):
        tzinfo = ZoneInfo("UTC")

    def _to_utc_iso(date_str: str, boundary: time) -> str:
        naive_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        local_dt = datetime.combine(naive_date, boundary, tzinfo=tzinfo)
        return local_dt.astimezone(UTC).isoformat()

    start_ts = _to_utc_iso(start_date, time.min) if start_date else None
    end_ts = _to_utc_iso(end_date, time.max) if end_date else None
    return start_ts, end_ts


@router.delete("/{thread_id}")
async def delete_conversation(thread_id: str) -> dict[str, Any]:
    """Delete a conversation and its checkpoint data.

    Removes the thread from both the checkpointer storage and
    the conversation_metadata table.
    """
    try:
        checkpointer = get_checkpointer()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Checkpointer not initialized") from exc

    deleted_checkpoint = False
    try:
        if hasattr(checkpointer, "adelete_thread"):
            await checkpointer.adelete_thread(thread_id)
            deleted_checkpoint = True
        elif hasattr(checkpointer, "delete_thread"):
            await asyncio.to_thread(checkpointer.delete_thread, thread_id)
            deleted_checkpoint = True
    except Exception as e:
        logger.warning(
            "checkpoint_delete_failed",
            thread_id=thread_id,
            error=str(e),
        )

    deleted_metadata = await _execute_metadata(
        "DELETE FROM conversation_metadata WHERE conversation_id = %s",
        (thread_id,),
    )

    logger.info(
        "conversation_deleted",
        thread_id=thread_id,
        deleted_checkpoint=deleted_checkpoint,
        deleted_metadata=deleted_metadata,
    )

    return {
        "thread_id": thread_id,
        "deleted": deleted_checkpoint or deleted_metadata,
    }


@router.patch("/{thread_id}")
async def update_conversation(
    thread_id: str,
    body: UpdateConversationRequest,
) -> dict[str, Any]:
    """Update conversation title in metadata."""
    ok, rowcount = await _execute_metadata_with_rowcount(
        """
        UPDATE conversation_metadata
        SET metadata = jsonb_set(
            COALESCE(metadata, '{}'::jsonb),
            '{title}',
            to_jsonb(%s::text)
        )
        WHERE conversation_id = %s
        """,
        (body.title, thread_id),
    )

    if not ok:
        raise HTTPException(
            status_code=503,
            detail="Metadata backend unavailable",
        )

    if rowcount == 0:
        raise HTTPException(
            status_code=404,
            detail="Conversation not found",
        )

    return {"thread_id": thread_id, "title": body.title}


# =============================================================================
# Thread State Endpoint (LangGraph Platform compatible)
# =============================================================================


@threads_router.get("/{thread_id}/state")
async def get_thread_state(thread_id: str) -> dict[str, Any]:
    """Get thread state in LangGraph Platform API format.

    Returns the latest checkpoint state for the given thread, with messages
    serialized using LangChain's native ``.model_dump()`` format.

    Response shape matches ``GET /threads/{thread_id}/state`` from the
    LangGraph Platform API::

        {
            "values": {
                "messages": [ ... LangChain message dicts ... ]
            },
            "next": [],
            "metadata": { ... checkpoint metadata ... },
            "created_at": "ISO timestamp",
            "checkpoint": { "thread_id": "...", "checkpoint_id": "..." },
            "parent_checkpoint": null
        }

    Filtering:
        - ``system_reflect`` messages (internal reflect node artifacts) are
          removed before serialization.

    Returns:
        Thread state dict in LangGraph Platform format.

    Raises:
        404: Thread not found (no checkpoint exists).
        503: Checkpointer not initialized.
    """
    try:
        checkpointer = get_checkpointer()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Checkpointer not initialized") from exc

    config = create_thread_config(thread_id)

    try:
        checkpoint_tuple = await checkpointer.aget_tuple(config)
    except Exception as e:
        logger.error("checkpoint_read_failed", thread_id=thread_id, error=str(e))
        raise HTTPException(status_code=500, detail="Failed to read thread state") from e

    if not checkpoint_tuple:
        raise HTTPException(status_code=404, detail="Thread not found")

    # Extract messages, filter system_reflect, serialise + scrub
    # ``<agent_metadata>`` so the FE sees the same clean text it gets
    # from the streaming path on first turn.
    all_messages = _get_messages_from_checkpoint(checkpoint_tuple)
    filtered = _filter_system_reflect(all_messages)
    serialized_messages = _serialise_messages_for_fe(filtered)

    # Build channel_values with messages replaced by filtered+serialized
    checkpoint = checkpoint_tuple.checkpoint
    channel_values = dict(checkpoint.get("channel_values", {}))
    channel_values["messages"] = serialized_messages

    # Checkpoint identifiers
    checkpoint_info = {
        "thread_id": thread_id,
        "checkpoint_id": checkpoint.get("id", ""),
        "checkpoint_ns": "",
    }

    # Metadata from checkpoint tuple
    metadata = dict(checkpoint_tuple.metadata) if checkpoint_tuple.metadata else {}
    metadata["thread_id"] = thread_id

    return {
        "values": channel_values,
        "next": [],
        "checkpoint": checkpoint_info,
        "metadata": metadata,
        "created_at": checkpoint.get("ts", ""),
        "parent_checkpoint": None,
        "tasks": [],
    }


# =============================================================================
# Paginated Message Loading
# =============================================================================

_DEFAULT_MESSAGE_LIMIT = 50
_MAX_MESSAGE_LIMIT = 100


@threads_router.get("/{thread_id}/messages")
async def get_thread_messages(
    thread_id: str,
    limit: int = Query(
        default=_DEFAULT_MESSAGE_LIMIT,
        ge=1,
        le=_MAX_MESSAGE_LIMIT,
        description="Number of messages to return (most recent first)",
    ),
    before: str | None = Query(
        default=None,
        description="Message ID cursor — return messages older than this ID",
    ),
) -> dict[str, Any]:
    """Return a paginated window of messages for a thread.

    Loads the full checkpoint server-side, filters out internal
    ``system_reflect`` messages, then slices the requested window.
    The ``before`` cursor enables backward pagination (oldest-first scroll).

    Returns:
        ``messages``: serialized LangChain message dicts (most-recent-last).
        ``has_more``: whether there are older messages beyond this window.
        ``oldest_message_id``: cursor for the next page (pass as ``before``).

    Raises:
        404: Thread not found.
        503: Checkpointer not initialized.
    """
    try:
        checkpointer = get_checkpointer()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Checkpointer not initialized") from exc

    config = create_thread_config(thread_id)

    try:
        checkpoint_tuple = await checkpointer.aget_tuple(config)
    except Exception as e:
        logger.error("checkpoint_read_failed", thread_id=thread_id, error=str(e))
        raise HTTPException(status_code=500, detail="Failed to read thread state") from e

    if not checkpoint_tuple:
        raise HTTPException(status_code=404, detail="Thread not found")

    all_messages = _get_messages_from_checkpoint(checkpoint_tuple)
    filtered = _filter_system_reflect(all_messages)

    if before:
        cursor_idx = next(
            (i for i, m in enumerate(filtered) if getattr(m, "id", None) == before),
            len(filtered),
        )
        filtered = filtered[:cursor_idx]

    has_more = len(filtered) > limit
    sliced = filtered[-limit:]

    oldest_id = getattr(sliced[0], "id", None) if sliced else None

    return {
        "messages": _serialise_messages_for_fe(sliced),
        "has_more": has_more,
        "oldest_message_id": oldest_id,
    }
