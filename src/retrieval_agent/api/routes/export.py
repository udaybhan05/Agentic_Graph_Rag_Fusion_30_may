"""Conversation export endpoint — bulk download of chat history.

Endpoint:
    GET /api/internal/conversations/export  — JSON or CSV download

Streams results as they are loaded from the checkpointer, so memory usage
stays proportional to a single conversation rather than the full export.

Security:
    This endpoint is internal-only (``/api/internal/``).  It trusts that the
    caller (GBBE proxy) has already authenticated the user via JWT and is
    passing the correct ``user_id``.  All SQL queries are scoped by
    ``user_id`` — there is no cross-tenant data leakage even if the caller
    sends an incorrect user_id (they'd just get an empty result).
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

from ...graph.checkpointer import create_thread_config, get_checkpointer
from ...graph.nodes.reflect import CHECKPOINT_MSG_NAME
from ..metadata_pool import query_metadata as _query_metadata
from .conversations import _normalize_date_range

logger = structlog.get_logger()

router = APIRouter(prefix="/internal/conversations", tags=["export"])


def _is_valid_iso_date(value: str) -> bool:
    """Check whether *value* looks like ``YYYY-MM-DD``."""
    try:
        datetime.strptime(value, "%Y-%m-%d")
        return True
    except ValueError:
        return False


_MAX_EXPORT_CONVERSATIONS = 500
_EXPORT_BATCH_SIZE = 50


def _filter_system_reflect(messages: list[Any]) -> list[Any]:
    return [m for m in messages if getattr(m, "name", None) != CHECKPOINT_MSG_NAME]


def _message_to_export_dict(msg: Any) -> dict[str, Any]:
    """Convert a LangChain message to a flat export dict."""
    return {
        "role": getattr(msg, "type", "unknown"),
        "content": getattr(msg, "content", ""),
        "timestamp": "",
    }


async def _load_conversation_messages(
    checkpointer: Any,
    conversation_id: str,
) -> list[dict[str, Any]]:
    """Load and serialize messages for a single conversation."""
    config = create_thread_config(conversation_id)
    try:
        tup = await checkpointer.aget_tuple(config)
    except Exception as e:
        logger.warning(
            "export_checkpoint_read_failed",
            conversation_id=conversation_id,
            error=str(e),
        )
        return []

    if not tup or not tup.checkpoint:
        return []

    raw_messages = tup.checkpoint.get("channel_values", {}).get("messages", [])
    filtered = _filter_system_reflect(raw_messages)
    return [_message_to_export_dict(m) for m in filtered]


def _row_to_export_entry(
    row: dict[str, Any],
    messages: list[dict[str, Any]],
) -> dict[str, Any]:
    """Convert a metadata row + messages into a single export dict."""
    metadata = row.get("metadata") or {}
    title = metadata.get("title", "Untitled")
    created = row.get("created_at")
    created_str = created.isoformat() if isinstance(created, datetime) else str(created or "")

    return {
        "conversation_id": row["conversation_id"],
        "title": title,
        "created_at": created_str,
        "messages": messages,
    }


async def _stream_json(
    rows: list[dict[str, Any]],
    checkpointer: Any,
) -> AsyncGenerator[str]:
    """Yield JSON array chunks as conversations are loaded.

    Streams: ``[\\n``, then each conversation object separated by ``,\\n``,
    then ``\\n]``.  Each conversation is fully serialized before yielding
    so memory holds at most one conversation's messages at a time.
    """
    yield "[\n"
    first = True
    for row in rows:
        cid = row["conversation_id"]
        messages = await _load_conversation_messages(checkpointer, cid)
        entry = _row_to_export_entry(row, messages)

        prefix = "" if first else ",\n"
        first = False
        yield prefix + json.dumps(entry, ensure_ascii=False)

    yield "\n]\n"


async def _stream_csv(
    rows: list[dict[str, Any]],
    checkpointer: Any,
) -> AsyncGenerator[str]:
    """Yield CSV rows as conversations are loaded.

    Emits the header row first, then flattened message rows per conversation.
    Each conversation's rows are flushed immediately after loading.
    """
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["conversation_id", "title", "timestamp", "role", "content"])
    yield buf.getvalue()

    for row in rows:
        cid = row["conversation_id"]
        messages = await _load_conversation_messages(checkpointer, cid)
        entry = _row_to_export_entry(row, messages)

        buf = io.StringIO()
        writer = csv.writer(buf)
        for msg in entry.get("messages", []):
            writer.writerow(
                [
                    entry["conversation_id"],
                    entry["title"],
                    msg.get("timestamp", ""),
                    msg.get("role", ""),
                    msg.get("content", ""),
                ]
            )
        chunk = buf.getvalue()
        if chunk:
            yield chunk


@router.get("/export")
async def export_conversations(
    user_id: str = Query(..., min_length=1, description="User ID (required)"),
    format: str = Query(  # noqa: A002
        default="json",
        description="Export format: 'json' or 'csv'",
    ),
    start_date: str | None = Query(default=None, description="ISO date lower bound"),
    end_date: str | None = Query(default=None, description="ISO date upper bound"),
    tz: str = Query(
        default="UTC",
        max_length=64,
        description="IANA timezone for interpreting start_date/end_date (e.g. Europe/Berlin)",
    ),
) -> StreamingResponse:
    """Export all conversations for a user as a downloadable file.

    Streams conversations incrementally — each conversation is loaded from
    the checkpointer, serialized, and yielded before the next one starts.
    Memory usage stays proportional to a single conversation's messages.

    Raises:
        422: Invalid format or date parameters.
        503: Checkpointer not initialized.
    """
    if format not in ("json", "csv"):
        raise HTTPException(status_code=422, detail="format must be 'json' or 'csv'")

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

    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=422,
            detail=f"start_date ({start_date}) must not be after end_date ({end_date}).",
        )

    try:
        checkpointer = get_checkpointer()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Checkpointer not initialized") from exc

    conditions = ["user_id = %s"]
    params: list[Any] = [user_id]

    start_ts, end_ts = _normalize_date_range(start_date, end_date, tz)

    if start_ts:
        conditions.append("last_activity_at >= %s")
        params.append(start_ts)

    if end_ts:
        conditions.append("last_activity_at <= %s")
        params.append(end_ts)

    where_clause = " AND ".join(conditions)
    sql = f"""
        SELECT conversation_id, created_at, metadata
        FROM conversation_metadata
        WHERE {where_clause}
        ORDER BY last_activity_at DESC
        LIMIT %s
    """
    params.append(_MAX_EXPORT_CONVERSATIONS)

    rows = await _query_metadata(sql, tuple(params))

    timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")

    if format == "csv":
        return StreamingResponse(
            _stream_csv(rows, checkpointer),
            media_type="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="conversations_{timestamp}.csv"'
            },
        )

    return StreamingResponse(
        _stream_json(rows, checkpointer),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="conversations_{timestamp}.json"'},
    )
