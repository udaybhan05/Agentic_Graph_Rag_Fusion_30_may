"""FastAPI dependencies for the retrieval agent API.

Provides singleton instances and dependency injection for:
- HTTP client for knowledge base communication
- LangGraph compiled workflow
- LLM generator

Context singletons are re-exported from context/dependencies.py.
"""

import threading
from typing import Annotated, Any

from fastapi import Depends

from ..context import (
    get_history_formatter,
    get_result_manager,
    get_turn_tracker,
    reset_context_singletons,
)

__all__ = [
    # Core singletons
    "get_kb_client",
    "get_graph",
    "get_llm_generator",
    # Context singletons (re-exported)
    "get_history_formatter",
    "get_result_manager",
    "get_turn_tracker",
    "reset_context_singletons",
    # Health cache
    "get_kb_health_cache",
    "set_kb_health_cache",
    "get_llm_health_cache",
    "set_llm_health_cache",
    # Lifecycle
    "cleanup_resources",
    "reset_container",
    # Type aliases
    "SettingsDep",
    "KBClientDep",
    "GraphDep",
    "GeneratorDep",
]
from ..core.config import Settings, get_settings
from ..core.http_client import KnowledgeBaseClient
from ..generation.llm import LLMGenerator
from ..graph.checkpointer import get_checkpointer
from ..graph.retrieval_graph import CompiledGraph, compile_retrieval_graph
from ..graph.store import get_store


class _Container:
    """Singleton container for app-scoped resources."""

    # Core infrastructure
    client: KnowledgeBaseClient | None = None
    graph: CompiledGraph | None = None
    generator: LLMGenerator | None = None

    # Health check caches
    kb_health_result: dict[str, Any] | None = None
    kb_health_expires_at: float = 0.0
    llm_health_result: dict[str, Any] | None = None
    llm_health_expires_at: float = 0.0


# Module-level container instance (thread-safe via _container_lock)
_container = _Container()
_container_lock = threading.Lock()


def get_kb_client() -> KnowledgeBaseClient:
    """Get or create HTTP client singleton (thread-safe).

    Uses the first enabled data source's URL as the default KB URL.
    Domain tools create their own clients with specific URLs.
    """
    if _container.client is not None:
        return _container.client
    with _container_lock:
        if _container.client is None:  # double-check after acquiring lock
            from ..core.config import get_enabled_domain_tools

            enabled = get_enabled_domain_tools()
            if enabled:
                first_url = next(iter(enabled.values())).base_url
            else:
                first_url = "http://localhost:8000"
            _container.client = KnowledgeBaseClient(base_url=first_url)
    return _container.client


_graph_lock = threading.Lock()
_generator_lock = threading.Lock()


def get_graph() -> CompiledGraph:
    """Get compiled LangGraph with conversation memory."""
    if _container.graph is None:
        with _graph_lock:
            if _container.graph is None:
                checkpointer = get_checkpointer()
                graph_cfg = get_settings().graph.cross_session_memory
                store = get_store() if graph_cfg.enabled else None
                _container.graph = compile_retrieval_graph(
                    checkpointer=checkpointer,
                    store=store,
                )
    graph = _container.graph
    assert graph is not None
    return graph


def get_llm_generator() -> LLMGenerator:
    """Get or create LLM generator singleton."""
    if _container.generator is None:
        with _generator_lock:
            if _container.generator is None:
                _container.generator = LLMGenerator()
    return _container.generator


def get_kb_health_cache() -> tuple[dict[str, Any] | None, float]:
    """Get cached KB health result and expiry time."""
    return _container.kb_health_result, _container.kb_health_expires_at


def set_kb_health_cache(result: dict[str, Any], expires_at: float) -> None:
    """Cache KB health check result."""
    _container.kb_health_result = result
    _container.kb_health_expires_at = expires_at


def get_llm_health_cache() -> tuple[dict[str, Any] | None, float]:
    """Get cached LLM health result and expiry time."""
    return _container.llm_health_result, _container.llm_health_expires_at


def set_llm_health_cache(result: dict[str, Any], expires_at: float) -> None:
    """Cache LLM health check result."""
    _container.llm_health_result = result
    _container.llm_health_expires_at = expires_at


# Type aliases for dependency injection
SettingsDep = Annotated[Settings, Depends(get_settings)]
KBClientDep = Annotated[KnowledgeBaseClient, Depends(get_kb_client)]
GraphDep = Annotated[Any, Depends(get_graph)]
GeneratorDep = Annotated[LLMGenerator, Depends(get_llm_generator)]


async def cleanup_resources() -> None:
    """Cleanup all resources. Called during app shutdown."""
    if _container.client is not None:
        await _container.client.close()
        _container.client = None
    _container.graph = None
    _container.generator = None
    _container.kb_health_result = None
    _container.kb_health_expires_at = 0.0
    _container.llm_health_result = None
    _container.llm_health_expires_at = 0.0

    from ..core.instance_metadata import reset_metadata_store

    reset_metadata_store()

    # Context singletons are in context/dependencies.py
    reset_context_singletons()


def reset_container() -> None:
    """Reset all cached instances. Useful for testing."""
    _container.client = None
    _container.graph = None
    _container.generator = None
    _container.kb_health_result = None
    _container.kb_health_expires_at = 0.0
    _container.llm_health_result = None
    _container.llm_health_expires_at = 0.0

    from ..core.instance_metadata import reset_metadata_store

    reset_metadata_store()

    # Context singletons are in context/dependencies.py
    reset_context_singletons()
