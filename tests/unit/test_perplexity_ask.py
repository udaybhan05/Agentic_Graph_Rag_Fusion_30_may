"""Unit tests for perplexity_ask tool factory."""

from unittest.mock import AsyncMock, patch

import pytest

from retrieval_agent.tools.definitions.web_search.perplexity_ask import (
    create_perplexity_ask_tool,
)


class TestCreatePerplexityAskTool:
    def test_returns_none_without_api_key(self):
        with patch.dict("os.environ", {}, clear=True):
            tool = create_perplexity_ask_tool(api_key=None)
        assert tool is None

    def test_returns_tool_with_api_key(self):
        tool = create_perplexity_ask_tool(api_key="test-key")
        assert tool is not None
        assert tool.name == "perplexity_ask"

    def test_tool_has_description(self):
        tool = create_perplexity_ask_tool(api_key="test-key")
        assert "Q&A" in tool.description or "comprehensive" in tool.description.lower()

    @pytest.mark.asyncio
    async def test_tool_uses_sonar_pro_model(self):
        tool = create_perplexity_ask_tool(api_key="test-key")
        mock_result = {
            "answer": "Detailed explanation.",
            "citations": ["https://example.com"],
            "search_results": [],
            "usage": {},
        }
        with patch(
            "retrieval_agent.tools.definitions.web_search._perplexity_client.get_perplexity_client"
        ) as mock_get:
            mock_client = AsyncMock()
            mock_client.complete_stream = AsyncMock(return_value=mock_result)
            mock_get.return_value = mock_client

            await tool.ainvoke({"query": "Explain X"})

        mock_client.complete_stream.assert_called_once_with(
            model="sonar-pro",
            query="Explain X",
            timeout=30.0,
            endpoint="/v1/sonar",
            search_type="pro",
            stream_mode="full",
            on_reasoning_step=None,
        )
