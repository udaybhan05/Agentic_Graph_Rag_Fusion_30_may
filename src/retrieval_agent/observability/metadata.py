"""Metadata builders for Phoenix tracing.

Creates properly structured metadata for traces and provides
LangGraph config builders.
"""

from __future__ import annotations

from typing import Any

__all__ = ["create_metadata", "create_graph_config"]


def create_metadata(
    *,
    user_id: str | None = None,
    session_id: str | None = None,
    conversation_id: str | None = None,
    tags: list[str] | None = None,
    department: str | None = None,
    role: str | None = None,
    environment: str | None = None,
    version: str | None = None,
    custom: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create metadata dict for Phoenix tracing.

    Args:
        user_id: User identifier for analytics
        session_id: Session/conversation ID for grouping
        conversation_id: Alias for session_id
        tags: Custom tags for filtering
        department: User's department
        role: User's role
        environment: Runtime environment (dev, staging, prod)
        version: Application version
        custom: Additional custom metadata

    Returns:
        Dict with trace metadata

    Example:
        >>> metadata = create_metadata(
        ...     user_id="user-123",
        ...     session_id="conv-abc",
        ...     department="legal",
        ...     environment="production",
        ... )
    """
    metadata: dict[str, Any] = {}

    if session_id or conversation_id:
        metadata["session_id"] = session_id or conversation_id

    if user_id:
        metadata["user_id"] = user_id

    # Build tags for filtering
    all_tags: list[str] = list(tags) if tags else []

    if environment:
        all_tags.append(f"env:{environment}")
        metadata["environment"] = environment
    if version:
        all_tags.append(f"version:{version}")
        metadata["version"] = version
    if department:
        all_tags.append(f"dept:{department}")
        metadata["department"] = department
    if role:
        all_tags.append(f"role:{role}")
        metadata["role"] = role

    if all_tags:
        metadata["tags"] = all_tags

    if custom:
        metadata.update(custom)

    return metadata


def create_graph_config(
    *,
    thread_id: str,
    user_id: str | None = None,
    department: str | None = None,
    role: str | None = None,
    environment: str | None = None,
    version: str | None = None,
    tags: list[str] | None = None,
    custom_metadata: dict[str, Any] | None = None,
    model_override: str | None = None,
    request_span_id: str | None = None,
) -> dict[str, Any]:
    """Create complete LangGraph config.

    Note: With Phoenix + auto-instrumentation, tracing happens automatically!
    Use with_trace_context() BEFORE calling graph.ainvoke() to set
    user_id, session_id, etc.

    This function creates the minimal config needed for LangGraph's
    checkpointer (conversation memory).

    Args:
        thread_id: Conversation/thread ID for checkpointer
        user_id: User identifier (for metadata only, use with_trace_context for tracing)
        department: User's department
        role: User's role
        environment: Runtime environment
        version: Application version
        tags: Custom tags
        custom_metadata: Additional metadata
        model_override: Optional LiteLLM model string to use instead of the default.
            Passed to graph nodes via configurable for per-request model selection
            (e.g. A/B testing, model comparison evaluations).
        request_span_id: Optional Phoenix span ID of the per-request root span,
            captured by the API endpoint **before** calling ``graph.ainvoke``.
            Used by ``finalize_node`` to set ``lra_span_id`` on AI messages
            (feedback flow → Phoenix span annotation) and for the
            ``X-Trace-ID`` response header. Note: cost_records uses
            ``correlation_id`` (X-Correlation-ID), not this span.

    Returns:
        Config for graph.ainvoke(state, config=config)

    Example:
        >>> # Set trace context first
        >>> with with_trace_context(user_id="user-abc", session_id="conv-123"):
        ...     config = create_graph_config(thread_id="conv-123")
        ...     result = await graph.ainvoke(state, config=config)
    """
    config: dict[str, Any] = {
        "configurable": {"thread_id": thread_id},
    }

    if model_override:
        config["configurable"]["model_override"] = model_override

    if request_span_id:
        config["configurable"]["request_span_id"] = request_span_id

    # Add metadata (useful for debugging, not required for tracing)
    metadata = create_metadata(
        user_id=user_id,
        session_id=thread_id,
        department=department,
        role=role,
        environment=environment,
        version=version,
        tags=tags,
        custom=custom_metadata,
    )

    if metadata:
        config["metadata"] = metadata

    return config
