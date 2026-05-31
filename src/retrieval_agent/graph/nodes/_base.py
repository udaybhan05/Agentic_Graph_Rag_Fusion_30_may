"""Shared utilities for graph nodes.

With native context_schema, nodes receive Runtime[AppContext] directly.
This module provides a fallback singleton for scripts/testing.

Usage in nodes:
    from langgraph.runtime import Runtime
    from ..context import AppContext

    async def my_node(state: State, runtime: Runtime[AppContext]) -> dict:
        result = await runtime.context.llm_generator.generate_structured(...)
        return {"result": result}
"""

import structlog

from ...generation.llm import LLMGenerator

logger = structlog.get_logger()


# Module-level singleton for fallback (scripts, testing)
_generator: LLMGenerator | None = None


def get_generator() -> LLMGenerator:
    """Get generator singleton (for scripts/testing fallback only)."""
    global _generator
    if _generator is None:
        _generator = LLMGenerator()
    return _generator


def reset_for_testing() -> None:
    """Reset module state for testing."""
    global _generator
    _generator = None
