"""Shared helper functions for API endpoints."""

import uuid
from typing import Any

from ..core.messages import _AGENT_METADATA_RE, coerce_message_text
from ..graph.context import AppContext
from .dependencies import get_kb_client, get_llm_generator
from .models import QueryRequest

__all__ = [
    "coerce_message_text",
    "create_app_context",
    "generate_conversation_id",
    "safe_serialize",
    "strip_agent_metadata_text",
]


def strip_agent_metadata_text(text: str) -> str:
    """Remove ``<agent_metadata>…</agent_metadata>`` blocks from a string.

    Used to sanitise final AIMessage content before it reaches the UI or is
    persisted as a conversation title. Safe to call on any string — returns
    the input unchanged when no tag is present.
    """
    if not text or "<agent_metadata>" not in text.lower():
        return text
    return _AGENT_METADATA_RE.sub("", text).rstrip()


def generate_conversation_id() -> str:
    """Generate a unique conversation ID."""
    return f"conv-{uuid.uuid4().hex[:12]}"


def create_app_context(request: QueryRequest) -> AppContext:
    """
    Create AppContext from request for runtime injection.

    Args:
        request: The API query request

    Returns:
        AppContext with KB client, LLM generator, and user info
    """
    user_ctx = request.user_context
    return AppContext(
        kb_client=get_kb_client(),
        llm_generator=get_llm_generator(),
        user_id=(user_ctx.user_id if user_ctx else "") or "",
        department=(user_ctx.department if user_ctx else "") or "",
        role=(user_ctx.role if user_ctx else "") or "",
    )


def safe_serialize(obj: Any) -> dict[str, Any] | None:
    """Safely serialize an object to a dict for debug output."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        # Limit nested dict serialization to avoid huge outputs
        result = {}
        for key, value in obj.items():
            if isinstance(value, (str, int, float, bool, type(None))):
                result[key] = value
            elif isinstance(value, list):
                result[key] = f"[list of {len(value)} items]"
            elif isinstance(value, dict):
                result[key] = f"{{dict with {len(value)} keys}}"
            elif hasattr(value, "__class__"):
                result[key] = f"<{value.__class__.__name__}>"
            else:
                result[key] = str(value)[:100]
        return result
    if hasattr(obj, "model_dump"):
        return {"_type": obj.__class__.__name__, "_truncated": True}
    return {"_type": type(obj).__name__, "_value": str(obj)[:200]}
