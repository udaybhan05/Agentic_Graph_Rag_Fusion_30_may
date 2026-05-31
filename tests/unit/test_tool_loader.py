"""Unit tests for tool loader functionality.

Tests the loading and registration of tools from configuration.
"""

from unittest.mock import MagicMock, patch

from retrieval_agent.tools.registry.loader import (
    _load_domain_tools,
    _load_utility_tools,
    _load_web_search_tools,
    load_tools,
)
from retrieval_agent.tools.registry.models import ToolCategory
from retrieval_agent.tools.registry.registry import ToolRegistry


class TestLoadTools:
    """Tests for the main load_tools function."""

    def test_empty_registry_when_no_config(self):
        """Registry should be empty when tools config is None."""
        registry = ToolRegistry()
        mock_settings = MagicMock()
        mock_settings.tools = None

        with patch(
            "retrieval_agent.core.config.get_settings",
            return_value=mock_settings,
        ):
            load_tools(registry)

        assert registry.count() == 0

    def test_loads_all_tool_categories(self):
        """Should load domain, web search, and utility tools from tools config."""
        registry = ToolRegistry()
        mock_settings = MagicMock()
        mock_tools_config = MagicMock()
        mock_settings.tools = mock_tools_config

        with (
            patch(
                "retrieval_agent.core.config.get_settings",
                return_value=mock_settings,
            ),
            patch(
                "retrieval_agent.tools.registry.loader._load_domain_tools"
            ) as mock_domain,
            patch(
                "retrieval_agent.tools.registry.loader._load_web_search_tools"
            ) as mock_web,
            patch(
                "retrieval_agent.tools.registry.loader._load_utility_tools"
            ) as mock_utility,
        ):
            load_tools(registry)

        # All three loaders receive the same tools_config
        mock_domain.assert_called_once_with(registry, mock_tools_config)
        mock_web.assert_called_once_with(registry, mock_tools_config)
        mock_utility.assert_called_once_with(registry, mock_tools_config)


class TestLoadDomainTools:
    """Tests for _load_domain_tools function."""

    def test_registers_enabled_domain(self):
        """Should register a domain tool when enabled in config."""
        registry = ToolRegistry()
        mock_tools_config = MagicMock()
        mock_source = MagicMock()
        mock_source.enabled = True
        mock_source.base_url = "http://legal-kb:8000"
        mock_source.description = "Legal docs"
        mock_source.display_name = "Legal KB"
        mock_source.icon = "balance-scale"

        mock_tools_config.domains = {"legal": mock_source}

        _load_domain_tools(registry, mock_tools_config)

        assert registry.get("legal_vector_search") is not None
        assert registry.get("legal_vector_search").metadata.display_name == "Legal KB"
        assert registry.get("legal_vector_search").metadata.category == ToolCategory.RETRIEVAL

    def test_skips_disabled_domain(self):
        """Should not register a domain tool when disabled."""
        registry = ToolRegistry()
        mock_tools_config = MagicMock()
        mock_source = MagicMock()
        mock_source.enabled = False

        mock_tools_config.domains = {"contracts": mock_source}

        _load_domain_tools(registry, mock_tools_config)

        assert registry.get("contracts") is None
        assert registry.count() == 0

    def test_skips_domain_without_url(self):
        """Should skip domain tools without a base_url."""
        registry = ToolRegistry()
        mock_tools_config = MagicMock()
        mock_source = MagicMock()
        mock_source.enabled = True
        mock_source.base_url = ""

        mock_tools_config.domains = {"broken": mock_source}

        _load_domain_tools(registry, mock_tools_config)

        assert registry.get("broken") is None

    def test_registers_multiple_domains(self):
        """Should register multiple enabled domain tools."""
        registry = ToolRegistry()
        mock_tools_config = MagicMock()

        legal = MagicMock()
        legal.enabled = True
        legal.base_url = "http://legal:8000"
        legal.description = "Legal"
        legal.display_name = "Legal"
        legal.icon = ""

        bids = MagicMock()
        bids.enabled = True
        bids.base_url = "http://bids:8000"
        bids.description = "Bids"
        bids.display_name = "Bids"
        bids.icon = ""

        contracts = MagicMock()
        contracts.enabled = False

        mock_tools_config.domains = {
            "legal": legal,
            "bids": bids,
            "contracts": contracts,
        }

        _load_domain_tools(registry, mock_tools_config)

        assert registry.count() == 2
        assert registry.get("legal_vector_search") is not None
        assert registry.get("bids_vector_search") is not None
        assert registry.get("contracts") is None

    def test_no_domains_configured(self):
        """Should handle no domains gracefully."""
        registry = ToolRegistry()
        mock_tools_config = MagicMock()
        mock_tools_config.domains = None

        _load_domain_tools(registry, mock_tools_config)

        assert registry.count() == 0

    def test_registers_inventory_capability(self):
        """AI-569 — the new ``inventory`` capability type must register
        a tool with the canonical id ``<domain>_inventory_search`` and
        category RETRIEVAL, marked as internal so the FE doesn't render
        it as a user-facing toggle. The LLM gets it via the auto-injected
        capability path, identical to how ``sql`` and ``graph`` are
        wired today.
        """
        registry = ToolRegistry()
        mock_tools_config = MagicMock()

        domain = MagicMock()
        domain.enabled = True
        domain.base_url = "http://emagine:8000"
        domain.description = "Emagine"
        domain.display_name = "Emagine"
        domain.icon = ""
        domain.usage_guidance_for_llm = ""

        inv_cap = MagicMock()
        inv_cap.enabled = True
        inv_cap.type = "inventory"
        inv_cap.description = "List documents by date"
        inv_cap.description_template = ""
        inv_cap.prompt_description = "List documents by date"
        inv_cap.usage_guidance_for_llm = "use for latest X questions"
        inv_cap.timeout_seconds = 10.0
        inv_cap.fallback_tools = []

        domain.capabilities = {"inventory": inv_cap}
        mock_tools_config.domains = {"emagine": domain}

        _load_domain_tools(registry, mock_tools_config)

        registered = registry.get("emagine_inventory_search")
        assert registered is not None, "Inventory capability must register a tool"
        assert registered.metadata.category == ToolCategory.RETRIEVAL
        assert registered.metadata.internal is True
        assert registered.metadata.domain == "emagine"

    def test_unknown_capability_type_skips_silently(self):
        """An unrecognised capability ``type`` must not crash domain
        registration — the loader logs a ``domain_capability_type_unsupported``
        warning and skips the capability. The parent vector_search and
        any other recognised capabilities still register.
        """
        registry = ToolRegistry()
        mock_tools_config = MagicMock()

        domain = MagicMock()
        domain.enabled = True
        domain.base_url = "http://emagine:8000"
        domain.description = "Emagine"
        domain.display_name = "Emagine"
        domain.icon = ""
        domain.usage_guidance_for_llm = ""

        bogus_cap = MagicMock()
        bogus_cap.enabled = True
        bogus_cap.type = "future_unsupported_thing"
        bogus_cap.description = ""
        bogus_cap.description_template = ""
        bogus_cap.prompt_description = ""
        bogus_cap.usage_guidance_for_llm = ""

        domain.capabilities = {"future": bogus_cap}
        mock_tools_config.domains = {"emagine": domain}

        _load_domain_tools(registry, mock_tools_config)

        # Parent domain tool still registers; the bogus capability does not.
        assert registry.get("emagine_vector_search") is not None
        assert registry.get("emagine_future_search") is None


class TestLoadWebSearchTools:
    """Tests for _load_web_search_tools function."""

    def test_skips_when_no_web_search_config(self):
        """Should do nothing when web_search config is missing."""
        registry = ToolRegistry()
        mock_config = MagicMock()
        mock_config.web_search = None

        _load_web_search_tools(registry, mock_config)

        assert registry.count() == 0

    def test_skips_disabled_tavily(self):
        """Should not register tavily when disabled."""
        registry = ToolRegistry()
        mock_config = MagicMock()
        mock_web_search = MagicMock()
        mock_tavily_search = MagicMock()
        mock_tavily_search.enabled = False

        mock_web_search.tavily_search = mock_tavily_search
        mock_web_search.tavily_deep = None
        mock_web_search.tavily_extract = None
        mock_config.web_search = mock_web_search

        _load_web_search_tools(registry, mock_config)

        assert registry.get("tavily_search") is None

    def test_registers_tavily_when_enabled_legacy_mode(self):
        """Should register legacy Tavily tool when web_search is not configured."""
        registry = ToolRegistry()
        mock_config = MagicMock()
        mock_web_search = MagicMock()
        mock_tavily_search = MagicMock()
        mock_tavily_search.enabled = True
        mock_tavily_search.api_key = "test-key"
        mock_tavily_search.display_name = "Web Search"
        mock_tavily_search.description = "Search the web"
        mock_tavily_search.icon = "🌐"

        mock_web_search.web_search = None  # unified not configured → legacy path
        mock_web_search.tavily_search = mock_tavily_search
        mock_web_search.tavily_deep = None
        mock_web_search.tavily_extract = None
        mock_config.web_search = mock_web_search

        mock_tool = MagicMock()
        with patch(
            "retrieval_agent.tools.definitions.web_search.create_tavily_search_tool",
            return_value=mock_tool,
        ):
            _load_web_search_tools(registry, mock_config)

        registered = registry.get("tavily_search")
        assert registered is not None
        assert registered.metadata.requires_api_key is True

    def test_registers_unified_web_search_when_enabled(self):
        """Should register unified web_search and skip legacy tavily_search/deep."""
        registry = ToolRegistry()
        mock_config = MagicMock()
        mock_web_search = MagicMock()
        mock_ws_cfg = MagicMock()
        mock_ws_cfg.enabled = True
        mock_ws_cfg.api_key = "test-key"
        mock_ws_cfg.display_name = "Web Search"
        mock_ws_cfg.description = "Search the web"
        mock_ws_cfg.icon = "🌐"
        mock_ws_cfg.usage_guidance_for_fe = None
        mock_ws_cfg.usage_guidance_for_llm = ""
        mock_ws_cfg.example_query = ""
        mock_ws_cfg.status = "active"

        mock_web_search.web_search = mock_ws_cfg
        mock_web_search.tavily_search = None
        mock_web_search.tavily_deep = None
        mock_web_search.tavily_extract = None
        mock_config.web_search = mock_web_search

        mock_tool = MagicMock()
        with patch(
            "retrieval_agent.tools.definitions.web_search.create_web_search_tool",
            return_value=mock_tool,
        ):
            _load_web_search_tools(registry, mock_config)

        assert registry.get("web_search") is not None
        assert registry.get("tavily_search") is None
        assert registry.get("tavily_deep") is None


class TestLoadUtilityTools:
    """Tests for _load_utility_tools function."""

    def test_skips_when_no_utility_config(self):
        """Should do nothing when utility config is missing."""
        registry = ToolRegistry()
        mock_config = MagicMock()
        mock_config.utility = None

        _load_utility_tools(registry, mock_config)

        assert registry.count() == 0

    def test_registers_datetime_tool(self):
        """Should register date_time tool when enabled."""
        registry = ToolRegistry()
        mock_config = MagicMock()
        mock_utility = MagicMock()
        mock_datetime = MagicMock()
        mock_datetime.enabled = True
        mock_datetime.display_name = "Date & Time"
        mock_datetime.description = "Get current time"
        mock_datetime.icon = "🕐"

        mock_utility.date_time = mock_datetime
        mock_utility.summarize = None
        mock_utility.currency_converter = None
        mock_config.utility = mock_utility

        _load_utility_tools(registry, mock_config)

        assert registry.get("date_time") is not None
        assert registry.get("date_time").metadata.category == ToolCategory.UTILITY

    def test_registers_currency_converter_tool(self):
        """Should register currency_converter tool when enabled."""
        registry = ToolRegistry()
        mock_config = MagicMock()
        mock_utility = MagicMock()
        mock_currency = MagicMock()
        mock_currency.enabled = True
        mock_currency.display_name = "Currency Converter"
        mock_currency.description = "Convert currencies"
        mock_currency.icon = "💱"

        mock_utility.date_time = None
        mock_utility.summarize = None
        mock_utility.currency_converter = mock_currency
        mock_config.utility = mock_utility

        _load_utility_tools(registry, mock_config)

        assert registry.get("currency_converter") is not None
        assert registry.get("currency_converter").metadata.category == ToolCategory.UTILITY

    def test_skips_disabled_utility_tools(self):
        """Should not register utility tools that are disabled."""
        registry = ToolRegistry()
        mock_config = MagicMock()
        mock_utility = MagicMock()

        mock_datetime = MagicMock()
        mock_datetime.enabled = True
        mock_datetime.display_name = "Date"
        mock_datetime.description = "desc"
        mock_datetime.icon = "🕐"

        mock_summarize = MagicMock()
        mock_summarize.enabled = False

        mock_utility.date_time = mock_datetime
        mock_utility.summarize = mock_summarize
        mock_utility.currency_converter = None
        mock_config.utility = mock_utility

        _load_utility_tools(registry, mock_config)

        assert registry.get("date_time") is not None
        assert registry.get("summarize") is None


class TestConfigEnabledFiltering:
    """Tests that config enabled flag correctly filters tools."""

    def test_disabled_domain_not_in_registry(self):
        """Disabled domains should never appear in the registry."""
        registry = ToolRegistry()
        mock_tools_config = MagicMock()

        enabled = MagicMock()
        enabled.enabled = True
        enabled.base_url = "http://kb:8000"
        enabled.description = "Enabled"
        enabled.display_name = "Enabled"
        enabled.icon = ""

        disabled = MagicMock()
        disabled.enabled = False

        mock_tools_config.domains = {
            "enabled_domain": enabled,
            "disabled_domain": disabled,
        }

        _load_domain_tools(registry, mock_tools_config)

        assert "enabled_domain_vector_search" in registry.list_ids()
        assert "disabled_domain" not in registry.list_ids()
