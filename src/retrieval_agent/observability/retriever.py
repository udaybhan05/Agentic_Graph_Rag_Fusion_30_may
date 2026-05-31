"""@retriever decorator for tracing search/retrieval tools.

Creates RETRIEVER spans with OpenInference document attributes.
Specialized for functions returning ``Result[list[RetrievalResult], str]``.

Usage::

    from retrieval_agent.observability import retriever

    @retriever(name="weaviate-hybrid-search", source="weaviate")
    async def weaviate_search(query: str, ...) -> Result[list[RetrievalResult], str]:
        ...
"""

from __future__ import annotations

import functools
import inspect
import json
import logging
from collections.abc import Callable
from typing import Any, TypeVar

F = TypeVar("F", bound=Callable[..., Any])

logger = logging.getLogger(__name__)


def _extract_param(fn: Callable[..., Any], param_name: str, args: tuple, kwargs: dict) -> Any:
    """Extract a parameter value from function arguments."""
    if param_name in kwargs:
        return kwargs[param_name]

    sig = inspect.signature(fn)
    params = list(sig.parameters.keys())
    if param_name in params:
        idx = params.index(param_name)
        if idx < len(args):
            return args[idx]

    return None


def _safe_param_value(value: Any) -> Any:
    """Convert parameter value to a JSON-safe format."""
    if isinstance(value, (str, int, float, bool, type(None))):
        return value
    if isinstance(value, (list, tuple)):
        return [_safe_param_value(v) for v in value[:10]]  # Limit list size
    if isinstance(value, dict):
        return {k: _safe_param_value(v) for k, v in list(value.items())[:10]}
    # For complex objects, just use the type name
    return f"<{type(value).__name__}>"


def retriever(
    name: str | None = None,
    *,
    source: str | None = None,
    query_param: str = "query",
) -> Callable[[F], F]:
    """Decorator to trace retrieval functions with document attributes.

    Creates a span with RETRIEVER kind and automatically:
    - Captures the query parameter as input
    - Adds tool.name, tool.description, tool.parameters
    - On success, unwraps Result and adds retrieval.documents
    - On failure, records the error

    Works with functions returning Result[list[RetrievalResult], str].

    Args:
        name: Span name (defaults to function name)
        source: Source identifier (e.g., "weaviate", "neo4j")
        query_param: Name of the query parameter to capture as input

    Example:
        >>> @retriever(name="weaviate-hybrid-search", source="weaviate")
        >>> async def weaviate_hybrid_search(
        ...     query: str,
        ...     client: KnowledgeBaseClient,
        ...     limit: int = 10,
        ... ) -> Result[list[RetrievalResult], str]:
        ...     # Pure business logic - no tracing code needed
        ...     result = await client.search_weaviate(query=query, limit=limit)
        ...     ...
        ...     return success(retrieval_results)
    """

    def decorator(fn: F) -> F:
        span_name = name or fn.__name__
        description = fn.__doc__.split("\n")[0] if fn.__doc__ else None

        @functools.wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            # Try to get OpenTelemetry tracer
            try:
                from opentelemetry import trace as otel_trace

                from ..core.types import Success

                tracer = otel_trace.get_tracer("retrieval-agent")
            except ImportError:
                # No tracing available, just call the function
                return await fn(*args, **kwargs)

            # Extract query from arguments
            query_value = _extract_param(fn, query_param, args, kwargs)

            # Build parameters dict for tracing
            sig = inspect.signature(fn)
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            params = {
                k: _safe_param_value(v)
                for k, v in bound.arguments.items()
                if k != "client" and not k.startswith("_")
            }

            # Create span with RETRIEVER kind
            with tracer.start_as_current_span(span_name) as span:
                try:
                    from openinference.semconv.trace import SpanAttributes

                    # Set span kind
                    span.set_attribute(SpanAttributes.OPENINFERENCE_SPAN_KIND, "RETRIEVER")

                    # Set tool attributes
                    span.set_attribute(SpanAttributes.TOOL_NAME, span_name)
                    if description:
                        span.set_attribute(SpanAttributes.TOOL_DESCRIPTION, description)
                    if params:
                        span.set_attribute(SpanAttributes.TOOL_PARAMETERS, json.dumps(params))

                    # Set input
                    if query_value:
                        span.set_attribute(SpanAttributes.INPUT_VALUE, str(query_value)[:500])

                    # Set source
                    if source:
                        span.set_attribute("retrieval.source", source)

                except ImportError:
                    pass

                # Call the actual function
                result = await fn(*args, **kwargs)

                # Process result - add document attributes on success
                try:
                    from openinference.instrumentation import Document, get_retriever_attributes
                    from openinference.semconv.trace import SpanAttributes

                    if isinstance(result, Success):
                        documents = [
                            Document(
                                id=r.id,
                                content=r.content[:1000] if r.content else "",
                                score=r.score,
                                metadata={
                                    **r.metadata,
                                    "source": r.source,
                                    "rerank_score": r.rerank_score,
                                }
                                if r.metadata
                                else {"source": r.source},
                            )
                            for r in result.value
                        ]
                        attrs = get_retriever_attributes(documents=documents)
                        span.set_attributes(attrs)

                        # Set output summary
                        span.set_attribute(
                            SpanAttributes.OUTPUT_VALUE,
                            f"Retrieved {len(result.value)} documents",
                        )
                    else:
                        # Failure case
                        span.set_attribute(SpanAttributes.OUTPUT_VALUE, f"Error: {result.error}")

                except (ImportError, AttributeError, TypeError) as e:
                    logger.debug("Failed to add retriever attributes: %s", e)

                return result

        # Handle sync functions too (though our search tools are async)
        if inspect.iscoroutinefunction(fn):
            return async_wrapper  # type: ignore[return-value]

        @functools.wraps(fn)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            # For sync functions, just call directly (no tracing for now)
            return fn(*args, **kwargs)

        return sync_wrapper  # type: ignore[return-value]

    return decorator
