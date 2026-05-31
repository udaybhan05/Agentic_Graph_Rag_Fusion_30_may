"""Request-scoped context variables for tool execution.

Uses Python's ``contextvars`` to propagate request-scoped data (like
``user_id`` and document filters) from the graph state into tool
functions without modifying their signatures.

Set in the ``tool_node`` wrapper (before ToolNode invocation).
Read by tools that need request-scoped data (e.g. ``personal_rag``).
"""

from contextvars import ContextVar

# ── User identity ────────────────────────────────────────────────────────
# Populated from AppContext / CopilotKit forwarded_props.
# Used by personal_rag tool as X-User-ID header.
current_user_id: ContextVar[str] = ContextVar("current_user_id", default="")


def set_current_user_id(uid: str) -> None:
    """Set the current user ID for this async context."""
    current_user_id.set(uid)


def get_current_user_id() -> str:
    """Get the current user ID for this async context."""
    return current_user_id.get()


# ── Personal RAG document filter ─────────────────────────────────────────
# Normalised list of document ID strings, or None when unscoped.
# Populated from AG-UI context in tool_node (normalised from raw dict).
_personal_rag_doc_ids: ContextVar[list[str] | None] = ContextVar(
    "personal_rag_doc_ids", default=None
)


def set_personal_rag_doc_ids(doc_ids: list[str] | None) -> None:
    """Set the personal RAG document IDs for this async context."""
    _personal_rag_doc_ids.set(doc_ids)


def get_personal_rag_doc_ids() -> list[str] | None:
    """Get the personal RAG document IDs for this async context."""
    return _personal_rag_doc_ids.get()


# ── Conversation turn context for Thinky Actions skills ──────────────────
# Populated from the graph ``messages`` channel by the tool_node wrapper
# right before it delegates to the underlying ``ToolNode``. Read by the
# Thinky Actions tool factory so it can thread prior conversation into
# ``/execute_lra`` (FR-008). Not useful to retrieval tools — they key off
# ``query``/``content`` args in the AIMessage.tool_call directly.
_current_turn_messages: ContextVar[list | None] = ContextVar("current_turn_messages", default=None)


def set_current_turn_messages(messages: list | None) -> None:
    """Stash the in-turn message stack for tools that need prior context."""
    _current_turn_messages.set(messages)


def get_current_turn_messages() -> list | None:
    """Return the in-turn message stack, or ``None`` if none was stashed."""
    return _current_turn_messages.get()


# ── Slash-dispatch flag for the thinky-actions wrapper ───────────────────
# Mirrored from ``state["was_skill_dispatch"]`` by the tool_node wrapper
# right before it delegates to ``ToolNode``. The thinky-actions tool
# wrapper reads this to enforce the structural rule: on a non-slash turn
# (no slash command this turn), only iteration is permitted; a fresh
# dispatch must be refused with ``skill_requires_slash``. Encoding the
# rule structurally (not via prompt) means the LLM cannot fall back to
# silent regeneration on iteration failure — production caught that
# pattern (correlation 58e75d6b) discarding user content.
_was_skill_dispatch: ContextVar[bool] = ContextVar("was_skill_dispatch", default=False)


def set_was_skill_dispatch(flag: bool) -> None:
    """Stash ``state["was_skill_dispatch"]`` for the active tool batch."""
    _was_skill_dispatch.set(bool(flag))


def get_was_skill_dispatch() -> bool:
    """Return whether the user typed a slash command this turn."""
    return _was_skill_dispatch.get()
