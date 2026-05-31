"""Unit tests for perplexity_research tool factory."""

from unittest.mock import ANY, AsyncMock, patch

import pytest

from retrieval_agent.tools.definitions.web_search.perplexity_research import (
    create_perplexity_research_tool,
)


class TestCreatePerplexityResearchTool:
    def test_returns_none_without_api_key(self):
        with patch.dict("os.environ", {}, clear=True):
            tool = create_perplexity_research_tool(api_key=None)
        assert tool is None

    def test_returns_tool_with_api_key(self):
        tool = create_perplexity_research_tool(api_key="test-key")
        assert tool is not None
        assert tool.name == "perplexity_research"

    def test_tool_has_description(self):
        tool = create_perplexity_research_tool(api_key="test-key")
        assert "research" in tool.description.lower()

    @pytest.mark.asyncio
    async def test_tool_uses_deep_research_model_and_streaming(self):
        tool = create_perplexity_research_tool(api_key="test-key")
        mock_result = {
            "answer": "Comprehensive research report.",
            "citations": ["https://example.com/1", "https://example.com/2"],
            "search_results": [],
            "usage": {},
        }
        with patch(
            "retrieval_agent.tools.definitions.web_search._perplexity_client.get_perplexity_client"
        ) as mock_get:
            mock_client = AsyncMock()
            mock_client.complete_stream = AsyncMock(return_value=mock_result)
            mock_get.return_value = mock_client

            result = await tool.ainvoke({"query": "Compare AI regulation"})

        mock_client.complete_stream.assert_called_once_with(
            model="sonar-deep-research",
            query="Compare AI regulation",
            timeout=300.0,
            endpoint="/v1/sonar",
            search_type="pro",
            stream_mode="concise",
            on_reasoning_step=ANY,
        )
        assert "Comprehensive research report." in result
        assert "[1] https://example.com/1" in result
        assert "[2] https://example.com/2" in result
