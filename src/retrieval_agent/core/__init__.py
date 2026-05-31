"""Core infrastructure: configuration, types, and HTTP client."""

from .config import (
    Settings,
    get_enabled_domain_tools,
    get_fusion_config,
    get_generation_config,
    get_kb_config,
    get_retrieval_config,
    get_routing_config,
    get_settings,
)
from .http_client import KnowledgeBaseClient
from .types import (
    Failure,
    GenerationResult,
    Result,
    RetrievalResult,
    Success,
    failure,
    is_failure,
    is_success,
    success,
)

__all__ = [
    # Settings
    "Settings",
    "get_settings",
    "get_retrieval_config",
    "get_fusion_config",
    "get_generation_config",
    "get_kb_config",
    "get_routing_config",
    "get_enabled_domain_tools",
    # HTTP Client
    "KnowledgeBaseClient",
    # Result types
    "Result",
    "Success",
    "Failure",
    "success",
    "failure",
    "is_success",
    "is_failure",
    "RetrievalResult",
    "GenerationResult",
]
