"""Manual span creation helpers for fine-grained tracing.

This module provides helpers for creating custom spans within graph nodes
when auto-instrumentation doesn't capture the desired granularity.

Key Features:
- Context manager for substep spans within nodes
- Proper parent-child span relationships
- Automatic attribute inheritance

Usage:
    >>> from retrieval_agent.observability.spans import create_span
    >>>
    >>> async def domain_search(state):
    ...     with create_span("weaviate-search", kind="retriever") as span:
    ...         results = await weaviate_search(query)
    ...         span.set_attribute("result_count", len(results))
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)

# OpenTelemetry imports - lazy loaded for graceful degradation
_OTEL_AVAILABLE: bool | None = None


def _check_otel() -> bool:
    """Check if OpenTelemetry is available (cached)."""
    global _OTEL_AVAILABLE
    if _OTEL_AVAILABLE is None:
        try:
            __import__("opentelemetry.trace")
            _OTEL_AVAILABLE = True
        except ImportError:
            _OTEL_AVAILABLE = False
    return _OTEL_AVAILABLE


def get_tracer(name: str = "retrieval-agent") -> Any:
    """Get an OpenTelemetry tracer instance.

    Args:
        name: Tracer name (defaults to retrieval-agent)

    Returns:
        Tracer instance or None if OTEL not available
    """
    if not _check_otel():
        return None

    try:
        from opentelemetry import trace as otel_trace

        return otel_trace.get_tracer(name)
    except Exception:  # noqa: BLE001
        return None


@contextmanager
def create_span(
    name: str,
    *,
    kind: str | None = None,
    attributes: dict[str, Any] | None = None,
) -> Iterator[Any]:
    """Create a child span for a substep within a node.

    This context manager creates a new span as a child of the current span,
    allowing fine-grained tracing of operations within graph nodes.

    Args:
        name: Span name (e.g., "weaviate-search", "neo4j-search")
        kind: Optional OpenInference span kind (chain, tool, retriever, llm)
        attributes: Initial attributes to set on the span

    Yields:
        The created span (or a no-op object if tracing unavailable)

    Example:
        >>> with create_span("weaviate-search", kind="retriever") as span:
        ...     results = await search(query)
        ...     span.set_attribute("result_count", len(results))
    """
    if not _check_otel():
        # Yield a no-op span-like object
        yield _NoOpSpan()
        return

    # Respect suppress_tracing() — evaluation code runs inside suppression
    # blocks but create_span() previously bypassed the check.
    try:
        from opentelemetry import context as _otel_ctx

        # Private but stable since opentelemetry-api 1.x; same pattern used in
        # evaluators/base.py:43 and metrics/base.py:192. Guarded by ImportError.
        from opentelemetry.context import _SUPPRESS_INSTRUMENTATION_KEY as _SUPPRESS_KEY

        if _otel_ctx.get_value(_SUPPRESS_KEY):
            yield _NoOpSpan()
            return
    except ImportError:
        pass

    # Separate setup from yield so post-yield exceptions propagate normally.
    # If setup is inside the same try/except as the yield, a post-yield exception
    # would be caught and the generator would try to yield again, causing:
    #   RuntimeError: generator didn't stop after throw()
    try:
        from opentelemetry import trace as otel_trace

        tracer = otel_trace.get_tracer("retrieval-agent")
    except Exception as exc:  # noqa: BLE001 - intentional safety
        logger.debug("Failed to get tracer for span %s: %s", name, exc)
        yield _NoOpSpan()
        return

    with tracer.start_as_current_span(name) as span:
        # Set OpenInference span kind if provided
        if kind:
            try:
                from openinference.semconv.trace import SpanAttributes

                span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, kind.upper())
            except ImportError:
                pass

        # Set initial attributes
        if attributes:
            for key, value in attributes.items():
                if value is not None:
                    span.set_attribute(key, value)

        yield span


class _NoOpSpan:
    """No-op span for when tracing is unavailable.

    Provides the same interface as an OpenTelemetry span but does nothing.
    This allows code to use span methods without checking availability.
    """

    def set_attribute(self, key: str, value: Any) -> None:
        """No-op set_attribute."""
        pass

    def set_attributes(self, attributes: dict[str, Any]) -> None:
        """No-op set_attributes."""
        pass

    def add_event(self, name: str, attributes: dict[str, Any] | None = None) -> None:
        """No-op add_event."""
        pass

    def set_status(self, status: Any) -> None:
        """No-op set_status."""
        pass

    def record_exception(self, exception: Exception) -> None:
        """No-op record_exception."""
        pass

    def is_recording(self) -> bool:
        """Always returns False for no-op span."""
        return False

    def get_span_context(self) -> None:
        """Returns None for no-op span."""
        return None


def get_current_span() -> Any:
    """Get the current active span.

    Returns:
        Current span or NoOpSpan if not available
    """
    if not _check_otel():
        return _NoOpSpan()

    try:
        from opentelemetry import trace as otel_trace

        span = otel_trace.get_current_span()
        if span and span.is_recording():
            return span
    except Exception:  # noqa: BLE001
        pass

    return _NoOpSpan()


def get_current_span_id() -> str | None:
    """Get the current span ID as a hex string.

    Useful for correlating logs with traces or adding annotations later.

    Returns:
        Span ID hex string or None if not available
    """
    span = get_current_span()
    if isinstance(span, _NoOpSpan):
        return None

    try:
        ctx = span.get_span_context()
        if ctx and ctx.is_valid:
            return format(ctx.span_id, "016x")
    except Exception:  # noqa: BLE001
        pass

    return None


def get_current_trace_id() -> str | None:
    """Get the current trace ID as a hex string.

    Useful for correlating logs with traces.

    Returns:
        Trace ID hex string or None if not available
    """
    span = get_current_span()
    if isinstance(span, _NoOpSpan):
        return None

    try:
        ctx = span.get_span_context()
        if ctx and ctx.is_valid:
            return format(ctx.trace_id, "032x")
    except Exception:  # noqa: BLE001
        pass

    return None
