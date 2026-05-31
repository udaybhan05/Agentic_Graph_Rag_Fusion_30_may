"""LangGraph Runtime Context for dependency injection.

Uses LangGraph's native context_schema for typed dependency injection.

Key concepts:
- AppContext is passed via graph.ainvoke(..., context=AppContext(...))
- Nodes receive Runtime[AppContext] parameter with typed access
- No manual config extraction needed
- Thread-safe access to request-scoped resources

Usage in nodes:
    from langgraph.runtime import Runtime
    from .context import AppContext

    async def my_node(state: State, runtime: Runtime[AppContext]) -> dict:
        result = await runtime.context.kb_client.search(...)
        return {"result": result}
"""

from dataclasses import dataclass, field
from typing import Any

from ..core.http_client import KnowledgeBaseClient
from ..generation.llm import LLMGenerator


@dataclass(frozen=True, slots=True)
class AppContext:
    """
    Application context injected into LangGraph nodes via Runtime.

    Contains:
    - kb_client: HTTP client for knowledge base API
    - llm_generator: LLM generation service
    - user_id: Current user ID for tracing
    - department: User department for KB routing
    - role: User role for access control

    Example:
        context = AppContext(
            kb_client=get_kb_client(),
            llm_generator=get_llm_generator(),
            user_id="user-123",
            department="legal",
        )
        result = await graph.ainvoke(
            {"query": "..."},
            config={"configurable": {"thread_id": "conv-123"}},
            context=context,  # Native context injection
        )
    """

    kb_client: KnowledgeBaseClient
    llm_generator: LLMGenerator
    user_id: str = ""
    department: str = ""
    role: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
