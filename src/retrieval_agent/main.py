"""Entry point for the retrieval agent.

This module provides the main query interface and example usage.
"""

import asyncio
from typing import Any

import structlog

from .core.http_client import KnowledgeBaseClient
from .core.logging import configure_logging_from_env
from .core.types import is_failure, is_success
from .graph.retrieval_graph import compile_retrieval_graph
from .graph.state import create_initial_state

# Configure on import
configure_logging_from_env()
logger = structlog.get_logger()


async def query(question: str) -> dict[str, Any]:
    """Execute a retrieval query and return the answer.

    Args:
        question: The user's question to answer

    Returns:
        Dict containing answer, sources, errors, etc.
    """
    logger.info("query_start", question=question[:50])

    initial_state = create_initial_state(question)

    graph = compile_retrieval_graph(use_memory=False)
    final_state = await graph.ainvoke(initial_state)

    # In the ReAct architecture the answer is the last AI message
    messages = final_state.get("messages", [])
    errors = final_state.get("errors", [])

    answer = ""
    for msg in reversed(messages):
        if hasattr(msg, "content") and getattr(msg, "type", None) == "ai":
            content = msg.content
            if isinstance(content, str) and content.strip():
                answer = content
                break

    result = {
        "answer": answer or ("Unable to generate answer. " + "; ".join(errors) if errors else ""),
        "sources": [],
        "tokens_used": 0,
        "latency_ms": 0,
        "errors": errors,
    }

    logger.info(
        "query_complete",
        has_answer=bool(answer),
        error_count=len(errors),
    )

    return result


async def health_check() -> dict[str, Any]:
    """Check connectivity to the knowledge base.

    Returns:
        Dict with health status information
    """
    from .core.config import get_enabled_domain_tools

    enabled = get_enabled_domain_tools()
    if not enabled:
        return {
            "status": "healthy",
            "knowledge_base": {"skipped": True, "reason": "No domain tools enabled"},
        }

    kb_url = next(iter(enabled.values())).base_url
    async with KnowledgeBaseClient(base_url=kb_url) as client:
        result = await client.health_check()

        if is_success(result):
            return {
                "status": "healthy",
                "knowledge_base": result.value,
            }
        if is_failure(result):
            return {
                "status": "unhealthy",
                "error": result.error,
            }
        return {"status": "unknown"}


async def main() -> None:
    """Example usage demonstrating the retrieval agent."""
    print("=" * 60)
    print("GRAPH-ENHANCED MODULAR RAG - Retrieval Agent")
    print("=" * 60)

    print("\n[1] Checking knowledge base health...")
    health = await health_check()

    if health["status"] != "healthy":
        print(f"Knowledge base not available: {health.get('error', 'Unknown error')}")
        print("\nMake sure the agentic-knowledge-base is running.")
        return

    print(f"Knowledge base healthy: {health.get('knowledge_base', {})}")

    print("\n[2] Running example query...")
    example_question = "What billing plans are available for consulting services?"
    print(f"Question: {example_question}")

    result = await query(example_question)

    print("\n" + "-" * 60)
    print("ANSWER:")
    print("-" * 60)
    print(result["answer"])

    if result["errors"]:
        print(f"\nErrors encountered: {result['errors']}")

    print("\nDone!")


def cli() -> None:
    """Sync wrapper for the console_scripts entry point."""
    asyncio.run(main())


if __name__ == "__main__":
    cli()
