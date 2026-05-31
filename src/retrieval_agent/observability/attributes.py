"""Semantic attribute helpers for OpenInference tracing.

This module provides helpers to add structured semantic attributes to spans,
using native OpenInference conventions for rich observability in Phoenix.

Key Features:
- Retrieval document attributes (documents with IDs, scores, content)
- Node-specific attributes (orchestrator decisions, retrieval stats)
- Session/user attributes (explicit span attribute setting)

All helpers are no-op safe - they gracefully degrade when:
- OpenInference is not installed
- No active span exists
- Span is not recording

Usage:
    >>> from retrieval_agent.observability.attributes import (
    ...     add_retrieval_documents,
    ...     add_node_attributes,
    ...     set_span_attributes,
    ... )
    >>>
    >>> # In a search function
    >>> results = await search(query)
    >>> add_retrieval_documents(results, query=query)
    >>>
    >>> # In a graph node
    >>> add_node_attributes("orchestrate", action="retrieve", skip_retrieval=False)
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..core.types import RetrievalResult

logger = logging.getLogger(__name__)

# OpenInference imports - lazy loaded for graceful degradation
_OPENINFERENCE_AVAILABLE: bool | None = None


def _check_openinference() -> bool:
    """Check if OpenInference is available (cached)."""
    global _OPENINFERENCE_AVAILABLE
    if _OPENINFERENCE_AVAILABLE is None:
        try:
            __import__("openinference.instrumentation")
            __import__("openinference.semconv.trace")
            _OPENINFERENCE_AVAILABLE = True
        except ImportError:
            _OPENINFERENCE_AVAILABLE = False
    return _OPENINFERENCE_AVAILABLE


def _get_current_span() -> Any:
    """Return the most specific active span, preferring the LangChain node span.

    The OpenInference LangChain instrumentor does **not** push the per-node
    span into OpenTelemetry's runtime context — it records a synthetic span
    attached to the LangChain run tree and only flushes it to Phoenix when the
    chain/node returns. That means ``opentelemetry.trace.get_current_span()``
    inside a node body returns the *outer* HTTP server span, not the node's
    own ``finalize`` / ``conversational_gate`` span.

    To land semantic attributes on the correct span we must ask the LangChain
    instrumentor for *its* current span (derived from
    ``langchain_core.runnables.config.var_child_runnable_config``), falling
    back to the OTel current span when the LangChain helper is not available
    (tests, non-graph call sites, or when tracing is disabled).
    """
    lc_span = None
    try:
        from openinference.instrumentation.langchain import (
            get_current_span as _lc_get_current_span,
        )

        lc_span = _lc_get_current_span()
    except ImportError:
        pass
    except Exception:  # noqa: BLE001 - intentional safety
        lc_span = None

    if lc_span is not None:
        try:
            if lc_span.is_recording():
                return lc_span
        except Exception:  # noqa: BLE001 - defensive: some span impls raise
            return lc_span

    try:
        from opentelemetry import trace as otel_trace

        span = otel_trace.get_current_span()
        if span and span.is_recording():
            return span
    except ImportError:
        pass
    return None


def capture_current_span() -> Any:
    """Snapshot the LangChain / OTel current span for later use.

    LangGraph nodes commonly do async work before writing span attributes
    (e.g. ``finalize`` awaits the parallel judge for up to ``judge.timeout_ms``
    before emitting ``execution.confidence`` et al.). Under the OpenInference
    LangChain instrumentor, the per-node span is **not** active in the OTel
    context — it lives in the LangChain run tree. Calling
    :func:`opentelemetry.trace.get_current_span` therefore returns the outer
    HTTP request span, and every attribute lands there instead of on the
    intended node span (``finalize`` / ``conversational_gate`` / ``agent`` /
    ``tool``). That makes per-node Phoenix dashboards
    (``retrieval_agent.judge.ran``, ``gate.classification`` etc.) unusable.

    The reliable fix is to ask the LangChain instrumentor for its current
    span via
    :func:`openinference.instrumentation.langchain.get_current_span`, which
    resolves the active run through ``langchain_core``'s callback manager.
    This helper centralises that lookup (with an OTel fallback) so node
    bodies can stay legible by just calling ``capture_current_span()`` at
    entry and threading the result into every later
    :func:`add_node_attributes` call.

    Returns the LangChain node span when available, otherwise the OTel
    current span, otherwise ``None``. Callers must treat a ``None`` return
    as "skip attribute writes" — never raise.
    """
    return _get_current_span()


# =============================================================================
# Retrieval Document Attributes
# =============================================================================


def add_retrieval_documents(
    results: list[RetrievalResult],
    *,
    query: str | None = None,
    source: str | None = None,
) -> None:
    """Add retrieval document attributes to the current span.

    Uses native OpenInference `retrieval.documents` convention for structured
    document visibility in Phoenix. Each document includes ID, content, score,
    and metadata.

    Args:
        results: List of RetrievalResult objects from search
        query: Optional query string (adds as input.value)
        source: Optional source identifier (weaviate, neo4j)

    Example:
        >>> results = await weaviate_hybrid_search(query, client)
        >>> if results.is_success():
        ...     add_retrieval_documents(results.value, query=query, source="weaviate")
    """
    if not _check_openinference():
        return

    span = _get_current_span()
    if span is None:
        return

    try:
        from openinference.instrumentation import Document, get_retriever_attributes
        from openinference.semconv.trace import SpanAttributes

        # Convert RetrievalResult to OpenInference Document format
        documents = [
            Document(
                id=r.id,
                content=r.content[:1000] if r.content else "",  # Truncate for trace size
                score=r.score,
                metadata={
                    **r.metadata,
                    "source": r.source,
                    "rerank_score": r.rerank_score,
                }
                if r.metadata
                else {"source": r.source},
            )
            for r in results
        ]

        # Use native OpenInference helper to get properly formatted attributes
        attrs = get_retriever_attributes(documents=documents)
        span.set_attributes(attrs)

        # Add query as input if provided
        if query:
            span.set_attribute(SpanAttributes.INPUT_VALUE, query)

        # Add source identifier
        if source:
            span.set_attribute("retrieval.source", source)

        logger.debug(
            "Added retrieval documents to span",
            extra={"doc_count": len(documents), "source": source},
        )

    except Exception as exc:  # noqa: BLE001 - intentional safety
        logger.debug("Failed to add retrieval documents: %s", exc)


# =============================================================================
# Node-Specific Attributes
# =============================================================================


def add_node_attributes(
    node_name: str,
    *,
    span: Any = None,
    **attributes: Any,
) -> None:
    """Add custom attributes to a graph-node span.

    Uses OpenInference graph node conventions plus custom namespaced attributes
    for node-specific visibility in Phoenix.

    Attributes are prefixed with ``retrieval_agent.`` for namespacing.

    Args:
        node_name: Name of the graph node (orchestrate, retrieve, fuse, etc.)
        span: Explicit span to write to. **Strongly recommended** for
            LangGraph nodes — capture the node span at entry with
            :func:`capture_current_span` (which resolves the LangChain
            instrumentor's run-tree span, not the outer OTel HTTP span) and
            thread it through. When omitted, the helper falls back to
            :func:`_get_current_span`, which also prefers the LangChain span
            but only works while the LangChain callback context is still
            active on the current task.
        **attributes: Key-value pairs to add as span attributes.

    Example:
        >>> from retrieval_agent.observability.attributes import (
        ...     capture_current_span, add_node_attributes,
        ... )
        >>> async def my_node(state):
        ...     span = capture_current_span()  # capture BEFORE async work
        ...     await some_long_running_coroutine()
        ...     add_node_attributes("my_node", span=span, foo="bar")
    """
    if not _check_openinference():
        return

    if span is None:
        span = _get_current_span()
    if span is None:
        return

    try:
        from openinference.semconv.trace import SpanAttributes

        # Set graph node name using OpenInference convention
        span.set_attribute(SpanAttributes.GRAPH_NODE_NAME, node_name)

        # Add custom attributes with namespace prefix
        for key, value in attributes.items():
            if value is None:
                continue

            attr_name = f"retrieval_agent.{key}"

            # Handle different value types
            if isinstance(value, (str, int, float, bool)):
                span.set_attribute(attr_name, value)
            elif isinstance(value, (list, tuple)):
                # Convert list to JSON for complex types
                if value and isinstance(value[0], str):
                    span.set_attribute(attr_name, list(value))
                else:
                    span.set_attribute(attr_name, json.dumps(value))
            elif isinstance(value, dict):
                span.set_attribute(attr_name, json.dumps(value))
            else:
                # Convert to string for other types
                span.set_attribute(attr_name, str(value))

    except Exception as exc:  # noqa: BLE001 - intentional safety
        logger.debug("Failed to add node attributes: %s", exc)


# =============================================================================
# Session/User Attributes (Explicit Setting)
# =============================================================================


def set_span_attributes(
    *,
    user_id: str | None = None,
    session_id: str | None = None,
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    input_value: str | None = None,
    output_value: str | None = None,
) -> None:
    """Set session/user attributes on the current span explicitly.

    Use this when you need to ensure attributes are set directly on the span
    (not just in context). Useful when auto-propagation isn't working.

    For Phoenix Sessions to display conversation properly, set input_value
    (user query) and output_value (AI response) on the root span.

    Args:
        user_id: User identifier
        session_id: Session/conversation ID
        tags: List of searchable tags
        metadata: Additional key-value metadata
        input_value: User query/input (for Sessions conversation view)
        output_value: AI response/output (for Sessions conversation view)
    """
    if not _check_openinference():
        return

    span = _get_current_span()
    if span is None:
        return

    try:
        from openinference.semconv.trace import SpanAttributes

        if session_id:
            span.set_attribute(SpanAttributes.SESSION_ID, session_id)
        if user_id:
            span.set_attribute(SpanAttributes.USER_ID, user_id)
        if tags:
            span.set_attribute(SpanAttributes.TAG_TAGS, tags)
        if metadata:
            span.set_attribute(SpanAttributes.METADATA, json.dumps(metadata))
        if input_value:
            span.set_attribute(SpanAttributes.INPUT_VALUE, input_value)
        if output_value:
            span.set_attribute(SpanAttributes.OUTPUT_VALUE, output_value)

    except Exception as exc:  # noqa: BLE001 - intentional safety
        logger.debug("Failed to set span attributes: %s", exc)


# =============================================================================
# Tool Attributes
# =============================================================================


def compute_hash(text: str) -> str:
    """Return the first 8 hex characters of the SHA-256 digest of *text*.

    Used for config/prompt change detection in trace attributes.
    """
    return hashlib.sha256(text.encode()).hexdigest()[:8]
