"""LangGraph workflow definitions for retrieval orchestration (ReAct pattern).

Core exports:
- RetrievalState: State schema for the graph
- create_retrieval_graph: Build the graph structure
- compile_retrieval_graph: Compile with checkpointer
- CompiledGraph: Protocol type for compiled graphs

Runtime context:
- AppContext: Typed context for dependency injection (native context_schema)
"""

from .context import AppContext
from .retrieval_graph import (
    LLM_RETRY_POLICY,
    RETRIEVAL_RETRY_POLICY,
    CompiledGraph,
    compile_retrieval_graph,
    create_retrieval_graph,
)
from .state import RetrievalState, create_initial_state, format_history_for_prompt

__all__ = [
    # State
    "RetrievalState",
    "create_initial_state",
    "format_history_for_prompt",
    # Graph construction
    "create_retrieval_graph",
    "compile_retrieval_graph",
    "CompiledGraph",
    # Runtime context
    "AppContext",
    # Policies
    "RETRIEVAL_RETRY_POLICY",
    "LLM_RETRY_POLICY",
]
