"""Attach the request correlation_id to every OTEL span at creation.

Bridges the `correlation_id` ContextVar (populated by the FastAPI middleware
in ``server.py`` from the inbound ``X-Correlation-ID`` header) into
OpenTelemetry span attributes.

Why this matters:
    The same id that appears in structlog output and in
    ``scripts/trace_correlation.sh`` then becomes a first-class Phoenix
    filter attribute, so logs ↔ traces are linkable with one query.

Coverage:
    Because we implement this as a ``SpanProcessor.on_start`` hook, every
    span picks up the attribute — including auto-instrumented LangChain /
    LiteLLM / HTTPX spans we never touch directly.

Register via ``TracerProvider.add_span_processor(...)`` before the exporter
processor so enrichment is complete before the span is queued for export.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from opentelemetry.sdk.trace import SpanProcessor

from ..core.correlation import get_correlation_id

if TYPE_CHECKING:
    from opentelemetry.context import Context
    from opentelemetry.sdk.trace import ReadableSpan, Span

CORRELATION_SPAN_ATTRIBUTE = "correlation_id"

# Sentinel returned by ``get_correlation_id()`` when nothing has been bound
# (e.g. background tasks, startup code paths). We skip writing this value so
# traces are not polluted with meaningless placeholders.
_UNBOUND_SENTINEL = "unknown"


class CorrelationIdSpanProcessor(SpanProcessor):
    """SpanProcessor that stamps each new span with the current correlation_id.

    The processor is intentionally minimal: all work happens inside
    ``on_start`` and is a ContextVar read + a single ``set_attribute`` call,
    so overhead per span is O(1) and allocation-free on the hot path.
    """

    def on_start(
        self,
        span: Span,
        parent_context: Context | None = None,  # noqa: ARG002 - required by interface
    ) -> None:
        """Attach correlation_id if one is bound for the current async task."""
        try:
            cid = get_correlation_id()
        except Exception:  # noqa: BLE001 - instrumentation must never raise
            return

        if not cid or cid == _UNBOUND_SENTINEL:
            return

        # ``is_recording()`` guards against sampled-out spans where
        # ``set_attribute`` is a no-op anyway, but skipping saves the call.
        if not span.is_recording():
            return

        try:
            span.set_attribute(CORRELATION_SPAN_ATTRIBUTE, cid)
        except Exception:  # noqa: BLE001 - never break instrumented code
            return

    def on_end(self, span: ReadableSpan) -> None:  # noqa: ARG002 - interface
        """No-op: enrichment happens at span start."""
        return None

    def shutdown(self) -> None:
        """No-op: processor owns no resources."""
        return None

    def force_flush(
        self,
        timeout_millis: int = 30000,  # noqa: ARG002 - required by interface
    ) -> bool:
        """No-op: no buffered work to flush."""
        return True
