"""Unit tests for the budget status endpoint (Spec 022)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from retrieval_agent.api.routes.budget import router

_app = FastAPI()
_app.include_router(router, prefix="/api")


def _mock_spend_rows() -> list[dict]:
    return [
        {
            "provider": "vertex_ai",
            "model": "gemini-2.5-flash",
            "cost_usd": 8.10,
            "input_tokens": 1250000,
            "output_tokens": 85000,
            "invocation_count": 42,
        },
        {
            "provider": "anthropic",
            "model": "claude-haiku-4-5",
            "cost_usd": 2.00,
            "input_tokens": 800000,
            "output_tokens": 12000,
            "invocation_count": 42,
        },
    ]


class TestBudgetEndpoint:
    """Tests for ``GET /api/glass-box/budget``."""

    @pytest.mark.asyncio
    @patch(
        "retrieval_agent.api.cost_persistence.query_monthly_spend",
        new_callable=AsyncMock,
        return_value=_mock_spend_rows(),
    )
    @patch(
        "retrieval_agent.graph.cost_tracking.resolve_budget_for_role",
        return_value=50.0,
    )
    async def test_normal_case(self, mock_resolve: MagicMock, mock_spend: AsyncMock) -> None:
        """Analyst with spend should see correct totals and breakdown."""
        async with AsyncClient(transport=ASGITransport(app=_app), base_url="http://test") as client:
            resp = await client.get(
                "/api/glass-box/budget",
                params={"user_id": "user-1", "role": "analyst", "month": "2026-04"},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["user_id"] == "user-1"
        assert body["role"] == "analyst"
        assert body["month"] == "2026-04"
        assert body["spent_usd"] == pytest.approx(10.10, abs=0.01)
        assert body["budget_usd"] == 50.0
        assert body["remaining_usd"] == pytest.approx(39.90, abs=0.01)
        assert body["budget_utilization_pct"] == pytest.approx(20.2, abs=0.1)
        assert len(body["breakdown"]) == 2

    @pytest.mark.asyncio
    @patch(
        "retrieval_agent.api.cost_persistence.query_monthly_spend",
        new_callable=AsyncMock,
        return_value=[],
    )
    @patch(
        "retrieval_agent.graph.cost_tracking.resolve_budget_for_role",
        return_value=None,
    )
    async def test_unlimited_role(self, mock_resolve: MagicMock, mock_spend: AsyncMock) -> None:
        """Admin with unlimited budget should see nulls for budget/remaining."""
        async with AsyncClient(transport=ASGITransport(app=_app), base_url="http://test") as client:
            resp = await client.get(
                "/api/glass-box/budget",
                params={"user_id": "admin-1", "role": "admin"},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["budget_usd"] is None
        assert body["remaining_usd"] is None
        assert body["budget_utilization_pct"] is None
        assert body["spent_usd"] == 0.0

    @pytest.mark.asyncio
    async def test_invalid_month_format(self) -> None:
        """Invalid month format should return 400."""
        async with AsyncClient(transport=ASGITransport(app=_app), base_url="http://test") as client:
            resp = await client.get(
                "/api/glass-box/budget",
                params={"user_id": "u", "role": "r", "month": "April-2026"},
            )
        assert resp.status_code == 400
        assert "YYYY-MM" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_missing_required_params(self) -> None:
        """Missing user_id or role should return 422."""
        async with AsyncClient(transport=ASGITransport(app=_app), base_url="http://test") as client:
            resp = await client.get("/api/glass-box/budget")
        assert resp.status_code == 422

    @pytest.mark.asyncio
    @patch(
        "retrieval_agent.api.cost_persistence.query_monthly_spend",
        new_callable=AsyncMock,
        side_effect=Exception("connection refused"),
    )
    @patch(
        "retrieval_agent.graph.cost_tracking.resolve_budget_for_role",
        return_value=50.0,
    )
    async def test_postgres_unavailable_returns_503(
        self, mock_resolve: MagicMock, mock_spend: AsyncMock
    ) -> None:
        """DB failure should return 503 with graceful message."""
        async with AsyncClient(transport=ASGITransport(app=_app), base_url="http://test") as client:
            resp = await client.get(
                "/api/glass-box/budget",
                params={"user_id": "u", "role": "analyst"},
            )
        assert resp.status_code == 503
        assert "unavailable" in resp.json()["detail"].lower()

    @pytest.mark.asyncio
    @patch(
        "retrieval_agent.api.cost_persistence.query_monthly_spend",
        new_callable=AsyncMock,
        return_value=_mock_spend_rows(),
    )
    @patch(
        "retrieval_agent.graph.cost_tracking.resolve_budget_for_role",
        return_value=0.0,
    )
    async def test_zero_budget_no_division_error(
        self, mock_resolve: MagicMock, mock_spend: AsyncMock
    ) -> None:
        """A $0 budget should not cause division by zero."""
        async with AsyncClient(transport=ASGITransport(app=_app), base_url="http://test") as client:
            resp = await client.get(
                "/api/glass-box/budget",
                params={"user_id": "u", "role": "zero_role"},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["budget_usd"] == 0.0
        assert body["remaining_usd"] == pytest.approx(-10.10, abs=0.01)
        assert body["budget_utilization_pct"] is None
