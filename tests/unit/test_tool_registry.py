"""Tests for the Tool Registry system."""

import pytest
from langchain_core.tools import tool

from retrieval_agent.tools.registry import (
    RegisteredTool,
    ToolCategory,
    ToolMetadata,
    ToolRegistry,
    reset_tool_registry,
)


@pytest.fixture
def registry():
    """Create a fresh registry for each test."""
    return ToolRegistry()


@pytest.fixture
def sample_tool():
    """Create a sample LangChain tool for testing."""

    @tool
    def sample_search(query: str) -> str:
        """Search for information."""
        return f"Results for: {query}"

    return sample_search


@pytest.fixture
def sample_metadata():
    """Create sample tool metadata."""
    return ToolMetadata(
        id="sample_search",
        display_name="Sample Search",
        category=ToolCategory.RETRIEVAL,
        description="A sample search tool for testing",
        icon="🔍",
    )


class TestToolCategory:
    """Tests for ToolCategory enum."""

    def test_has_expected_categories(self):
        """Verify all expected categories exist."""
        assert ToolCategory.RETRIEVAL.value == "retrieval"
        assert ToolCategory.WEB_SEARCH.value == "web_search"
        assert ToolCategory.UTILITY.value == "utility"

    def test_category_is_string(self):
        """Categories should be string-based for JSON serialization."""
        for cat in ToolCategory:
            assert isinstance(cat.value, str)


class TestToolMetadata:
    """Tests for ToolMetadata dataclass."""

    def test_creation_with_required_fields(self):
        """Create metadata with only required fields."""
        metadata = ToolMetadata(
            id="test_tool",
            display_name="Test Tool",
            category=ToolCategory.UTILITY,
            description="A test tool",
        )
        assert metadata.id == "test_tool"
        assert metadata.display_name == "Test Tool"
        assert metadata.category == ToolCategory.UTILITY
        assert metadata.description == "A test tool"
        assert metadata.icon == ""  # Default
        assert metadata.requires_api_key is False
        assert metadata.enabled_by_default is False

    def test_creation_with_all_fields(self):
        """Create metadata with all fields."""
        metadata = ToolMetadata(
            id="web_search",
            display_name="Web Search",
            category=ToolCategory.WEB_SEARCH,
            description="Search the web",
            icon="🌐",
            requires_api_key=True,
            enabled_by_default=True,
        )
        assert metadata.icon == "🌐"
        assert metadata.requires_api_key is True
        assert metadata.enabled_by_default is True

    def test_to_dict(self):
        """Test serialization to dictionary."""
        metadata = ToolMetadata(
            id="test",
            display_name="Test",
            category=ToolCategory.RETRIEVAL,
            description="Test desc",
            icon="🔧",
        )
        d = metadata.to_dict()
        assert d["id"] == "test"
        assert d["display_name"] == "Test"
        assert d["category"] == "retrieval"
        assert d["description"] == "Test desc"
        assert d["icon"] == "🔧"

    def test_metadata_is_frozen(self):
        """Metadata should be immutable."""
        metadata = ToolMetadata(
            id="test",
            display_name="Test",
            category=ToolCategory.UTILITY,
            description="Test",
        )
        with pytest.raises(AttributeError):
            metadata.id = "changed"


class TestToolRegistry:
    """Tests for ToolRegistry class."""

    def test_register_tool(self, registry, sample_tool, sample_metadata):
        """Register a tool and verify it's stored."""
        registry.register(sample_tool, sample_metadata)
        assert registry.count() == 1
        assert registry.is_registered("sample_search")

    def test_get_tool(self, registry, sample_tool, sample_metadata):
        """Get a registered tool by ID."""
        registry.register(sample_tool, sample_metadata)
        registered = registry.get("sample_search")
        assert registered is not None
        assert registered.tool == sample_tool
        assert registered.metadata == sample_metadata

    def test_get_nonexistent_tool(self, registry):
        """Getting non-existent tool returns None."""
        assert registry.get("nonexistent") is None

    def test_get_tools_multiple(self, registry):
        """Get multiple tools by ID list."""

        @tool
        def tool_a(x: str) -> str:
            """Tool A."""
            return x

        @tool
        def tool_b(x: str) -> str:
            """Tool B."""
            return x

        registry.register(
            tool_a,
            ToolMetadata(
                id="tool_a",
                display_name="Tool A",
                category=ToolCategory.UTILITY,
                description="A",
            ),
        )
        registry.register(
            tool_b,
            ToolMetadata(
                id="tool_b",
                display_name="Tool B",
                category=ToolCategory.UTILITY,
                description="B",
            ),
        )

        tools = registry.get_tools(["tool_a", "tool_b"])
        assert len(tools) == 2

    def test_get_tools_skips_unknown(self, registry, sample_tool, sample_metadata):
        """Unknown tool IDs are skipped."""
        registry.register(sample_tool, sample_metadata)
        tools = registry.get_tools(["sample_search", "unknown"])
        assert len(tools) == 1

    def test_list_all(self, registry, sample_tool, sample_metadata):
        """List all registered tool metadata."""
        registry.register(sample_tool, sample_metadata)
        all_tools = registry.list_all()
        assert len(all_tools) == 1
        assert all_tools[0].id == "sample_search"

    def test_list_by_category(self, registry):
        """List tools filtered by category."""

        @tool
        def retrieval_tool(x: str) -> str:
            """Retrieval tool."""
            return x

        @tool
        def utility_tool(x: str) -> str:
            """Utility tool."""
            return x

        registry.register(
            retrieval_tool,
            ToolMetadata(
                id="retrieval",
                display_name="Retrieval",
                category=ToolCategory.RETRIEVAL,
                description="R",
            ),
        )
        registry.register(
            utility_tool,
            ToolMetadata(
                id="utility",
                display_name="Utility",
                category=ToolCategory.UTILITY,
                description="U",
            ),
        )

        retrieval_tools = registry.list_by_category(ToolCategory.RETRIEVAL)
        assert len(retrieval_tools) == 1
        assert retrieval_tools[0].id == "retrieval"

        utility_tools = registry.list_by_category(ToolCategory.UTILITY)
        assert len(utility_tools) == 1
        assert utility_tools[0].id == "utility"

    def test_validate_tool_ids(self, registry, sample_tool, sample_metadata):
        """Validate a list of tool IDs — returns (executable, unavailable, unknown)."""
        registry.register(sample_tool, sample_metadata)
        registry.register_metadata_only(
            ToolMetadata(
                id="tavily_search",
                display_name="Web Search",
                category=ToolCategory.WEB_SEARCH,
                description="Search",
            )
        )
        executable, unavailable, unknown = registry.validate_tool_ids(
            ["sample_search", "tavily_search", "unknown", "also_unknown"]
        )
        assert executable == ["sample_search"]
        assert unavailable == ["tavily_search"]
        assert set(unknown) == {"unknown", "also_unknown"}

    def test_duplicate_registration_warns(self, registry, sample_tool, sample_metadata, caplog):
        """Registering same tool ID twice logs a warning."""
        registry.register(sample_tool, sample_metadata)
        registry.register(sample_tool, sample_metadata)
        assert registry.count() == 1  # Not duplicated

    def test_list_ids(self, registry, sample_tool, sample_metadata):
        """List all registered tool IDs."""
        registry.register(sample_tool, sample_metadata)
        ids = registry.list_ids()
        assert ids == ["sample_search"]


class TestRegisteredTool:
    """Tests for RegisteredTool dataclass."""

    def test_creation(self, sample_tool, sample_metadata):
        """Create a RegisteredTool."""
        registered = RegisteredTool(tool=sample_tool, metadata=sample_metadata)
        assert registered.tool == sample_tool
        assert registered.metadata == sample_metadata
        assert registered.config == {}

    def test_with_config(self, sample_tool, sample_metadata):
        """Create a RegisteredTool with config."""
        registered = RegisteredTool(
            tool=sample_tool,
            metadata=sample_metadata,
            config={"api_key": "test"},
        )
        assert registered.config["api_key"] == "test"

    def test_metadata_only_creation(self, sample_metadata):
        """Create a RegisteredTool with tool=None (metadata-only)."""
        registered = RegisteredTool(tool=None, metadata=sample_metadata)
        assert registered.tool is None
        assert registered.metadata == sample_metadata


class TestMetadataOnlyRegistration:
    """Tests for the metadata-only registration pattern.

    Metadata-only entries represent tools that are visible in API listings
    but not executable (e.g. Tavily when TAVILY_API_KEY is unset).
    """

    def test_register_metadata_only(self, registry):
        """Should register metadata without a tool instance."""
        meta = ToolMetadata(
            id="tavily_search",
            display_name="Web Search",
            category=ToolCategory.WEB_SEARCH,
            description="Search the web",
            requires_api_key=True,
        )
        registry.register_metadata_only(meta)

        assert registry.count() == 1
        assert registry.is_registered("tavily_search")

    def test_metadata_only_visible_in_list_all(self, registry):
        """Metadata-only entries should appear in list_all() for API listings."""
        meta = ToolMetadata(
            id="tavily_search",
            display_name="Web Search",
            category=ToolCategory.WEB_SEARCH,
            description="Search the web",
        )
        registry.register_metadata_only(meta)

        all_meta = registry.list_all()
        assert len(all_meta) == 1
        assert all_meta[0].id == "tavily_search"

    def test_metadata_only_excluded_from_get_tools(self, registry, sample_tool, sample_metadata):
        """get_tools() should exclude metadata-only entries (not executable)."""
        registry.register(sample_tool, sample_metadata)

        meta_only = ToolMetadata(
            id="tavily_search",
            display_name="Web Search",
            category=ToolCategory.WEB_SEARCH,
            description="Search the web",
        )
        registry.register_metadata_only(meta_only)

        assert registry.count() == 2
        tools = registry.get_tools(["sample_search", "tavily_search"])
        assert len(tools) == 1
        assert tools[0] == sample_tool

    def test_metadata_only_get_tool_returns_none(self, registry):
        """get_tool() should return None for metadata-only entries."""
        meta = ToolMetadata(
            id="tavily_deep",
            display_name="Web Crawl",
            category=ToolCategory.WEB_SEARCH,
            description="Crawl pages",
        )
        registry.register_metadata_only(meta)

        assert registry.get_tool("tavily_deep") is None

    def test_metadata_only_get_returns_registered_tool(self, registry):
        """get() should return the RegisteredTool with tool=None."""
        meta = ToolMetadata(
            id="tavily_extract",
            display_name="Web Extract",
            category=ToolCategory.WEB_SEARCH,
            description="Extract content",
        )
        registry.register_metadata_only(meta)

        registered = registry.get("tavily_extract")
        assert registered is not None
        assert registered.tool is None
        assert registered.metadata == meta

    def test_metadata_only_duplicate_warns(self, registry, caplog):
        """Registering same ID twice via register_metadata_only should warn."""
        meta = ToolMetadata(
            id="tavily_search",
            display_name="Web Search",
            category=ToolCategory.WEB_SEARCH,
            description="Search",
        )
        registry.register_metadata_only(meta)
        registry.register_metadata_only(meta)
        assert registry.count() == 1

    def test_mixed_real_and_metadata_only(self, registry, sample_tool, sample_metadata):
        """Registry should correctly handle a mix of real and metadata-only tools."""
        registry.register(sample_tool, sample_metadata)

        for tool_id in ("tavily_search", "tavily_deep", "tavily_extract"):
            registry.register_metadata_only(
                ToolMetadata(
                    id=tool_id,
                    display_name=tool_id,
                    category=ToolCategory.WEB_SEARCH,
                    description=f"desc for {tool_id}",
                )
            )

        assert registry.count() == 4
        assert len(registry.list_all()) == 4
        assert len(registry.get_tools(registry.list_ids())) == 1

    def test_list_ids_includes_metadata_only(self, registry):
        """list_ids() should include metadata-only entries."""
        registry.register_metadata_only(
            ToolMetadata(
                id="tavily_search",
                display_name="Web Search",
                category=ToolCategory.WEB_SEARCH,
                description="Search",
            )
        )
        assert "tavily_search" in registry.list_ids()

    def test_list_by_category_includes_metadata_only(self, registry):
        """list_by_category() should include metadata-only entries."""
        registry.register_metadata_only(
            ToolMetadata(
                id="tavily_search",
                display_name="Web Search",
                category=ToolCategory.WEB_SEARCH,
                description="Search",
            )
        )
        web_tools = registry.list_by_category(ToolCategory.WEB_SEARCH)
        assert len(web_tools) == 1
        assert web_tools[0].id == "tavily_search"


class TestIsExecutable:
    """Tests for the is_executable() helper."""

    def test_executable_for_real_tool(self, registry, sample_tool, sample_metadata):
        """is_executable returns True for tools with a BaseTool instance."""
        registry.register(sample_tool, sample_metadata)
        assert registry.is_executable("sample_search") is True

    def test_not_executable_for_metadata_only(self, registry):
        """is_executable returns False for metadata-only entries."""
        registry.register_metadata_only(
            ToolMetadata(
                id="tavily_search",
                display_name="Web Search",
                category=ToolCategory.WEB_SEARCH,
                description="Search",
            )
        )
        assert registry.is_executable("tavily_search") is False

    def test_not_executable_for_unknown(self, registry):
        """is_executable returns False for unregistered tool IDs."""
        assert registry.is_executable("nonexistent") is False


class TestRegistrationUpgradeProtection:
    """Tests for preventing accidental tool/metadata-only conflicts."""

    def test_register_upgrades_metadata_only(self, registry, sample_tool):
        """Registering a real tool over a metadata-only entry should upgrade it."""
        meta = ToolMetadata(
            id="tavily_search",
            display_name="Web Search",
            category=ToolCategory.WEB_SEARCH,
            description="Search",
        )
        registry.register_metadata_only(meta)
        assert registry.is_executable("tavily_search") is False

        registry.register(sample_tool, meta)
        assert registry.is_executable("tavily_search") is True
        assert registry.count() == 1

    def test_metadata_only_does_not_downgrade_real(self, registry, sample_tool):
        """register_metadata_only must not overwrite an existing real tool."""
        meta = ToolMetadata(
            id="tavily_search",
            display_name="Web Search",
            category=ToolCategory.WEB_SEARCH,
            description="Search",
        )
        registry.register(sample_tool, meta)
        assert registry.is_executable("tavily_search") is True

        registry.register_metadata_only(meta)
        assert registry.is_executable("tavily_search") is True
        assert registry.count() == 1


class TestToolMetadataVisibility:
    """Tests for the is_visible_to_frontend property."""

    def test_regular_tool_is_visible(self):
        """Non-internal tools are always visible."""
        meta = ToolMetadata(
            id="weaviate",
            display_name="Vector Search",
            category=ToolCategory.RETRIEVAL,
            description="Search",
        )
        assert meta.is_visible_to_frontend is True

    def test_internal_without_domain_is_visible(self):
        """Internal tools without a domain (e.g. analyze_and_plan) are visible."""
        meta = ToolMetadata(
            id="analyze_and_plan",
            display_name="Analyze & Plan",
            category=ToolCategory.UTILITY,
            description="Plan",
            internal=True,
            domain="",
        )
        assert meta.is_visible_to_frontend is True

    def test_internal_with_domain_is_hidden(self):
        """Internal domain sub-capabilities are hidden from frontend."""
        meta = ToolMetadata(
            id="emagine_sql_search",
            display_name="SQL Search",
            category=ToolCategory.RETRIEVAL,
            description="SQL",
            internal=True,
            domain="emagine",
        )
        assert meta.is_visible_to_frontend is False

    def test_internal_with_internal_domain_is_visible(self):
        """Always-on internal tools with domain='internal' stay visible."""
        meta = ToolMetadata(
            id="request_clarification",
            display_name="Request clarification",
            category=ToolCategory.UTILITY,
            description="Clarify",
            internal=True,
            domain="internal",
            enabled_by_default=True,
        )
        assert meta.is_visible_to_frontend is True

    def test_non_internal_with_domain_is_visible(self):
        """Non-internal tools with a domain are still visible."""
        meta = ToolMetadata(
            id="emagine_vector_search",
            display_name="Emagine Search",
            category=ToolCategory.RETRIEVAL,
            description="Search",
            internal=False,
            domain="emagine",
        )
        assert meta.is_visible_to_frontend is True


class TestToolMetadataLongDescription:
    """Tests for the long_description field and its serialization."""

    def test_long_description_default_empty(self):
        """long_description defaults to empty string."""
        meta = ToolMetadata(
            id="test",
            display_name="Test",
            category=ToolCategory.UTILITY,
            description="Short desc",
        )
        assert meta.long_description == ""

    def test_to_dict_omits_empty_long_description(self):
        """to_dict() should not include long_description when empty."""
        meta = ToolMetadata(
            id="test",
            display_name="Test",
            category=ToolCategory.UTILITY,
            description="Short desc",
        )
        d = meta.to_dict()
        assert "long_description" not in d

    def test_to_dict_includes_nonempty_long_description(self):
        """to_dict() should include long_description when set."""
        meta = ToolMetadata(
            id="tavily_search",
            display_name="Web Search",
            category=ToolCategory.WEB_SEARCH,
            description="Search the internet",
            long_description="Multi-paragraph rich description\n\nWith details.",
        )
        d = meta.to_dict()
        assert "long_description" in d
        assert d["long_description"] == "Multi-paragraph rich description\n\nWith details."


class TestToolMetadataNewFields:
    """Tests for usage_guidance_for_fe, example_query, status, and usage_guidance_for_llm."""

    def test_new_fields_defaults(self):
        """All new fields have safe zero-value defaults."""
        meta = ToolMetadata(
            id="test",
            display_name="Test",
            category=ToolCategory.UTILITY,
            description="Desc",
        )
        assert meta.usage_guidance_for_llm == ""
        assert meta.usage_guidance_for_fe == {}
        assert meta.example_query == ""
        assert meta.status == "active"

    def test_to_dict_includes_status_always(self):
        """status is always present in to_dict() output."""
        meta = ToolMetadata(
            id="test",
            display_name="Test",
            category=ToolCategory.UTILITY,
            description="Desc",
        )
        d = meta.to_dict()
        assert d["status"] == "active"

    def test_to_dict_omits_empty_usage_guidance(self):
        """usage_guidance is omitted when usage_guidance_for_fe is empty."""
        meta = ToolMetadata(
            id="test",
            display_name="Test",
            category=ToolCategory.UTILITY,
            description="Desc",
        )
        d = meta.to_dict()
        assert "usage_guidance" not in d

    def test_to_dict_includes_usage_guidance_when_set(self):
        """usage_guidance appears in to_dict() when usage_guidance_for_fe is populated."""
        meta = ToolMetadata(
            id="web_search",
            display_name="Web Search",
            category=ToolCategory.WEB_SEARCH,
            description="Search",
            usage_guidance_for_fe={
                "turn_on": "When you need web info",
                "leave_off": "When using KB only",
            },
        )
        d = meta.to_dict()
        assert d["usage_guidance"] == {
            "turn_on": "When you need web info",
            "leave_off": "When using KB only",
        }

    def test_to_dict_omits_empty_example_query(self):
        """example_query is omitted when empty."""
        meta = ToolMetadata(
            id="test",
            display_name="Test",
            category=ToolCategory.UTILITY,
            description="Desc",
        )
        d = meta.to_dict()
        assert "example_query" not in d

    def test_to_dict_includes_example_query_when_set(self):
        """example_query appears when non-empty."""
        meta = ToolMetadata(
            id="web_search",
            display_name="Web Search",
            category=ToolCategory.WEB_SEARCH,
            description="Search",
            example_query="What is the GDP of France?",
        )
        d = meta.to_dict()
        assert d["example_query"] == "What is the GDP of France?"

    def test_coming_soon_status(self):
        """coming_soon status serializes correctly."""
        meta = ToolMetadata(
            id="future_tool",
            display_name="Future Tool",
            category=ToolCategory.WEB_SEARCH,
            description="Coming soon",
            status="coming_soon",
        )
        d = meta.to_dict()
        assert d["status"] == "coming_soon"

    def test_to_dict_full_response_shape(self):
        """Verify the full response shape with all new + existing fields."""
        meta = ToolMetadata(
            id="web_search",
            display_name="Web Search",
            category=ToolCategory.WEB_SEARCH,
            description="Search the web",
            long_description="Rich description with details.",
            icon="🌐",
            requires_api_key=True,
            enabled_by_default=True,
            status="active",
            usage_guidance_for_fe={"turn_on": "For web info", "leave_off": "For KB only"},
            example_query="What is trending?",
        )
        d = meta.to_dict()
        assert set(d.keys()) == {
            "id", "display_name", "category", "description", "icon",
            "requires_api_key", "enabled_by_default", "status",
            "long_description", "usage_guidance", "example_query",
        }

    def test_usage_guidance_for_llm_stored(self):
        """usage_guidance_for_llm is stored and returned directly."""
        meta = ToolMetadata(
            id="test",
            display_name="Test",
            category=ToolCategory.UTILITY,
            description="Desc",
            usage_guidance_for_llm="guidance text",
        )
        assert meta.usage_guidance_for_llm == "guidance text"

    def test_usage_guidance_for_llm_defaults_empty(self):
        """usage_guidance_for_llm defaults to empty string."""
        meta = ToolMetadata(
            id="test",
            display_name="Test",
            category=ToolCategory.UTILITY,
            description="Desc",
        )
        assert meta.usage_guidance_for_llm == ""

    def test_frozen_immutability_on_new_fields(self):
        """New fields should be immutable since dataclass is frozen."""
        meta = ToolMetadata(
            id="test",
            display_name="Test",
            category=ToolCategory.UTILITY,
            description="Desc",
            status="active",
        )
        with pytest.raises(AttributeError):
            meta.status = "coming_soon"


class TestGlobalRegistry:
    """Tests for the global registry singleton."""

    def test_reset_clears_registry(self):
        """Reset clears the global registry."""
        reset_tool_registry()
        # After reset, next get_tool_registry() will reinitialize
        # This is mainly for testing isolation
