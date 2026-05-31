"""Phoenix/OpenInference decorators and context managers.

OpenInference provides powerful tracing decorators via OITracer:
- @tracer.chain: Trace data processing pipelines
- @tracer.tool: Trace tool/API calls
- @tracer.llm: Trace LLM calls with input/output processing
- @tracer.agent: Trace agent reasoning blocks

Custom decorators for this codebase:
- @node_output: Add attributes to LangGraph node spans based on output
(See ``retriever.py`` for the @retriever decorator.)

Context managers:
- using_attributes: Set session_id, user_id, tags, metadata
- suppress_tracing: Pause tracing temporarily
- capture_span_context: Get span IDs for annotations

Note: LangChain/LangGraph are auto-instrumented! These decorators are for
custom functions that aren't automatically traced.
"""

from __future__ import annotations

import functools
import inspect
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any, ParamSpec, Self, TypeVar

from .client import get_tracer, is_available
from .config import is_enabled

logger = logging.getLogger(__name__)


class _NoopCtx:
    """Dual-protocol noop context manager (sync + async).

    Supports both ``with _NoopCtx()`` and ``async with _NoopCtx()`` so callers
    don't need to know whether Phoenix is available.
    """

    def __enter__(self) -> _NoopCtx:
        return self

    def __exit__(self, *_: object) -> bool | None:
        return None

    async def __aenter__(self) -> _NoopCtx:
        return self

    async def __aexit__(self, *_: object) -> bool | None:
        return None


# Type variables for decorators
F = TypeVar("F", bound=Callable[..., Any])
T = TypeVar("T")
P = ParamSpec("P")

# Import OpenInference context managers if available
_using_attributes: Any = None
_using_session: Any = None
_using_user: Any = None
_using_metadata: Any = None
_using_tags: Any = None
_suppress_tracing: Any = None
_capture_span_context: Any = None

try:
    from openinference.instrumentation import (
        capture_span_context as _oi_capture_span_context,
    )
    from openinference.instrumentation import (
        suppress_tracing as _oi_suppress_tracing,
    )
    from openinference.instrumentation import (
        using_attributes as _oi_using_attributes,
    )
    from openinference.instrumentation import (
        using_metadata as _oi_using_metadata,
    )
    from openinference.instrumentation import using_session as _oi_using_session
    from openinference.instrumentation import using_tags as _oi_using_tags
    from openinference.instrumentation import using_user as _oi_using_user

    _using_attributes = _oi_using_attributes
    _using_session = _oi_using_session
    _using_user = _oi_using_user
    _using_metadata = _oi_using_metadata
    _using_tags = _oi_using_tags
    _suppress_tracing = _oi_suppress_tracing
    _capture_span_context = _oi_capture_span_context
except ImportError:
    pass


# =============================================================================
# Decorators for custom functions (via OITracer)
# =============================================================================


def chain(name: str | None = None) -> Callable[[F], F]:
    """Decorator to trace a chain/pipeline function.

    Use for data processing pipelines, orchestration logic, etc.

    Args:
        name: Custom span name (defaults to function name)

    Example:
        >>> @chain(name="process-documents")
        >>> async def process_docs(docs: list) -> list:
        ...     return [transform(d) for d in docs]
    """
    tracer = get_tracer()
    if tracer is None:
        return lambda fn: fn  # type: ignore[return-value]
    return tracer.chain(name=name)  # type: ignore[return-value]


def tool(
    name: str | None = None,
    description: str | None = None,
) -> Callable[[F], F]:
    """Decorator to trace a tool/API call.

    Use for external API calls, database queries, etc.
    Automatically captures tool name, description, and parameters.

    Args:
        name: Tool name (defaults to function name)
        description: Tool description (defaults to docstring)

    Example:
        >>> @tool(name="fetch-weather")
        >>> async def get_weather(city: str) -> dict:
        ...     '''Fetch weather for a city.'''
        ...     return await weather_api.get(city)
    """
    tracer = get_tracer()
    if tracer is None:
        return lambda fn: fn  # type: ignore[return-value]
    return tracer.tool(name=name, description=description)  # type: ignore[return-value]


def llm(
    name: str | None = None,
    process_input: Callable[..., dict[str, Any]] | None = None,
    process_output: Callable[..., dict[str, Any]] | None = None,
) -> Callable[[F], F]:
    """Decorator to trace an LLM call.

    Use for custom LLM calls not auto-instrumented by OpenInference.
    Supports sync/async functions and generators.

    Args:
        name: Span name (defaults to function name)
        process_input: Custom function to extract input attributes
        process_output: Custom function to extract output attributes

    Example:
        >>> @llm(name="custom-llm")
        >>> async def call_llm(prompt: str) -> str:
        ...     return await my_llm.generate(prompt)
    """
    tracer = get_tracer()
    if tracer is None:
        return lambda fn: fn  # type: ignore[return-value]
    return tracer.llm(  # type: ignore[return-value]
        name=name, process_input=process_input, process_output=process_output
    )


def agent(name: str | None = None) -> Callable[[F], F]:
    """Decorator to trace an agent reasoning block.

    Use for agent decision-making, planning, etc.
    Similar to @chain but marked as "agent" type in Phoenix.

    Args:
        name: Span name (defaults to function name)

    Example:
        >>> @agent(name="orchestrator")
        >>> async def decide_next_action(state: dict) -> str:
        ...     return analyze_and_decide(state)
    """
    tracer = get_tracer()
    if tracer is None:
        return lambda fn: fn  # type: ignore[return-value]
    return tracer.agent(name=name)  # type: ignore[return-value]


# =============================================================================
# @node_output decorator for LangGraph nodes
# =============================================================================


# Type alias for attribute extractor functions
# Takes (state_dict, output_dict) and returns attributes
NodeAttributeExtractor = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]


def node_output(
    name: str,
    extract: NodeAttributeExtractor,
) -> Callable[[F], F]:
    """Decorator to add attributes to LangGraph node spans based on state and output.

    Since LangGraph auto-instruments nodes (creates spans), this decorator
    inspects both the input state and return value, then adds custom attributes
    to the existing span.

    Args:
        name: Node name (for graph.node.name attribute)
        extract: Function that takes (state_dict, output_dict) and returns
                 attributes to add to the span

    Example:
        >>> def extract_retrieve_attrs(state: dict, output: dict) -> dict:
        ...     exec_data = output.get("execution_data", {})
        ...     return {
        ...         "tools_executed": list(exec_data.keys()),
        ...         "total_count": sum(
        ...             len(v.get("data", [])) for v in exec_data.values()
        ...         ),
        ...     }
        >>>
        >>> @node_output("fuse", extract=extract_fuse_attrs)
        >>> async def fuse_node(state):
        ...     # Pure business logic
        ...     return {"fused_results": [...]}
    """

    def decorator(fn: F) -> F:
        @functools.wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            # Extract state from first argument (LangGraph convention)
            state_dict: dict[str, Any] = {}
            if args:
                first_arg = args[0]
                if isinstance(first_arg, dict):
                    state_dict = first_arg

            # Call the actual function
            result = await fn(*args, **kwargs)

            # Add attributes to current span
            try:
                from opentelemetry import trace as otel_trace

                span = otel_trace.get_current_span()
                if span and span.is_recording():
                    from openinference.semconv.trace import SpanAttributes

                    # Set graph node name
                    span.set_attribute(SpanAttributes.GRAPH_NODE_NAME, name)

                    # Extract output dict from result
                    # Handle both dict returns and Command objects
                    output_dict: dict[str, Any] = {}
                    if isinstance(result, dict):
                        output_dict = result
                    elif hasattr(result, "update"):
                        # LangGraph Command object
                        output_dict = result.update or {}

                    # Extract and add attributes using both state and output
                    attrs = extract(state_dict, output_dict)
                    for key, value in attrs.items():
                        if value is not None:
                            attr_name = f"retrieval_agent.{key}"
                            if isinstance(value, (str, int, float, bool)):
                                span.set_attribute(attr_name, value)
                            elif isinstance(value, (list, tuple)):
                                if value and isinstance(value[0], str):
                                    span.set_attribute(attr_name, list(value))
                                else:
                                    span.set_attribute(attr_name, json.dumps(value))
                            elif isinstance(value, dict):
                                span.set_attribute(attr_name, json.dumps(value))
                            else:
                                span.set_attribute(attr_name, str(value))

            except (ImportError, AttributeError, TypeError) as e:
                logger.debug("Failed to add node output attributes: %s", e)

            return result

        if inspect.iscoroutinefunction(fn):
            return async_wrapper  # type: ignore[return-value]

        # Sync version (less common for LangGraph nodes)
        @functools.wraps(fn)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            result = fn(*args, **kwargs)
            # Same logic but sync - simplified for now
            return result

        return sync_wrapper  # type: ignore[return-value]

    return decorator


# =============================================================================
# Pre-built attribute extractors for common node patterns
# =============================================================================


# =============================================================================
# Context managers for trace attributes
# =============================================================================


def with_trace_context(
    *,
    user_id: str | None = None,
    session_id: str | None = None,
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
) -> Any:
    """Context manager to set trace-level attributes on the current span.

    Sets OpenInference attributes on the current span (typically created by
    FastAPIInstrumentor) and propagates them to child spans via using_attributes.

    This is the native Phoenix/OpenInference way to enrich traces with:
    - session.id: Groups traces by conversation (for Sessions view)
    - user.id: Enables user-level analytics
    - tag.tags: Searchable labels for filtering
    - metadata: Additional key-value data

    Args:
        user_id: User identifier for per-user analytics
        session_id: Session/conversation ID for grouping traces
        tags: List of searchable tags (e.g., ["env:prod", "dept:legal"])
        metadata: Additional key-value metadata

    Returns:
        Context manager (sync/async compatible)

    Example:
        >>> async def handle_request(request):
        ...     async with with_trace_context(
        ...         user_id=request.user_id,
        ...         session_id=request.conversation_id,
        ...         tags=["production"],
        ...         metadata={"department": "legal"},
        ...     ):
        ...         return await graph.ainvoke(state)
    """
    if not is_available() or not is_enabled():
        return _NoopCtx()

    # Context manager that:
    # 1. Sets attributes on the CURRENT span (FastAPI root span)
    # 2. Uses using_attributes for propagation to child spans

    class _TraceContext:
        """Attributes context manager (sync/async compatible)."""

        def __init__(self) -> None:
            self._attr_context: Any = None

        def _setup(self) -> None:
            """Set attributes on current span and context."""
            # Set attributes directly on the current span (FastAPI root span)
            try:
                from openinference.semconv.trace import SpanAttributes
                from opentelemetry import trace as otel_trace

                span = otel_trace.get_current_span()
                if span and span.is_recording():
                    if session_id:
                        span.set_attribute(SpanAttributes.SESSION_ID, session_id)
                    if user_id:
                        span.set_attribute(SpanAttributes.USER_ID, user_id)
                    if tags:
                        span.set_attribute(SpanAttributes.TAG_TAGS, tags)
                    if metadata:
                        import json

                        span.set_attribute(SpanAttributes.METADATA, json.dumps(metadata))
                    # Inject correlation-id for log↔trace linkage
                    try:
                        from ..core.correlation import get_correlation_id

                        cid = get_correlation_id()
                        if cid and cid != "unknown":
                            span.set_attribute("retrieval_agent.correlation_id", cid)
                    except ImportError:
                        pass
            except ImportError:
                pass

            # Also set via using_attributes for propagation to child spans
            if _using_attributes is not None:
                self._attr_context = _using_attributes(
                    session_id=session_id or "",
                    user_id=user_id or "",
                    tags=tags,
                    metadata=metadata,
                )
                self._attr_context.__enter__()

        def _teardown(self, exc_info: tuple[Any, ...] = (None, None, None)) -> None:
            """Clean up context."""
            if self._attr_context is not None:
                self._attr_context.__exit__(*exc_info)

        def __enter__(self) -> Self:
            self._setup()
            return self

        def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
            self._teardown((exc_type, exc_val, exc_tb))

        async def __aenter__(self) -> Self:
            self._setup()
            return self

        async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
            self._teardown((exc_type, exc_val, exc_tb))

    return _TraceContext()


def suppress_tracing() -> Any:
    """Context manager to pause OpenTelemetry tracing.

    Use when you want to exclude certain operations from tracing,
    e.g., health checks, internal bookkeeping, etc.

    Example:
        >>> with suppress_tracing():
        ...     # This code won't be traced
        ...     result = internal_health_check()
    """
    if not is_available() or _suppress_tracing is None:
        return _NoopCtx()

    return _suppress_tracing()


def capture_span_context() -> Any:
    """Context manager to capture span context for annotations.

    Use when you need to get the span ID to add annotations/evaluations later.

    Example:
        >>> with capture_span_context() as capture:
        ...     result = await graph.ainvoke(state)
        ...     span_id = capture.get_last_span_id()
        ...     # Later: add annotation to this span
        ...     client.annotations.add(span_id=span_id, ...)
    """
    if not is_available() or _capture_span_context is None:
        # Return a dummy capture object
        class DummyCapture:
            def get_first_span_id(self) -> None:
                return None

            def get_last_span_id(self) -> None:
                return None

            def __enter__(self) -> Self:
                return self

            def __exit__(self, *args: Any) -> None:
                pass

        return DummyCapture()

    return _capture_span_context()


# =============================================================================
# Convenience wrappers for individual attributes
# =============================================================================


def using_session(session_id: str) -> Any:
    """Context manager to set session ID only.

    Example:
        >>> with using_session("conv-123"):
        ...     await graph.ainvoke(state)
    """
    if not is_available() or _using_session is None or not is_enabled():
        return _NoopCtx()

    return _using_session(session_id)


def using_user(user_id: str) -> Any:
    """Context manager to set user ID only.

    Example:
        >>> with using_user("user-abc"):
        ...     await graph.ainvoke(state)
    """
    if not is_available() or _using_user is None or not is_enabled():
        return _NoopCtx()

    return _using_user(user_id)


def using_metadata_ctx(metadata: dict[str, Any]) -> Any:
    """Context manager to set metadata only.

    Example:
        >>> with using_metadata_ctx({"department": "legal"}):
        ...     await graph.ainvoke(state)
    """
    if not is_available() or _using_metadata is None or not is_enabled():

        @asynccontextmanager
        async def _noop() -> AsyncIterator[None]:
            yield

        return _noop()

    return _using_metadata(metadata)


def using_tags_ctx(tags: list[str]) -> Any:
    """Context manager to set tags only.

    Example:
        >>> with using_tags_ctx(["env:prod", "priority:high"]):
        ...     await graph.ainvoke(state)
    """
    if not is_available() or _using_tags is None or not is_enabled():

        @asynccontextmanager
        async def _noop() -> AsyncIterator[None]:
            yield

        return _noop()

    return _using_tags(tags)
