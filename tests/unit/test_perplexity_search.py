"""Unit tests for perplexity_search tool factory."""

from unittest.mock import AsyncMock, patch

import pytest

from retrieval_agent.tools.definitions.web_search._perplexity_client import (
    format_perplexity_output,
)
from retrieval_agent.tools.definitions.web_search.perplexity_search import (
    create_perplexity_search_tool,
)


class TestCreatePerplexitySearchTool:
    def test_returns_none_without_api_key(self):
        with patch.dict("os.environ", {}, clear=True):
            tool = create_perplexity_search_tool(api_key=None)
        assert tool is None

    def test_returns_tool_with_api_key(self):
        tool = create_perplexity_search_tool(api_key="test-key")
        assert tool is not None
        assert tool.name == "perplexity_search"

    def test_returns_tool_from_env_var(self):
        with patch.dict("os.environ", {"PERPLEXITY_API_KEY": "env-key"}):
            tool = create_perplexity_search_tool()
        assert tool is not None
        assert tool.name == "perplexity_search"

    def test_tool_has_description(self):
        tool = create_perplexity_search_tool(api_key="test-key")
        assert "web search" in tool.description.lower()

    @pytest.mark.asyncio
    async def test_tool_invocation_success(self):
        tool = create_perplexity_search_tool(api_key="test-key")
        mock_result = {
            "answer": "The answer is 42.",
            "citations": ["https://example.com/1"],
            "search_results": [],
            "usage": {},
        }
        with patch(
            "retrieval_agent.tools.definitions.web_search._perplexity_client.get_perplexity_client"
        ) as mock_get:
            mock_client = AsyncMock()
            mock_client.complete_stream = AsyncMock(return_value=mock_result)
            mock_get.return_value = mock_client

            result = await tool.ainvoke({"query": "What is 42?"})

        assert "The answer is 42." in result
        assert "https://example.com/1" in result
        mock_client.complete_stream.assert_called_once_with(
            model="sonar",
            query="What is 42?",
            timeout=10.0,
            endpoint="/v1/sonar",
            search_type="pro",
            stream_mode="full",
            on_reasoning_step=None,
        )

    @pytest.mark.asyncio
    async def test_tool_invocation_error(self):
        tool = create_perplexity_search_tool(api_key="test-key")
        with patch(
            "retrieval_agent.tools.definitions.web_search._perplexity_client.get_perplexity_client"
        ) as mock_get:
            mock_client = AsyncMock()
            mock_client.complete_stream = AsyncMock(return_value="Rate limited by Perplexity API.")
            mock_get.return_value = mock_client

            result = await tool.ainvoke({"query": "test"})

        assert result == "Rate limited by Perplexity API."


class TestFormatOutput:
    def test_with_citations(self):
        result = {
            "answer": "Answer with [1] and [2].",
            "citations": ["https://a.com", "https://b.com"],
        }
        output = format_perplexity_output(result)
        assert "Answer with [1] and [2]." in output
        assert "[1] https://a.com" in output
        assert "[2] https://b.com" in output
        assert "Sources:" in output

    def test_without_citations(self):
        result = {"answer": "No sources found.", "citations": []}
        output = format_perplexity_output(result)
        assert output == "No sources found."
        assert "Sources:" not in output
