"""Phoenix observability module.

Provides comprehensive tracing for LangGraph agents using Phoenix + OpenInference.

Key Features:
- Auto-instrumentation: LangChain/LangGraph automatically traced
- Decorators: @chain, @tool, @llm, @agent for custom functions
- Context: with_trace_context for user/session/tags
- Privacy: TraceConfig for hiding sensitive data
- Annotations: Add human/LLM evaluations to spans

Quick Start:
    >>> from retrieval_agent.observability import (
    ...     register_tracing,
    ...     with_trace_context,
    ...     chain,
    ...     tool,
    ... )
    >>>
    >>> # Initialize at startup
    >>> register_tracing()
    >>>
    >>> # Wrap request handler
    >>> async def handle_query(request):
    ...     with with_trace_context(user_id=request.user_id, session_id=request.thread_id):
    ...         return await graph.ainvoke(state)
    >>>
    >>> # Add custom tracing
    >>> @chain(name="process-data")
    >>> async def process(data): ...
    >>>
    >>> @tool(name="fetch-kb")
    >>> async def fetch_kb(query): ...
"""

# Configuration
# Client lifecycle
# Semantic attribute helpers (native OpenInference)
from .attributes import (
    add_node_attributes,
    add_retrieval_documents,
    set_span_attributes,
)
from .client import (
    flush,
    get_span_exporter_metrics,
    get_trace_config,
    get_tracer,
    get_tracer_provider,
    is_available,
    register_tracing,
    shutdown,
)
from .config import ObservabilityConfig, get_config, is_enabled

# Decorators for custom functions
# Context managers
from .decorators import (
    agent,
    capture_span_context,
    chain,
    llm,
    node_output,
    suppress_tracing,
    tool,
    using_metadata_ctx,
    using_session,
    using_tags_ctx,
    using_user,
    with_trace_context,
)

# Metadata helpers
from .metadata import create_graph_config, create_metadata
from .retriever import retriever

# Span annotations (Phoenix client.spans.* API)
from .span_annotations import (
    add_annotation,
    add_evaluation,
    add_score,
    get_annotations,
    get_phoenix_client,
    log_evaluation,
)

# Manual span helpers
from .spans import (
    create_span,
    get_current_span,
    get_current_span_id,
    get_current_trace_id,
)

__all__ = [
    # Config
    "ObservabilityConfig",
    "get_config",
    "is_enabled",
    "is_available",
    # Client
    "register_tracing",
    "shutdown",
    "flush",
    "get_tracer",
    "get_tracer_provider",
    "get_trace_config",
    "get_span_exporter_metrics",
    # Decorators
    "chain",
    "tool",
    "llm",
    "agent",
    "retriever",
    "node_output",
    # Context managers
    "with_trace_context",
    "suppress_tracing",
    "capture_span_context",
    "using_session",
    "using_user",
    "using_metadata_ctx",
    "using_tags_ctx",
    # Span annotations
    "add_annotation",
    "add_evaluation",
    "add_score",
    "get_annotations",
    "get_phoenix_client",
    "log_evaluation",
    # Metadata
    "create_metadata",
    "create_graph_config",
    # Semantic attributes (native OpenInference)
    "add_retrieval_documents",
    "add_node_attributes",
    "set_span_attributes",
    # Manual spans
    "create_span",
    "get_current_span",
    "get_current_span_id",
    "get_current_trace_id",
]
