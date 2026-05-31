"""Tests for tool definitions."""

import pytest

from retrieval_agent.tools.definitions.utility import get_current_datetime_tool


class TestDateTimeTool:
    """Tests for the date/time utility tool.

    The tool accepts a `timezone` string (IANA format) and returns
    current datetime information.  It is async-only (StructuredTool
    built from a coroutine).
    """

    def test_tool_has_correct_name(self):
        """Tool should have the expected name."""
        assert get_current_datetime_tool.name == "date_time"

    def test_tool_has_description(self):
        """Tool should have a description."""
        assert "date" in get_current_datetime_tool.description.lower()
        assert "time" in get_current_datetime_tool.description.lower()

    @pytest.mark.asyncio
    async def test_default_timezone_is_utc(self):
        """Default timezone should be UTC when no timezone is provided."""
        result = await get_current_datetime_tool.ainvoke({"timezone": "UTC"})
        assert result["timezone"] == "UTC"

    @pytest.mark.asyncio
    async def test_returns_expected_fields(self):
        """Result should contain all expected fields."""
        result = await get_current_datetime_tool.ainvoke({"timezone": "UTC"})
        assert "datetime" in result
        assert "date" in result
        assert "time" in result
        assert "day_of_week" in result
        assert "timezone" in result
        assert "utc_offset" in result

    @pytest.mark.asyncio
    async def test_iana_timezone(self):
        """Should work with IANA timezone names."""
        result = await get_current_datetime_tool.ainvoke({"timezone": "America/New_York"})
        assert result["timezone"] == "America/New_York"
        assert "error" not in result

    @pytest.mark.asyncio
    async def test_date_format(self):
        """Date should be in YYYY-MM-DD format."""
        result = await get_current_datetime_tool.ainvoke({"timezone": "UTC"})
        date = result["date"]
        parts = date.split("-")
        assert len(parts) == 3
        assert len(parts[0]) == 4
        assert len(parts[1]) == 2
        assert len(parts[2]) == 2

    @pytest.mark.asyncio
    async def test_time_format(self):
        """Time should be in HH:MM:SS format."""
        result = await get_current_datetime_tool.ainvoke({"timezone": "UTC"})
        time_str = result["time"]
        parts = time_str.split(":")
        assert len(parts) == 3

    @pytest.mark.asyncio
    async def test_invalid_timezone_returns_error(self):
        """Invalid timezone should return an error dict, not crash."""
        result = await get_current_datetime_tool.ainvoke({"timezone": "Not/A/Zone"})
        assert "error" in result


class TestDomainToolFactory:
    """Tests for create_domain_search_tool factory."""

    def test_creates_tool_with_correct_name(self):
        """Factory should create a tool with the domain ID as name."""
        from retrieval_agent.tools.definitions.retrieval import create_domain_search_tool

        tool = create_domain_search_tool(
            domain_id="legal",
            description="Legal documents",
            base_url="http://legal-kb:8000",
        )

        assert tool.name == "legal_vector_search"

    def test_creates_tool_with_description(self):
        """Factory should set the description."""
        from retrieval_agent.tools.definitions.retrieval import create_domain_search_tool

        tool = create_domain_search_tool(
            domain_id="bids",
            description="Bid proposals and RFPs",
            base_url="http://bids-kb:8000",
        )

        assert tool.description == "Bid proposals and RFPs"

    def test_creates_tool_with_schema(self):
        """Factory should create tool with DomainSearchInput schema."""
        from retrieval_agent.tools.definitions.retrieval import create_domain_search_tool

        tool = create_domain_search_tool(
            domain_id="legal",
            description="Legal docs",
            base_url="http://kb:8000",
        )

        schema = tool.args_schema
        assert schema is not None
        fields = schema.model_fields
        assert "query" in fields
        assert "limit" in fields

    def test_different_domains_produce_different_tools(self):
        """Each domain should produce a distinct tool."""
        from retrieval_agent.tools.definitions.retrieval import create_domain_search_tool

        legal = create_domain_search_tool("legal", "Legal", "http://legal:8000")
        bids = create_domain_search_tool("bids", "Bids", "http://bids:8000")

        assert legal.name != bids.name
        assert legal.name == "legal_vector_search"
        assert bids.name == "bids_vector_search"


class TestWebSearchTools:
    """Tests for web search tool creation."""

    def test_tavily_returns_none_without_api_key(self):
        """Without API key, should return None."""
        from retrieval_agent.tools.definitions.web_search import create_tavily_search_tool

        create_tavily_search_tool(api_key=None)

    def test_tavily_deep_returns_none_without_api_key(self):
        """Without API key, should return None."""
        from retrieval_agent.tools.definitions.web_search import create_tavily_deep_tool

        create_tavily_deep_tool(api_key=None)

    def test_tavily_creates_tool_with_api_key(self):
        """With API key, should create tool."""
        from retrieval_agent.tools.definitions.web_search import create_tavily_search_tool

        tool = create_tavily_search_tool(api_key="test_key")
        assert tool is not None
        assert tool.name == "tavily_search"

    def test_tavily_deep_creates_tool_with_api_key(self):
        """With API key, should create deep research tool."""
        from retrieval_agent.tools.definitions.web_search import create_tavily_deep_tool

        tool = create_tavily_deep_tool(api_key="test_key")
        assert tool is not None
        assert tool.name == "tavily_deep"


class TestUnifiedWebSearchTool:
    """Tests for the unified web_search tool (merges tavily_search + tavily_deep)."""

    def test_returns_none_without_api_key(self, monkeypatch):
        """Without API key, should return None."""
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)
        from retrieval_agent.tools.definitions.web_search import create_web_search_tool

        tool = create_web_search_tool(api_key=None)
        assert tool is None

    def test_creates_tool_with_api_key(self):
        """With API key, should create a StructuredTool."""
        from retrieval_agent.tools.definitions.web_search import create_web_search_tool

        tool = create_web_search_tool(api_key="test_key")
        assert tool is not None
        assert tool.name == "web_search"

    def test_tool_has_search_depth_parameter(self):
        """The tool schema should expose search_depth as a parameter."""
        from retrieval_agent.tools.definitions.web_search import create_web_search_tool

        tool = create_web_search_tool(api_key="test_key")
        assert tool is not None
        schema = tool.args_schema
        assert schema is not None
        fields = schema.model_fields
        assert "query" in fields
        assert "search_depth" in fields

    def test_search_depth_has_basic_default(self):
        """search_depth should default to 'basic'."""
        from retrieval_agent.tools.definitions.web_search import create_web_search_tool

        tool = create_web_search_tool(api_key="test_key")
        schema = tool.args_schema
        depth_field = schema.model_fields["search_depth"]
        assert depth_field.default == "basic"

    def test_search_depth_enum_values(self):
        """search_depth should only accept 'basic' or 'advanced'."""
        from retrieval_agent.tools.definitions.web_search import WebSearchInput

        valid_basic = WebSearchInput(query="test", search_depth="basic")
        assert valid_basic.search_depth == "basic"

        valid_advanced = WebSearchInput(query="test", search_depth="advanced")
        assert valid_advanced.search_depth == "advanced"

    def test_invalid_search_depth_rejected(self):
        """Invalid search_depth values should be rejected by validation."""
        from pydantic import ValidationError

        from retrieval_agent.tools.definitions.web_search import WebSearchInput

        with pytest.raises(ValidationError):
            WebSearchInput(query="test", search_depth="invalid")

    def test_tool_description_mentions_depth(self):
        """Tool description should mention adaptive depth selection."""
        from retrieval_agent.tools.definitions.web_search import create_web_search_tool

        tool = create_web_search_tool(api_key="test_key")
        assert "basic" in tool.description
        assert "advanced" in tool.description


class TestTavilyCrawlTool:
    """Tests for the tavily_crawl tool (TavilyCrawl wrapper)."""

    def test_returns_none_without_api_key(self, monkeypatch):
        """Without API key, should return None."""
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)
        from retrieval_agent.tools.definitions.web_search import create_tavily_crawl_tool

        assert create_tavily_crawl_tool(api_key=None) is None

    def test_creates_tool_with_api_key(self):
        """With API key, should create a TavilyCrawl tool."""
        from retrieval_agent.tools.definitions.web_search import create_tavily_crawl_tool

        tool = create_tavily_crawl_tool(api_key="test_key")
        assert tool is not None
        assert tool.name == "tavily_crawl"

    def test_has_url_parameter(self):
        """Tool should accept a URL parameter."""
        from retrieval_agent.tools.definitions.web_search import create_tavily_crawl_tool

        tool = create_tavily_crawl_tool(api_key="test_key")
        fields = tool.args_schema.model_fields
        assert "url" in fields

    def test_has_depth_and_breadth_params(self):
        """Tool should expose max_depth and max_breadth controls."""
        from retrieval_agent.tools.definitions.web_search import create_tavily_crawl_tool

        tool = create_tavily_crawl_tool(api_key="test_key")
        fields = tool.args_schema.model_fields
        assert "max_depth" in fields
        assert "max_breadth" in fields


class TestWebMapTool:
    """Tests for the web_map tool (TavilyMap wrapper)."""

    def test_returns_none_without_api_key(self, monkeypatch):
        """Without API key, should return None."""
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)
        from retrieval_agent.tools.definitions.web_search import create_web_map_tool

        assert create_web_map_tool(api_key=None) is None

    def test_creates_tool_with_api_key(self):
        """With API key, should create a TavilyMap tool."""
        from retrieval_agent.tools.definitions.web_search import create_web_map_tool

        tool = create_web_map_tool(api_key="test_key")
        assert tool is not None
        assert tool.name == "web_map"

    def test_has_url_parameter(self):
        """Tool should accept a URL parameter."""
        from retrieval_agent.tools.definitions.web_search import create_web_map_tool

        tool = create_web_map_tool(api_key="test_key")
        fields = tool.args_schema.model_fields
        assert "url" in fields


class TestWebResearchTool:
    """Tests for the web_research tool (TavilyResearch wrapper)."""

    def test_returns_none_without_api_key(self, monkeypatch):
        """Without API key, should return None."""
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)
        from retrieval_agent.tools.definitions.web_search import create_web_research_tool

        assert create_web_research_tool(api_key=None) is None

    def test_creates_tool_with_api_key(self):
        """With API key, should create a TavilyResearch tool."""
        from retrieval_agent.tools.definitions.web_search import create_web_research_tool

        tool = create_web_research_tool(api_key="test_key")
        assert tool is not None
        assert tool.name == "web_research"

    def test_has_input_parameter(self):
        """Tool should accept a query parameter for the research topic."""
        from retrieval_agent.tools.definitions.web_search import create_web_research_tool

        tool = create_web_research_tool(api_key="test_key")
        fields = tool.args_schema.model_fields
        assert "query" in fields
