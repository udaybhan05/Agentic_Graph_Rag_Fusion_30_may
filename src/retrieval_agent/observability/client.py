"""Phoenix/OpenTelemetry tracing client management.

This module handles:
- TracerProvider initialization with Phoenix OTEL configuration
- LangChain/LangGraph auto-instrumentation (graph nodes, chains, tools)
- LiteLLM auto-instrumentation (token counts, costs)
- HTTPX auto-instrumentation (KB API calls)
- OITracer for custom function decorators
- TraceConfig for privacy controls
- Lifecycle management (flush, shutdown)

Auto-instrumentation:
- LangChainInstrumentor: Graph nodes, chains, agent steps
- LiteLLMInstrumentor: Token counts, costs, model metadata
- HTTPXClientInstrumentor: Outbound HTTP calls to knowledge-base
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .config import get_config, is_enabled

if TYPE_CHECKING:
    from openinference.instrumentation import OITracer, TraceConfig
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SpanExporter

logger = logging.getLogger(__name__)


# Span names to filter out (noisy ASGI lifecycle spans).
# Exact matches handle the raw OTEL ASGI span names.
_FILTERED_SPAN_EXACT = frozenset({"http send", "http receive", "http.send", "http.receive"})
# Suffix matches handle composite spans like "GET /api/v1/query http send".
# The leading space prevents false positives on user-defined spans.
_FILTERED_SPAN_SUFFIXES = frozenset({" http send", " http receive", " http.send", " http.receive"})
# HTTPX client spans: outbound HTTP calls (e.g., "POST http://localhost:8000/...").
# These are child spans of tool spans and add noise without extra debugging value.
_FILTERED_SPAN_HTTP_PREFIXES = frozenset(
    {
        "get http",
        "post http",
        "put http",
        "patch http",
        "delete http",
        "head http",
        "get https",
        "post https",
        "put https",
        "patch https",
        "delete https",
        "head https",
    }
)
# Bare HTTP method spans from HTTPX client instrumentor.
# _get_default_span_name() returns only the method (e.g. "GET").
# FastAPI server spans always include the route (e.g. "POST /copilot")
# so bare methods are safe to filter unconditionally.
_FILTERED_SPAN_BARE_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head"})
# HTTP methods that are always noise regardless of context.
# OPTIONS = CORS preflight, PROPFIND = WebDAV probe.
_FILTERED_SPAN_NOISE_METHODS = frozenset({"options", "propfind"})


def _should_filter_span(span_name: str) -> bool:
    """Check if a span should be filtered based on its name."""
    name = span_name.lower()
    if name in _FILTERED_SPAN_EXACT:
        return True
    if any(name.endswith(s) for s in _FILTERED_SPAN_SUFFIXES):
        return True
    if any(name.startswith(p) for p in _FILTERED_SPAN_HTTP_PREFIXES):
        return True
    # Bare HTTP methods from HTTPX client instrumentor
    if name in _FILTERED_SPAN_BARE_HTTP_METHODS:
        return True
    # OPTIONS/PROPFIND: filter both bare ("options") and route-prefixed ("OPTIONS /path")
    if name.split(" ", 1)[0] in _FILTERED_SPAN_NOISE_METHODS:
        return True
    return False


class _FilteringSpanExporter:
    """SpanExporter wrapper that filters out noisy ASGI lifecycle spans.

    Wraps an existing exporter and drops spans matching filter patterns
    before forwarding to the underlying exporter.

    Implements the SpanExporter protocol for type compatibility.
    """

    def __init__(self, wrapped: SpanExporter) -> None:  # type: ignore[name-defined]
        self._wrapped = wrapped

    def export(self, spans):  # type: ignore[no-untyped-def]
        """Filter spans and export the rest."""
        from opentelemetry.sdk.trace.export import SpanExportResult

        filtered = [s for s in spans if not _should_filter_span(s.name)]
        if filtered:
            return self._wrapped.export(filtered)
        # Return success if all spans were filtered
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        """Shutdown the wrapped exporter."""
        self._wrapped.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Flush the wrapped exporter."""
        return self._wrapped.force_flush(timeout_millis)


@dataclass
class _TracingState:
    """Container for module-level tracing state (avoids global statements)."""

    tracer_provider: TracerProvider | None = field(default=None)
    oi_tracer: OITracer | None = field(default=None)
    trace_config: TraceConfig | None = field(default=None)
    is_initialized: bool = field(default=False)


# Single state instance
_state = _TracingState()


def is_available() -> bool:
    """Check if Phoenix/OpenInference packages are installed."""
    try:
        __import__("openinference.instrumentation")
        __import__("opentelemetry.sdk.trace")
        __import__("opentelemetry.exporter.otlp.proto.http.trace_exporter")
        return True
    except ImportError:
        return False


def _is_phoenix_reachable(endpoint: str, timeout: float = 2.0) -> bool:
    """Check if Phoenix server is reachable (quick health check).

    Args:
        endpoint: Phoenix OTEL endpoint (e.g., http://localhost:6006/v1/traces)
        timeout: Connection timeout in seconds

    Returns:
        True if server responds, False otherwise
    """
    import socket
    from urllib.parse import urlparse

    try:
        parsed = urlparse(endpoint)
        host = parsed.hostname or "localhost"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)

        # Try connecting using getaddrinfo (supports both IPv4 and IPv6)
        for family, socktype, proto, _, sockaddr in socket.getaddrinfo(
            host, port, socket.AF_UNSPEC, socket.SOCK_STREAM
        ):
            try:
                sock = socket.socket(family, socktype, proto)
                sock.settimeout(timeout)
                result = sock.connect_ex(sockaddr)
                sock.close()
                if result == 0:
                    return True
            except OSError:
                continue
        return False
    except (OSError, ValueError):
        return False


def get_tracer() -> OITracer | None:
    """Get the OITracer singleton for custom decorators.

    Returns:
        OITracer instance or None if not initialized/available

    Usage:
        >>> tracer = get_tracer()
        >>> if tracer:
        ...     @tracer.chain(name="my-chain")
        ...     def process(data): ...
    """
    return _state.oi_tracer


def get_trace_config() -> TraceConfig | None:
    """Get the TraceConfig singleton for privacy controls.

    Returns:
        TraceConfig instance or None if not initialized
    """
    return _state.trace_config


def get_tracer_provider() -> TracerProvider | None:
    """Get the TracerProvider singleton.

    Returns:
        TracerProvider instance or None if not initialized
    """
    return _state.tracer_provider


def register_tracing(
    *,
    project_name: str | None = None,
    hide_inputs: bool = False,
    hide_outputs: bool = False,
    hide_input_messages: bool = False,
    hide_output_messages: bool = False,
    hide_input_images: bool = False,
    hide_input_text: bool = False,
    base64_image_max_length: int = 32000,
) -> None:
    """Initialize Phoenix OTEL tracing and LangChain auto-instrumentation.

    Should be called once at application startup (e.g., in FastAPI lifespan).

    Privacy Controls (via TraceConfig):
        hide_inputs: Mask all input data (for PII protection)
        hide_outputs: Mask all output data
        hide_input_messages: Mask message content specifically
        hide_output_messages: Mask response messages
        hide_input_images: Mask base64 images in inputs
        hide_input_text: Mask text in tool inputs
        base64_image_max_length: Truncate large base64 images

    Example:
        >>> # Basic initialization
        >>> register_tracing()
        >>>
        >>> # With PII protection
        >>> register_tracing(hide_inputs=True, hide_outputs=True)
    """
    if _state.is_initialized:
        logger.debug("Phoenix tracing already initialized")
        return

    if not is_enabled():
        logger.info("Phoenix observability disabled by configuration")
        _state.is_initialized = True
        return

    if not is_available():
        logger.warning("Phoenix packages not installed - tracing disabled")
        _state.is_initialized = True
        return

    try:
        from openinference.instrumentation import OITracer, TraceConfig
        from openinference.instrumentation.langchain import LangChainInstrumentor
        from opentelemetry import trace as otel_trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider as SDKTracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

        config = get_config()

        # Check if Phoenix server is reachable before initializing
        endpoint = config.endpoint if config else "http://localhost:6006/v1/traces"
        if not _is_phoenix_reachable(endpoint):
            logger.warning(
                "Phoenix server not reachable at %s - tracing disabled. "
                "Run Phoenix or set observability.enabled=false to silence this warning.",
                endpoint,
            )
            _state.is_initialized = True
            return

        # Create TraceConfig for privacy controls
        _state.trace_config = TraceConfig(
            hide_inputs=hide_inputs,
            hide_outputs=hide_outputs,
            hide_input_messages=hide_input_messages,
            hide_output_messages=hide_output_messages,
            hide_input_images=hide_input_images,
            hide_input_text=hide_input_text,
            base64_image_max_length=base64_image_max_length,
        )

        # Create TracerProvider with filtering exporter
        # This filters out noisy ASGI lifecycle spans (http send/receive)
        effective_project_name = project_name or (
            config.project_name if config else "retrieval-agent"
        )
        resource = Resource.create({"openinference.project.name": effective_project_name})

        # Create OTLP exporter pointing to Phoenix
        base_exporter = OTLPSpanExporter(endpoint=endpoint)

        # Wrap with filtering exporter to drop noisy spans
        filtering_exporter = _FilteringSpanExporter(base_exporter)

        # Use BatchSpanProcessor for production efficiency
        use_batch = config.batch if config else True
        if use_batch:
            processor = BatchSpanProcessor(filtering_exporter)  # type: ignore[arg-type]
        else:
            processor = SimpleSpanProcessor(filtering_exporter)  # type: ignore[arg-type]

        # Create and set TracerProvider
        _state.tracer_provider = SDKTracerProvider(resource=resource)
        # Enrichment processor first: stamps correlation_id on every span at
        # start, so auto-instrumented LangChain/LiteLLM/HTTPX spans become
        # searchable in Phoenix by the same id that appears in structlog output
        # and in scripts/trace_correlation.sh.
        # Inline import: the processor transitively imports
        # ``opentelemetry.sdk.trace``; the rest of this file keeps OTEL imports
        # inside register_tracing() so module load stays lightweight when
        # observability is disabled. Preserving that contract here.
        from .correlation_processor import CorrelationIdSpanProcessor

        _state.tracer_provider.add_span_processor(CorrelationIdSpanProcessor())
        _state.tracer_provider.add_span_processor(processor)
        otel_trace.set_tracer_provider(_state.tracer_provider)

        # Create OITracer for custom decorators
        # OITracer wraps a standard OpenTelemetry Tracer with OpenInference spans
        _state.oi_tracer = OITracer(
            wrapped=_state.tracer_provider.get_tracer("retrieval-agent"),
            config=_state.trace_config,
        )

        # Auto-instrument LangChain/LangGraph
        # This patches LangChain to automatically trace:
        # - LLM calls (ChatOpenAI, ChatVertexAI, etc.)
        # - Chain executions
        # - Tool invocations
        # - Agent reasoning steps
        LangChainInstrumentor().instrument(tracer_provider=_state.tracer_provider)

        # Auto-instrument LiteLLM for token/cost tracking
        # This captures token counts and costs from all LiteLLM calls
        try:
            from openinference.instrumentation.litellm import LiteLLMInstrumentor

            LiteLLMInstrumentor().instrument(tracer_provider=_state.tracer_provider)
            logger.info("LiteLLM instrumentation enabled - token/cost tracking active")
        except ImportError:
            logger.debug("LiteLLM instrumentor not available - token tracking disabled")

        # Auto-instrument HTTPX for KB HTTP call tracing
        # This captures outbound HTTP calls to knowledge-base API
        # Exclude noisy internal endpoints (health checks, metadata refresh)
        # so only actual retrieval calls appear in Phoenix traces.
        try:
            import os

            from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

            _httpx_exclude_key = "OTEL_PYTHON_HTTPX_EXCLUDED_URLS"
            if not os.environ.get(_httpx_exclude_key):
                os.environ[_httpx_exclude_key] = (
                    "health,healthz,healthcheck,"
                    "/api/v1/schema,/api/v1/documents/categories,"
                    "/api/glass-box/tools,/api/glass-box/threads"
                )

            HTTPXClientInstrumentor().instrument(tracer_provider=_state.tracer_provider)
            logger.info("HTTPX instrumentation enabled - KB calls will be traced")
        except ImportError:
            logger.debug("HTTPX instrumentor not available - KB call tracing disabled")

        _state.is_initialized = True
        logger.info(
            "Phoenix tracing initialized: endpoint=%s, project=%s",
            config.endpoint if config else "default",
            effective_project_name,
        )

    except (ImportError, RuntimeError, ValueError, TypeError) as exc:
        logger.warning("Failed to initialize Phoenix tracing: %s", exc)
        _state.is_initialized = True


def flush() -> None:
    """Flush pending spans to Phoenix.

    Call before shutdown or when you need immediate span export.
    """
    if _state.tracer_provider is None:
        return

    try:
        _state.tracer_provider.force_flush()
        logger.debug("Phoenix spans flushed")
    except (RuntimeError, OSError) as exc:
        logger.warning("Failed to flush Phoenix spans: %s", exc)


def shutdown() -> None:
    """Shutdown the tracer provider.

    Call during application shutdown to ensure all spans are exported.
    """
    if _state.tracer_provider is None:
        return

    try:
        _state.tracer_provider.force_flush()
        _state.tracer_provider.shutdown()
        logger.info("Phoenix tracing shut down")
    except (RuntimeError, OSError) as exc:
        logger.warning("Failed to shutdown Phoenix tracing: %s", exc)
    finally:
        _state.tracer_provider = None
        _state.oi_tracer = None
        _state.is_initialized = False


def get_span_exporter_metrics() -> dict[str, Any]:
    """Get metrics from the span exporter (for debugging).

    Returns:
        Dict with export statistics if available
    """
    if _state.tracer_provider is None:
        return {"status": "not_initialized"}

    # Try to get exporter stats (accessing internal attributes may fail)
    processors = getattr(_state.tracer_provider, "_active_span_processor", None)
    if processors:
        return {"status": "active", "processor_type": type(processors).__name__}

    return {"status": "active"}
