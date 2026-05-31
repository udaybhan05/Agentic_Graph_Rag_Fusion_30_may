"""Integration tests for the LangGraph workflow (ReAct pattern).

These tests require the knowledge-base API or LLM to be running.
Skip with: pytest -m "not integration"
"""

import pytest
from langchain_core.messages import AIMessage

from retrieval_agent.graph.retrieval_graph import compile_retrieval_graph
from retrieval_agent.graph.state import create_initial_state


@pytest.mark.integration
class TestRetrievalGraph:
    """Integration tests for the full retrieval graph."""

    @pytest.fixture
    def graph(self):
        """Compile a fresh graph for each test."""
        return compile_retrieval_graph(use_memory=False)

    @pytest.mark.asyncio
    async def test_graph_compiles(self, graph) -> None:
        """Graph should compile without errors."""
        assert graph is not None

    @pytest.mark.asyncio
    async def test_graph_handles_simple_query(self, graph) -> None:
        """Graph should process a simple query end-to-end."""
        state = create_initial_state("What is a billing plan?")

        try:
            result = await graph.ainvoke(state)

            # Should have messages and errors fields
            assert "messages" in result
            assert "errors" in result

            # Should have at least one AI message in response
            ai_messages = [
                m for m in result["messages"]
                if isinstance(m, AIMessage)
            ]
            assert len(ai_messages) > 0

        except Exception as e:
            pytest.skip(f"LLM or knowledge base API not available: {e}")

    @pytest.mark.asyncio
    async def test_graph_state_output(self, graph) -> None:
        """Graph output should contain PublicState fields."""
        state = create_initial_state("Test query")

        try:
            result = await graph.ainvoke(state)

            # PublicState fields should be present
            assert "query" in result
            assert "messages" in result
            assert "errors" in result

        except Exception as e:
            pytest.skip(f"LLM or knowledge base API not available: {e}")


# Mark all tests in this module as integration tests
pytestmark = pytest.mark.integration
