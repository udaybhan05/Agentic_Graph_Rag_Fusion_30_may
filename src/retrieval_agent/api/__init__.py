"""FastAPI API layer for the retrieval agent."""

from .dependencies import (
    GeneratorDep,
    GraphDep,
    KBClientDep,
    SettingsDep,
    cleanup_resources,
    get_graph,
    get_kb_client,
    get_llm_generator,
    get_llm_health_cache,
    set_llm_health_cache,
)
from .models import QueryRequest, QueryResponse
from .router import router

__all__ = [
    # Router
    "router",
    # Models
    "QueryRequest",
    "QueryResponse",
    # Dependencies - singletons
    "get_kb_client",
    "get_graph",
    "get_llm_generator",
    "cleanup_resources",
    # Dependencies - LLM health cache
    "get_llm_health_cache",
    "set_llm_health_cache",
    # Typed dependencies for DI
    "SettingsDep",
    "KBClientDep",
    "GraphDep",
    "GeneratorDep",
]
