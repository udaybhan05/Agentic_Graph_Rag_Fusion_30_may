"""Unit tests for cost_records persistence layer (Spec 022)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from retrieval_agent.api.cost_persistence import insert_cost_records, query_monthly_spend


def _sample_entries() -> list[dict]:
    """Two cost entries for testing."""
    return [
        {
            "provider": "vertex_ai",
            "model": "gemini-2.5-flash",
            "node_name": "agent",
            "tool_name": None,
            "operation": None,
            "origin": "lra",
            "input_tokens": 1000,
            "output_tokens": 200,
            "cost_usd": 0.003,
        },
        {
            "provider": "anthropic",
            "model": "claude-haiku-4-5",
            "node_name": "gate",
            "tool_name": None,
            "operation": None,
            "origin": "lra",
            "input_tokens": 500,
            "output_tokens": 50,
            "cost_usd": 0.0003,
        },
    ]


class TestInsertCostRecords:
    """Tests for ``insert_cost_records`` — fire-and-forget batch insert."""

    @pytest.mark.asyncio
    @patch("retrieval_agent.api.cost_persistence.execute_metadata", new_callable=AsyncMock)
    @patch("retrieval_agent.api.cost_persistence.is_pool_available", return_value=True)
    async def test_success(self, mock_pool: MagicMock, mock_exec: AsyncMock) -> None:
        """Should build batch INSERT and call execute_metadata."""
        mock_exec.return_value = (True, 2)
        await insert_cost_records(
            _sample_entries(), correlation_id="abc123", user_id="user-1", thread_id="thread-1"
        )
        mock_exec.assert_called_once()
        sql = mock_exec.call_args[0][0]
        assert "INSERT INTO cost_records" in sql
        assert sql.count("(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)") == 2

    @pytest.mark.asyncio
    @patch("retrieval_agent.api.cost_persistence.execute_metadata", new_callable=AsyncMock)
    @patch("retrieval_agent.api.cost_persistence.is_pool_available", return_value=True)
    async def test_empty_entries_skips(self, mock_pool: MagicMock, mock_exec: AsyncMock) -> None:
        """Empty entry list should return immediately without DB call."""
        await insert_cost_records([], correlation_id="abc", user_id="u")
        mock_exec.assert_not_called()

    @pytest.mark.asyncio
    @patch("retrieval_agent.api.cost_persistence.is_pool_available", return_value=False)
    async def test_pool_unavailable_logs_warning(self, mock_pool: MagicMock) -> None:
        """Should log and return when pool is unavailable."""
        # Should not raise
        await insert_cost_records(_sample_entries(), correlation_id="abc", user_id="u")

    @pytest.mark.asyncio
    @patch("retrieval_agent.api.cost_persistence.execute_metadata", new_callable=AsyncMock)
    @patch("retrieval_agent.api.cost_persistence.is_pool_available", return_value=True)
    async def test_nullable_tokens_passed_through(
        self, mock_pool: MagicMock, mock_exec: AsyncMock
    ) -> None:
        """None token values should be passed as NULL to Postgres."""
        mock_exec.return_value = (True, 1)
        entries = [
            {
                "provider": "akb-inference",
                "model": "BAAI/bge-reranker-base",
                "node_name": "tool",
                "tool_name": "domain_search",
                "operation": "reranking",
                "origin": "akb",
                "input_tokens": None,
                "output_tokens": None,
                "cost_usd": 0.0,
            }
        ]
        await insert_cost_records(entries, correlation_id="s1", user_id="u1")
        params = mock_exec.call_args[0][1]
        # input_tokens and output_tokens positions in the param tuple
        # correlation_id, user_id, thread_id, provider, model, node_name,
        # tool_name, operation, origin, input_tokens, output_tokens, cost_usd
        assert params[9] is None  # input_tokens
        assert params[10] is None  # output_tokens

    @pytest.mark.asyncio
    @patch("retrieval_agent.api.cost_persistence.execute_metadata", new_callable=AsyncMock)
    @patch("retrieval_agent.api.cost_persistence.is_pool_available", return_value=True)
    async def test_db_error_does_not_raise(
        self, mock_pool: MagicMock, mock_exec: AsyncMock
    ) -> None:
        """DB errors should be caught and logged, never propagated."""
        mock_exec.side_effect = Exception("connection lost")
        # Should not raise
        await insert_cost_records(_sample_entries(), correlation_id="abc", user_id="u")


class TestQueryMonthlySpend:
    """Tests for ``query_monthly_spend`` — aggregation query."""

    @pytest.mark.asyncio
    @patch("retrieval_agent.api.cost_persistence.query_metadata", new_callable=AsyncMock)
    async def test_returns_rows(self, mock_query: AsyncMock) -> None:
        """Should return the aggregated rows from query_metadata."""
        mock_query.return_value = [
            {
                "provider": "vertex_ai",
                "model": "gemini-2.5-flash",
                "cost_usd": 12.50,
                "input_tokens": 500000,
                "output_tokens": 50000,
                "invocation_count": 100,
            }
        ]
        rows = await query_monthly_spend("user-1", "2026-04")
        assert len(rows) == 1
        assert rows[0]["cost_usd"] == 12.50
        mock_query.assert_called_once()
        sql = mock_query.call_args[0][0]
        assert "GROUP BY provider, model" in sql

    @pytest.mark.asyncio
    @patch("retrieval_agent.api.cost_persistence.query_metadata", new_callable=AsyncMock)
    async def test_empty_when_pool_unavailable(self, mock_query: AsyncMock) -> None:
        """Should return empty list when pool returns nothing."""
        mock_query.return_value = []
        rows = await query_monthly_spend("user-1", "2026-04")
        assert rows == []
