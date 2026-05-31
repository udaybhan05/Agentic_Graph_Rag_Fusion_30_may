"""Message feedback endpoint for thumbs up/down on agent responses.

Maps AG-UI run_id → OTEL span_id via a TTL cache, then creates
a Phoenix annotation on that span so feedback appears in traces.

Security:
    ``user_id`` is required in the request body.  Before annotating, the
    endpoint verifies that the ``thread_id`` belongs to the given
    ``user_id`` by querying ``conversation_metadata``.  This prevents
    annotation poisoning where a caller submits feedback for another
    user's run.

    Note: ``_run_span_cache`` is in-process (TTLCache).  In a multi-worker
    deployment each worker has its own cache.  This is acceptable while
    running a single worker (current deployment).  See TECH-DEBT-001 for
    the Redis migration plan.
"""

import uuid
from typing import Literal

import structlog
from cachetools import TTLCache
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ...observability.span_annotations import add_annotation
from ..metadata_pool import query_metadata as _query_metadata

logger = structlog.get_logger()

router = APIRouter(prefix="/glass-box", tags=["feedback"])

_run_span_cache: TTLCache[str, str] = TTLCache(maxsize=10_000, ttl=3600)


def record_run_span(run_id: str, span_id: str, user_id: str = "") -> None:
    """Store run_id → (span_id, user_id) mapping for later feedback lookups."""
    _run_span_cache[run_id] = span_id


def get_span_for_run(run_id: str) -> str | None:
    """Look up the span_id for a given run_id."""
    return _run_span_cache.get(run_id)


class FeedbackRequest(BaseModel):
    """Feedback request from the frontend.

    Either ``run_id`` or ``span_id`` must be provided. ``run_id`` is the
    AG-UI UUID set during streaming; the endpoint maps it to a span via
    the in-process TTL cache (lives 1 hour, single-worker). ``span_id``
    is the Phoenix root span ID that LRA persists on each AI message's
    ``additional_kwargs.lra_span_id`` at finalize time — feedback on
    history-reloaded prior turns rides on this path because it skips
    the cache and works after the TTL has expired or across workers.
    """

    thread_id: str = Field(description="Conversation/thread ID")
    message_id: str = Field(description="AG-UI message ID being rated")
    run_id: str = Field(default="", description="AG-UI run ID (live feedback path)")
    span_id: str = Field(
        default="",
        description="Phoenix span ID (durable feedback path; preferred over run_id)",
    )
    user_id: str = Field(..., min_length=1, description="User ID — must own the thread_id")
    feedback_type: Literal["thumbs_up", "thumbs_down"] = Field(description="Feedback type")
    explanation: str = Field(default="", description="Optional free-text explanation")


class FeedbackResponse(BaseModel):
    """Response confirming feedback was recorded."""

    status: str = "ok"
    feedback_id: str = Field(description="Unique feedback record ID")


async def _verify_thread_ownership(thread_id: str, user_id: str) -> None:
    """Verify the thread belongs to the user, or raise 403/404."""
    rows = await _query_metadata(
        "SELECT 1 FROM conversation_metadata WHERE conversation_id = %s AND user_id = %s",
        (thread_id, user_id),
    )
    if not rows:
        raise HTTPException(
            status_code=403,
            detail=f"Thread '{thread_id}' not found or not owned by user.",
        )


@router.post("/feedback", response_model=FeedbackResponse)
async def submit_feedback(request: FeedbackRequest) -> FeedbackResponse:
    """Submit user feedback (thumbs up/down) on an agent response.

    Verifies thread ownership, then looks up the OTEL span for the given
    run_id and creates a Phoenix annotation.
    """
    await _verify_thread_ownership(request.thread_id, request.user_id)

    # Prefer the explicit span_id (durable: LRA persists it on each AI
    # message at finalize, so feedback works on history-reloaded prior
    # turns regardless of TTL or worker). Fall back to the AG-UI run_id
    # cache for live-streaming feedback that hasn't yet been finalized
    # into the message's additional_kwargs.
    span_id: str = request.span_id
    if not span_id and request.run_id:
        span_id = get_span_for_run(request.run_id) or ""

    if not span_id:
        if not request.span_id and not request.run_id:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Feedback requires either ``span_id`` (preferred — from "
                    "the AI message's ``additional_kwargs.lra_span_id``) or "
                    "``run_id`` (live AG-UI run, valid within 1 hour)."
                ),
            )
        raise HTTPException(
            status_code=404,
            detail=(
                f"Run ID '{request.run_id}' not found or expired. "
                "Submit ``span_id`` from the message metadata for durable "
                "feedback, or send within 1 hour of the response."
            ),
        )

    label = request.feedback_type
    score = 1.0 if request.feedback_type == "thumbs_up" else 0.0

    success = add_annotation(
        span_id=span_id,
        name="user_feedback",
        label=label,
        score=score,
        explanation=request.explanation or None,
        annotator_kind="HUMAN",
        metadata={
            "thread_id": request.thread_id,
            "message_id": request.message_id,
            "user_id": request.user_id,
        },
    )

    feedback_id = str(uuid.uuid4())

    logger.info(
        "feedback_submitted",
        feedback_id=feedback_id,
        run_id=request.run_id,
        user_id=request.user_id,
        feedback_type=request.feedback_type,
        annotation_ok=success,
    )

    return FeedbackResponse(feedback_id=feedback_id)
