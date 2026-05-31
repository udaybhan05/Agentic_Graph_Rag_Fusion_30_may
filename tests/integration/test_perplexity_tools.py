"""Integration tests for Perplexity Sonar tools.

These tests require a valid PERPLEXITY_API_KEY environment variable.
They are skipped automatically when the key is not set.
"""

import os

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("PERPLEXITY_API_KEY"),
    reason="PERPLEXITY_API_KEY not set — skipping Perplexity integration tests",
)


@pytest.fixture
def api_key():
    return os.environ["PERPLEXITY_API_KEY"]


class TestPerplexitySearchIntegration:
    @pytest.mark.asyncio
    async def test_returns_answer_with_citations(self, api_key):
        from retrieval_agent.tools.definitions.web_search.perplexity_search import (
            create_perplexity_search_tool,
        )

        tool = create_perplexity_search_tool(api_key=api_key)
        assert tool is not None

        result = await tool.ainvoke({"query": "What is the capital of France?"})
        assert isinstance(result, str)
        assert len(result) > 10
        assert "Paris" in result


class TestPerplexityAskIntegration:
    @pytest.mark.asyncio
    async def test_returns_comprehensive_answer(self, api_key):
        from retrieval_agent.tools.definitions.web_search.perplexity_ask import (
            create_perplexity_ask_tool,
        )

        tool = create_perplexity_ask_tool(api_key=api_key)
        assert tool is not None

        result = await tool.ainvoke({"query": "How does photosynthesis work?"})
        assert isinstance(result, str)
        assert len(result) > 50


class TestPerplexityResearchIntegration:
    @pytest.mark.asyncio
    @pytest.mark.timeout(180)
    async def test_returns_research_report(self, api_key):
        from retrieval_agent.tools.definitions.web_search.perplexity_research import (
            create_perplexity_research_tool,
        )

        tool = create_perplexity_research_tool(api_key=api_key)
        assert tool is not None

        result = await tool.ainvoke({"query": "What are the main approaches to AI safety?"})
        assert isinstance(result, str)
        assert len(result) > 100


class TestPerplexityReasonIntegration:
    @pytest.mark.asyncio
    async def test_returns_analytical_answer(self, api_key):
        from retrieval_agent.tools.definitions.web_search.perplexity_reason import (
            create_perplexity_reason_tool,
        )

        tool = create_perplexity_reason_tool(api_key=api_key)
        assert tool is not None

        result = await tool.ainvoke({"query": "Is renewable energy becoming cheaper than fossil fuels?"})
        assert isinstance(result, str)
        assert len(result) > 50


class TestGracefulDegradation:
    def test_no_key_returns_none(self):
        from unittest.mock import patch

        from retrieval_agent.tools.definitions.web_search.perplexity_search import (
            create_perplexity_search_tool,
        )

        with patch.dict("os.environ", {}, clear=True):
            tool = create_perplexity_search_tool(api_key=None)
        assert tool is None


class TestBothProvidersMissing:
    def test_no_crash_without_any_keys(self):
        """Verify system handles missing API keys for both providers gracefully."""
        from unittest.mock import patch

        from retrieval_agent.tools.definitions.web_search.perplexity_search import (
            create_perplexity_search_tool,
        )
        from retrieval_agent.tools.definitions.web_search.web_search import (
            create_web_search_tool,
        )

        with patch.dict("os.environ", {}, clear=True):
            perplexity = create_perplexity_search_tool()
            tavily = create_web_search_tool()

        assert perplexity is None
        assert tavily is None
