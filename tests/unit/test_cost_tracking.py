"""Unit tests for per-invocation cost calculation and budget resolution (Spec 022)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from retrieval_agent.graph.cost_tracking import (
    build_cost_entry,
    collect_tool_cost_entry,
    compute_llm_cost,
    infer_provider,
    resolve_budget_for_role,
    start_tool_cost_collection,
    stop_tool_cost_collection,
)


class TestComputeLlmCost:
    """Tests for ``compute_llm_cost`` — LiteLLM pricing wrapper."""

    def test_zero_tokens_returns_zero(self) -> None:
        """Zero input + output tokens should return 0.0 without calling LiteLLM."""
        cost, source = compute_llm_cost("vertex_ai/gemini-2.5-flash", 0, 0)
        assert cost == 0.0
        assert source == "computed"

    @patch("litellm.cost_calculator.cost_per_token", return_value=(0.001, 0.001))
    def test_computed_cost(self, mock_cost_per_token: MagicMock) -> None:
        """Should return cost from cost_per_token and 'computed' source."""
        cost, source = compute_llm_cost("test-model", 1000, 200)
        # mocked cost_per_token returns (input_cost=0.001, output_cost=0.001) → 0.002 total.
        assert cost == 0.002
        assert source == "computed"
        # And we forward the requested model + token counts to LiteLLM.
        mock_cost_per_token.assert_called_once_with(
            model="test-model",
            prompt_tokens=1000,
            completion_tokens=200,
            cache_creation_input_tokens=0,
            cache_read_input_tokens=0,
        )

    def test_unknown_model_returns_zero_fallback(self) -> None:
        """Unknown model should return 0.0 with 'zero_fallback' source.

        Uses a deliberately invalid model id that LiteLLM's
        ``cost_per_token`` rejects with ``BadRequestError``; the helper
        catches it and returns the safe fallback so cost aggregation
        keeps running.
        """
        cost, source = compute_llm_cost("unknown-model-xyz-no-provider", 500, 100)
        assert cost == 0.0
        assert source == "zero_fallback"


class TestInferProvider:
    """Tests for ``infer_provider`` — model string → provider name."""

    def test_vertex_ai_prefix(self) -> None:
        assert infer_provider("vertex_ai/gemini-2.5-flash") == "vertex_ai"

    def test_anthropic_prefix(self) -> None:
        assert infer_provider("anthropic/claude-opus-4-6") == "anthropic"

    def test_bare_claude(self) -> None:
        assert infer_provider("claude-opus-4-6") == "anthropic"

    def test_bare_openai_o_series(self) -> None:
        assert infer_provider("o4-mini") == "openai"

    def test_bare_openai_gpt(self) -> None:
        assert infer_provider("gpt-4o") == "openai"

    def test_bare_openai_o3(self) -> None:
        assert infer_provider("o3-mini") == "openai"

    def test_unknown_bare_model(self) -> None:
        assert infer_provider("some-custom-model") == "unknown"

    def test_custom_prefix(self) -> None:
        assert infer_provider("azure/gpt-4o") == "azure"


class TestBuildCostEntry:
    """Tests for ``build_cost_entry`` — CostEntry dict builder."""

    def test_defaults(self) -> None:
        """Should build entry with correct defaults."""
        entry = build_cost_entry(provider="anthropic", model="claude-opus-4-6", node_name="agent")
        assert entry["provider"] == "anthropic"
        assert entry["model"] == "claude-opus-4-6"
        assert entry["node_name"] == "agent"
        assert entry["tool_name"] is None
        assert entry["operation"] is None
        assert entry["origin"] == "lra"
        assert entry["input_tokens"] == 0
        assert entry["output_tokens"] == 0
        assert entry["cost_usd"] == 0.0
        assert entry["cost_source"] == "computed"

    def test_nullable_tokens(self) -> None:
        """None tokens should be preserved (AKB reranker case)."""
        entry = build_cost_entry(
            provider="akb-inference",
            model="BAAI/bge-reranker-base",
            node_name="tool",
            input_tokens=None,
            output_tokens=None,
            origin="akb",
            operation="reranking",
        )
        assert entry["input_tokens"] is None
        assert entry["output_tokens"] is None
        assert entry["origin"] == "akb"
        assert entry["operation"] == "reranking"

    def test_tool_entry(self) -> None:
        """Tool-sourced entries should carry tool_name."""
        entry = build_cost_entry(
            provider="perplexity",
            model="sonar",
            node_name="tool",
            tool_name="perplexity_search",
            input_tokens=500,
            output_tokens=200,
            cost_usd=0.001,
            cost_source="api_response",
        )
        assert entry["tool_name"] == "perplexity_search"
        assert entry["cost_source"] == "api_response"


class TestResolveBudgetForRole:
    """Tests for ``resolve_budget_for_role`` — YAML config lookup."""

    @patch("retrieval_agent.core.config.get_budgets_config")
    def test_known_role(self, mock_cfg: MagicMock) -> None:
        """Known role should return its configured limit."""
        from retrieval_agent.core.config import RoleBudgetConfig

        mock_cfg.return_value = MagicMock(
            roles={"analyst": RoleBudgetConfig(monthly_limit_usd=50.0)},
            default_monthly_limit_usd=25.0,
        )
        assert resolve_budget_for_role("analyst") == 50.0

    @patch("retrieval_agent.core.config.get_budgets_config")
    def test_unknown_role_returns_default(self, mock_cfg: MagicMock) -> None:
        """Unknown role should fall back to default."""
        mock_cfg.return_value = MagicMock(
            roles={},
            default_monthly_limit_usd=25.0,
        )
        assert resolve_budget_for_role("intern") == 25.0

    @patch("retrieval_agent.core.config.get_budgets_config")
    def test_unlimited_role(self, mock_cfg: MagicMock) -> None:
        """Role with null limit should return None (unlimited)."""
        from retrieval_agent.core.config import RoleBudgetConfig

        mock_cfg.return_value = MagicMock(
            roles={"admin": RoleBudgetConfig(monthly_limit_usd=None)},
            default_monthly_limit_usd=25.0,
        )
        assert resolve_budget_for_role("admin") is None


class TestToolCostContextvar:
    """Tests for contextvar-based tool cost collection."""

    def test_collect_cycle(self) -> None:
        """Start → collect → stop should return accumulated entries."""
        start_tool_cost_collection()
        collect_tool_cost_entry({"cost_usd": 0.001})
        collect_tool_cost_entry({"cost_usd": 0.002})
        entries = stop_tool_cost_collection()

        assert len(entries) == 2
        assert entries[0]["cost_usd"] == 0.001
        assert entries[1]["cost_usd"] == 0.002

    def test_collect_without_start_is_noop(self) -> None:
        """Collecting without start should silently do nothing."""
        stop_tool_cost_collection()  # ensure clean state
        collect_tool_cost_entry({"cost_usd": 0.001})
        entries = stop_tool_cost_collection()
        assert entries == []

    def test_stop_resets_state(self) -> None:
        """Stop should reset so the next collection is clean."""
        start_tool_cost_collection()
        collect_tool_cost_entry({"cost_usd": 0.001})
        stop_tool_cost_collection()

        # Second cycle should be empty
        start_tool_cost_collection()
        entries = stop_tool_cost_collection()
        assert entries == []
