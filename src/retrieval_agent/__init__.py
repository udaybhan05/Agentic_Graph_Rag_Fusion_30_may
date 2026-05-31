"""
Graph-Enhanced Modular RAG with LangGraph.

This package provides an agentic retrieval system that:
- Queries Weaviate for vector/hybrid search
- Queries Neo4j for graph-based retrieval
- Fuses results using Reciprocal Rank Fusion
- Generates answers using LiteLLM (supports 100+ LLMs)
"""

from importlib.metadata import version as _pkg_version

try:
    __version__ = _pkg_version("retrieval-agent")
except Exception:
    __version__ = "0.0.0-dev"
