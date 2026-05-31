"""Tests for conversation stats, date filtering, and paginated messages.

Tests:
- _safe_int / _is_valid_iso_date helpers
- _build_conversation_stats (pure function)
- GET /api/internal/conversations/{id}/stats
- GET /api/internal/conversations?start_date=&end_date= (A5 date filtering)
- GET /api/glass-box/threads/{id}/messages (A7 paginated messages)
"""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from retrieval_agent.api.routes.conversations import (
    ConversationStatsResponse,
    _build_conversation_stats,
    _is_valid_iso_date,
    _normalize_date_range,
    _safe_int,
    router,
)


# =============================================================================
# _safe_int helper
# =============================================================================


class TestSafeInt:
    """Tests for the _safe_int coercion helper."""

    def test_int_passthrough(self):
        assert _safe_int(42) == 42

    def test_float_truncates(self):
        assert _safe_int(3.9) == 3

    def test_string_int(self):
        assert _safe_int("100") == 100

    def test_none_returns_zero(self):
        assert _safe_int(None) == 0

    def test_empty_string_returns_zero(self):
        assert _safe_int("") == 0

    def test_non_numeric_string_returns_zero(self):
        assert _safe_int("not-a-number") == 0

    def test_negative_int(self):
        assert _safe_int(-5) == -5

    def test_zero(self):
        assert _safe_int(0) == 0

    def test_bool_true_returns_one(self):
        assert _safe_int(True) == 1

    def test_dict_returns_zero(self):
        assert _safe_int({"value": 10}) == 0


# =============================================================================
# _build_conversation_stats — pure function tests
# =============================================================================


class TestBuildConversationStats:
    """Tests for the pure stats aggregation function."""

    def test_empty_runs(self):
        """No runs → all zeroes, empty strings for last_* fields."""
        result = _build_conversation_stats(
            "conv-1",
            {"message_count": 4},
            [],
        )

        assert result.conversation_id == "conv-1"
        assert result.message_count == 4
        assert result.total_runs == 0
        assert result.total_tokens == 0
        assert result.avg_latency_ms == 0
        assert result.last_model == ""
        assert result.last_confidence == ""
        assert result.last_run_at == ""

    def test_single_run(self):
        """One run → stats reflect that single run."""
        runs = [
            {
                "timestamp": "2026-04-10T10:00:00Z",
                "total_tokens": 500,
                "total_latency_ms": 2000,
                "model_id": "vertex_ai/gemini-2.5-flash",
                "confidence": "high",
                "had_errors": False,
            }
        ]

        result = _build_conversation_stats("conv-2", {"message_count": 2}, runs)

        assert result.total_runs == 1
        assert result.total_tokens == 500
        assert result.avg_latency_ms == 2000
        assert result.last_model == "vertex_ai/gemini-2.5-flash"
        assert result.last_confidence == "high"
        assert result.last_run_at == "2026-04-10T10:00:00Z"

    def test_multiple_runs_aggregation(self):
        """Multiple runs → correct token sum and latency average."""
        runs = [
            {
                "timestamp": "2026-04-10T09:00:00Z",
                "total_tokens": 300,
                "total_latency_ms": 1000,
                "model_id": "gpt-4o",
                "confidence": "medium",
            },
            {
                "timestamp": "2026-04-10T10:00:00Z",
                "total_tokens": 700,
                "total_latency_ms": 3000,
                "model_id": "vertex_ai/gemini-2.5-flash",
                "confidence": "high",
            },
            {
                "timestamp": "2026-04-10T11:00:00Z",
                "total_tokens": 200,
                "total_latency_ms": 2000,
                "model_id": "vertex_ai/gemini-2.5-flash",
                "confidence": "low",
            },
        ]

        result = _build_conversation_stats("conv-3", {"message_count": 6}, runs)

        assert result.total_runs == 3
        assert result.total_tokens == 1200
        assert result.avg_latency_ms == 2000  # (1000+3000+2000) // 3
        assert result.last_model == "vertex_ai/gemini-2.5-flash"
        assert result.last_confidence == "low"
        assert result.last_run_at == "2026-04-10T11:00:00Z"

    def test_runs_with_zero_latency_excluded_from_average(self):
        """Runs with 0 latency should not count toward the average."""
        runs = [
            {"total_tokens": 100, "total_latency_ms": 2000},
            {"total_tokens": 100, "total_latency_ms": 0},
            {"total_tokens": 100, "total_latency_ms": 4000},
        ]

        result = _build_conversation_stats("conv-4", {"message_count": 3}, runs)

        assert result.avg_latency_ms == 3000  # (2000+4000) // 2, skip the 0

    def test_runs_with_missing_fields(self):
        """Runs missing optional fields → graceful defaults."""
        runs = [
            {"timestamp": "2026-04-10T10:00:00Z"},
            {},
        ]

        result = _build_conversation_stats("conv-5", {"message_count": 2}, runs)

        assert result.total_runs == 2
        assert result.total_tokens == 0
        assert result.avg_latency_ms == 0
        assert result.last_model == ""
        assert result.last_confidence == ""

    def test_runs_with_null_token_values(self):
        """Runs where total_tokens is explicitly None."""
        runs = [
            {"total_tokens": None, "total_latency_ms": 1000},
            {"total_tokens": 200, "total_latency_ms": None},
        ]

        result = _build_conversation_stats("conv-6", {"message_count": 2}, runs)

        assert result.total_tokens == 200
        assert result.avg_latency_ms == 1000

    def test_message_count_from_row(self):
        """message_count comes from the DB row, not computed from runs."""
        result = _build_conversation_stats(
            "conv-7",
            {"message_count": 15},
            [{"total_tokens": 50}],
        )

        assert result.message_count == 15

    def test_missing_message_count_defaults_to_zero(self):
        """Row without message_count → 0."""
        result = _build_conversation_stats("conv-8", {}, [])
        assert result.message_count == 0

    def test_large_token_counts(self):
        """Handles large token values without overflow."""
        runs = [
            {"total_tokens": 1_000_000, "total_latency_ms": 5000},
            {"total_tokens": 2_000_000, "total_latency_ms": 10000},
        ]

        result = _build_conversation_stats("conv-9", {"message_count": 4}, runs)

        assert result.total_tokens == 3_000_000
        assert result.avg_latency_ms == 7500

    def test_last_run_is_always_final_element(self):
        """last_model / last_confidence / last_run_at reflect the final run."""
        runs = [
            {
                "timestamp": "2026-04-10T08:00:00Z",
                "model_id": "model-a",
                "confidence": "high",
            },
            {
                "timestamp": "2026-04-10T12:00:00Z",
                "model_id": "model-b",
                "confidence": "medium",
            },
        ]

        result = _build_conversation_stats("conv-10", {"message_count": 2}, runs)

        assert result.last_model == "model-b"
        assert result.last_confidence == "medium"
        assert result.last_run_at == "2026-04-10T12:00:00Z"

    def test_returns_pydantic_model(self):
        """Return type is ConversationStatsResponse (Pydantic model)."""
        result = _build_conversation_stats("conv-11", {}, [])
        assert isinstance(result, ConversationStatsResponse)


# =============================================================================
# HTTP Endpoint Tests
# =============================================================================


class TestConversationStatsEndpoint:
    """Tests for GET /api/internal/conversations/{id}/stats."""

    @pytest.fixture
    def client(self):
        """Create a test client with conversations router mounted."""
        app = FastAPI()
        app.include_router(router, prefix="/api")
        return TestClient(app)

    def test_returns_stats_for_existing_conversation(self, client):
        """200 response with correct aggregated stats."""
        mock_rows = [
            {
                "conversation_id": "conv-abc",
                "message_count": 6,
                "metadata": {
                    "title": "Test Chat",
                    "analytics": {
                        "runs": [
                            {
                                "timestamp": "2026-04-10T09:00:00Z",
                                "total_tokens": 300,
                                "total_latency_ms": 1500,
                                "model_id": "gpt-4o",
                                "confidence": "medium",
                            },
                            {
                                "timestamp": "2026-04-10T10:00:00Z",
                                "total_tokens": 700,
                                "total_latency_ms": 2500,
                                "model_id": "vertex_ai/gemini-2.5-flash",
                                "confidence": "high",
                            },
                        ]
                    },
                },
            }
        ]

        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=mock_rows,
        ) as mock_query:
            resp = client.get("/api/internal/conversations/conv-abc/stats")

        assert resp.status_code == 200
        data = resp.json()
        assert data["conversation_id"] == "conv-abc"
        assert data["message_count"] == 6
        assert data["total_runs"] == 2
        assert data["total_tokens"] == 1000
        assert data["avg_latency_ms"] == 2000
        assert data["last_model"] == "vertex_ai/gemini-2.5-flash"
        assert data["last_confidence"] == "high"
        assert data["last_run_at"] == "2026-04-10T10:00:00Z"

        mock_query.assert_called_once()
        call_args = mock_query.call_args
        assert "conv-abc" in call_args.args[1]

    def test_returns_404_for_missing_conversation(self, client):
        """404 when conversation_id not found in metadata table."""
        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=[],
        ):
            resp = client.get("/api/internal/conversations/nonexistent/stats")

        assert resp.status_code == 404
        assert "not found" in resp.json()["detail"].lower()

    def test_handles_empty_metadata(self, client):
        """Conversation exists but has no analytics metadata."""
        mock_rows = [
            {
                "conversation_id": "conv-empty",
                "message_count": 2,
                "metadata": {},
            }
        ]

        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=mock_rows,
        ):
            resp = client.get("/api/internal/conversations/conv-empty/stats")

        assert resp.status_code == 200
        data = resp.json()
        assert data["total_runs"] == 0
        assert data["total_tokens"] == 0
        assert data["avg_latency_ms"] == 0
        assert data["last_model"] == ""

    def test_handles_null_metadata(self, client):
        """Conversation exists but metadata column is null."""
        mock_rows = [
            {
                "conversation_id": "conv-null",
                "message_count": 0,
                "metadata": None,
            }
        ]

        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=mock_rows,
        ):
            resp = client.get("/api/internal/conversations/conv-null/stats")

        assert resp.status_code == 200
        data = resp.json()
        assert data["total_runs"] == 0

    def test_handles_analytics_without_runs(self, client):
        """metadata.analytics exists but runs array is missing."""
        mock_rows = [
            {
                "conversation_id": "conv-no-runs",
                "message_count": 1,
                "metadata": {"analytics": {"last_execution_meta": {}}},
            }
        ]

        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=mock_rows,
        ):
            resp = client.get("/api/internal/conversations/conv-no-runs/stats")

        assert resp.status_code == 200
        data = resp.json()
        assert data["total_runs"] == 0

    def test_query_uses_correct_sql_parameter(self, client):
        """Verify the SQL query passes conversation_id as parameter."""
        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=[
                {"conversation_id": "conv-xyz", "message_count": 0, "metadata": {}}
            ],
        ) as mock_query:
            client.get("/api/internal/conversations/conv-xyz/stats")

        sql, params = mock_query.call_args.args
        assert "conversation_id" in sql.lower()
        assert "conv-xyz" in params

    def test_user_id_scoping(self, client):
        """When user_id is provided, SQL includes user_id condition."""
        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=[
                {"conversation_id": "conv-scoped", "message_count": 2, "metadata": {}}
            ],
        ) as mock_query:
            client.get(
                "/api/internal/conversations/conv-scoped/stats?user_id=user-123"
            )

        sql, params = mock_query.call_args.args
        assert "user_id = %s" in sql
        assert "conv-scoped" in params
        assert "user-123" in params

    def test_no_user_id_omits_scoping(self, client):
        """Without user_id, SQL only filters by conversation_id."""
        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=[
                {"conversation_id": "conv-no-user", "message_count": 0, "metadata": {}}
            ],
        ) as mock_query:
            client.get("/api/internal/conversations/conv-no-user/stats")

        sql, params = mock_query.call_args.args
        assert "user_id" not in sql
        assert params == ("conv-no-user",)

    def test_url_encoded_conversation_id(self, client):
        """Handles URL-encoded conversation IDs."""
        cid = "conv%20with%20spaces"

        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=[],
        ):
            resp = client.get(f"/api/internal/conversations/{cid}/stats")

        assert resp.status_code == 404

    def test_response_model_validation(self, client):
        """Response conforms to ConversationStatsResponse schema."""
        mock_rows = [
            {
                "conversation_id": "conv-schema",
                "message_count": 1,
                "metadata": {
                    "analytics": {
                        "runs": [
                            {
                                "timestamp": "2026-04-10T10:00:00Z",
                                "total_tokens": 100,
                                "total_latency_ms": 500,
                                "model_id": "test-model",
                                "confidence": "high",
                            }
                        ]
                    }
                },
            }
        ]

        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=mock_rows,
        ):
            resp = client.get("/api/internal/conversations/conv-schema/stats")

        data = resp.json()
        expected_keys = {
            "conversation_id",
            "message_count",
            "total_runs",
            "total_tokens",
            "avg_latency_ms",
            "last_model",
            "last_confidence",
            "last_run_at",
        }
        assert set(data.keys()) == expected_keys

    def test_pool_unavailable_returns_404(self, client):
        """When metadata pool is down, query_metadata returns [] → 404."""
        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=[],
        ):
            resp = client.get("/api/internal/conversations/any-id/stats")

        assert resp.status_code == 404


# =============================================================================
# _is_valid_iso_date helper
# =============================================================================


class TestIsValidIsoDate:
    """Tests for _is_valid_iso_date validation helper."""

    def test_valid_date(self):
        assert _is_valid_iso_date("2026-04-01") is True

    def test_valid_date_leap_year(self):
        assert _is_valid_iso_date("2024-02-29") is True

    def test_invalid_format_slash(self):
        assert _is_valid_iso_date("2026/04/01") is False

    def test_invalid_format_no_dash(self):
        assert _is_valid_iso_date("20260401") is False

    def test_invalid_date_month_13(self):
        assert _is_valid_iso_date("2026-13-01") is False

    def test_invalid_date_day_32(self):
        assert _is_valid_iso_date("2026-01-32") is False

    def test_invalid_non_leap_feb_29(self):
        assert _is_valid_iso_date("2026-02-29") is False

    def test_empty_string(self):
        assert _is_valid_iso_date("") is False

    def test_iso_datetime_rejected(self):
        assert _is_valid_iso_date("2026-04-01T10:00:00Z") is False

    def test_random_string(self):
        assert _is_valid_iso_date("not-a-date") is False


# =============================================================================
# A5: Date Range Filtering on list_conversations
# =============================================================================


class TestDateRangeFiltering:
    """Tests for start_date / end_date query params on list_conversations."""

    @pytest.fixture
    def client(self):
        app = FastAPI()
        app.include_router(router, prefix="/api")
        return TestClient(app)

    def test_start_date_adds_gte_condition(self, client):
        """start_date should add a >= condition with start-of-day."""
        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=[],
        ) as mock_query:
            client.get("/api/internal/conversations?user_id=u1&start_date=2026-04-01")

        sql = mock_query.call_args_list[0].args[0]
        params = mock_query.call_args_list[0].args[1]
        assert "last_activity_at >= %s" in sql
        assert "2026-04-01T00:00:00+00:00" in params

    def test_end_date_adds_lte_condition(self, client):
        """end_date should add a <= condition with end-of-day."""
        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=[],
        ) as mock_query:
            client.get("/api/internal/conversations?user_id=u1&end_date=2026-04-08")

        sql = mock_query.call_args_list[0].args[0]
        params = mock_query.call_args_list[0].args[1]
        assert "last_activity_at <= %s" in sql
        assert "2026-04-08T23:59:59.999999+00:00" in params

    def test_both_dates(self, client):
        """Both start_date and end_date should produce a bounded range."""
        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=[],
        ) as mock_query:
            client.get(
                "/api/internal/conversations?user_id=u1&start_date=2026-04-01&end_date=2026-04-08"
            )

        sql = mock_query.call_args_list[0].args[0]
        assert "last_activity_at >= %s" in sql
        assert "last_activity_at <= %s" in sql

    def test_dates_combine_with_user_id(self, client):
        """Date params should combine with user_id filter (user_id always present)."""
        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=[],
        ) as mock_query:
            client.get(
                "/api/internal/conversations?user_id=u1&start_date=2026-04-01"
            )

        first_call_sql = mock_query.call_args_list[0].args[0]
        assert "user_id = %s" in first_call_sql
        assert "last_activity_at >= %s" in first_call_sql

    def test_dates_combine_with_title_query(self, client):
        """Date params should combine with title search."""
        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=[],
        ) as mock_query:
            client.get(
                "/api/internal/conversations?user_id=u1&query=billing&start_date=2026-04-01"
            )

        sql = mock_query.call_args_list[0].args[0]
        assert "last_activity_at >= %s" in sql
        assert "ILIKE" in sql

    def test_invalid_start_date_returns_422(self, client):
        """Invalid start_date format should return 422."""
        resp = client.get("/api/internal/conversations?user_id=u1&start_date=not-a-date")
        assert resp.status_code == 422
        assert "start_date" in resp.json()["detail"]

    def test_invalid_end_date_returns_422(self, client):
        """Invalid end_date format should return 422."""
        resp = client.get("/api/internal/conversations?user_id=u1&end_date=2026/04/08")
        assert resp.status_code == 422
        assert "end_date" in resp.json()["detail"]

    def test_no_dates_works_as_before(self, client):
        """Omitting both dates should not add any date conditions."""
        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=[],
        ) as mock_query:
            client.get("/api/internal/conversations?user_id=u1")

        sql = mock_query.call_args.args[0]
        assert "last_activity_at >=" not in sql
        assert "last_activity_at <=" not in sql

    def test_user_id_required(self, client):
        """Omitting user_id returns 422 (now required)."""
        resp = client.get("/api/internal/conversations")
        assert resp.status_code == 422

    def test_empty_user_id_returns_422(self, client):
        """Empty user_id string returns 422 (min_length=1)."""
        resp = client.get("/api/internal/conversations?user_id=")
        assert resp.status_code == 422

    def test_user_id_always_in_where_clause(self, client):
        """user_id is always included in the SQL WHERE clause."""
        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=[],
        ) as mock_query:
            client.get("/api/internal/conversations?user_id=u1")

        sql = mock_query.call_args.args[0]
        params = mock_query.call_args.args[1]
        assert "user_id = %s" in sql
        assert "u1" in params

    def test_start_date_normalized_with_T00(self, client):
        """start_date gets T00:00:00+00:00 suffix for consistent semantics."""
        with patch(
            "retrieval_agent.api.routes.conversations._query_metadata",
            new_callable=AsyncMock,
            return_value=[],
        ) as mock_query:
            client.get(
                "/api/internal/conversations?user_id=u1&start_date=2026-04-01"
            )

        params = mock_query.call_args_list[0].args[1]
        assert "2026-04-01T00:00:00+00:00" in params


# =============================================================================
# _normalize_date_range helper
# =============================================================================


class TestNormalizeDateRange:
    """Tests for the shared date normalization helper."""

    def test_both_dates_utc_default(self):
        start, end = _normalize_date_range("2026-04-01", "2026-04-08")
        assert start == "2026-04-01T00:00:00+00:00"
        assert end == "2026-04-08T23:59:59.999999+00:00"

    def test_start_only(self):
        start, end = _normalize_date_range("2026-04-01", None)
        assert start == "2026-04-01T00:00:00+00:00"
        assert end is None

    def test_end_only(self):
        start, end = _normalize_date_range(None, "2026-04-08")
        assert start is None
        assert end == "2026-04-08T23:59:59.999999+00:00"

    def test_neither(self):
        start, end = _normalize_date_range(None, None)
        assert start is None
        assert end is None

    def test_explicit_utc_matches_default(self):
        default = _normalize_date_range("2026-04-15", "2026-04-15")
        explicit = _normalize_date_range("2026-04-15", "2026-04-15", tz="UTC")
        assert default == explicit

    def test_berlin_dst_active(self):
        """Apr 15 Berlin (CEST, UTC+2) → start=Apr14 22:00 UTC, end=Apr15 21:59 UTC."""
        start, end = _normalize_date_range("2026-04-15", "2026-04-15", tz="Europe/Berlin")
        assert start == "2026-04-14T22:00:00+00:00"
        assert end == "2026-04-15T21:59:59.999999+00:00"

    def test_berlin_dst_inactive(self):
        """Jan 15 Berlin (CET, UTC+1) → start=Jan14 23:00 UTC, end=Jan15 22:59 UTC."""
        start, end = _normalize_date_range("2026-01-15", "2026-01-15", tz="Europe/Berlin")
        assert start == "2026-01-14T23:00:00+00:00"
        assert end == "2026-01-15T22:59:59.999999+00:00"

    def test_new_york_dst_transition(self):
        """Nov 1 NYC (EDT→EST fall-back day). Midnight is EDT (UTC-4), end-of-day is EST (UTC-5)."""
        start, end = _normalize_date_range("2026-11-01", "2026-11-01", tz="America/New_York")
        assert start == "2026-11-01T04:00:00+00:00"
        assert end == "2026-11-02T04:59:59.999999+00:00"

    def test_tokyo_no_dst(self):
        """Tokyo (JST, UTC+9, no DST) → start=Apr14 15:00 UTC, end=Apr15 14:59 UTC."""
        start, end = _normalize_date_range("2026-04-15", "2026-04-15", tz="Asia/Tokyo")
        assert start == "2026-04-14T15:00:00+00:00"
        assert end == "2026-04-15T14:59:59.999999+00:00"

    def test_invalid_tz_falls_back_to_utc(self):
        """Invalid IANA name should silently fall back to UTC."""
        result = _normalize_date_range("2026-04-15", "2026-04-15", tz="Not/A/Zone")
        expected = _normalize_date_range("2026-04-15", "2026-04-15", tz="UTC")
        assert result == expected

    def test_empty_tz_falls_back_to_utc(self):
        """Empty string tz should fall back to UTC."""
        result = _normalize_date_range("2026-04-15", "2026-04-15", tz="")
        expected = _normalize_date_range("2026-04-15", "2026-04-15", tz="UTC")
        assert result == expected


# =============================================================================
# A7: Paginated Message Loading
# =============================================================================


class _FakeMessage:
    """Lightweight stand-in for a LangChain message object."""

    def __init__(self, msg_id: str, content: str, msg_type: str = "human"):
        self.id = msg_id
        self.content = content
        self.type = msg_type
        self.name = None

    def model_dump(self) -> dict[str, Any]:
        return {"id": self.id, "type": self.type, "content": self.content}


class _FakeCheckpointTuple:
    """Mimics the checkpoint_tuple returned by checkpointer.aget_tuple()."""

    def __init__(self, messages: list[_FakeMessage]):
        self.checkpoint = {
            "channel_values": {"messages": messages},
            "id": "ckpt-001",
            "ts": "2026-04-10T10:00:00Z",
        }
        self.metadata = {"thread_id": "t-1"}


class TestPaginatedMessages:
    """Tests for GET /api/glass-box/threads/{id}/messages."""

    @pytest.fixture
    def client(self):
        from retrieval_agent.api.routes.conversations import threads_router

        app = FastAPI()
        app.include_router(threads_router, prefix="/api")
        return TestClient(app)

    @pytest.fixture
    def sample_messages(self):
        return [_FakeMessage(f"msg-{i}", f"content-{i}") for i in range(1, 11)]

    def _mock_checkpointer(self, messages):
        """Return patches for checkpointer that return given messages."""
        ckpt = _FakeCheckpointTuple(messages)
        return [
            patch(
                "retrieval_agent.api.routes.conversations.get_checkpointer",
                return_value=AsyncMock(aget_tuple=AsyncMock(return_value=ckpt)),
            ),
            patch(
                "retrieval_agent.api.routes.conversations.create_thread_config",
                return_value={"configurable": {"thread_id": "t-1"}},
            ),
        ]

    def test_returns_all_messages_when_under_limit(self, client, sample_messages):
        """10 messages, limit=50 → returns all 10, has_more=False."""
        patches = self._mock_checkpointer(sample_messages)
        with patches[0], patches[1]:
            resp = client.get("/api/glass-box/threads/t-1/messages")

        assert resp.status_code == 200
        data = resp.json()
        assert len(data["messages"]) == 10
        assert data["has_more"] is False
        assert data["oldest_message_id"] == "msg-1"

    def test_limit_slices_from_end(self, client, sample_messages):
        """10 messages, limit=3 → returns last 3, has_more=True."""
        patches = self._mock_checkpointer(sample_messages)
        with patches[0], patches[1]:
            resp = client.get("/api/glass-box/threads/t-1/messages?limit=3")

        data = resp.json()
        assert len(data["messages"]) == 3
        assert data["has_more"] is True
        assert data["messages"][0]["id"] == "msg-8"
        assert data["messages"][2]["id"] == "msg-10"
        assert data["oldest_message_id"] == "msg-8"

    def test_before_cursor_excludes_newer(self, client, sample_messages):
        """before=msg-8 → only messages before msg-8 are considered."""
        patches = self._mock_checkpointer(sample_messages)
        with patches[0], patches[1]:
            resp = client.get(
                "/api/glass-box/threads/t-1/messages?before=msg-8&limit=3"
            )

        data = resp.json()
        assert len(data["messages"]) == 3
        ids = [m["id"] for m in data["messages"]]
        assert ids == ["msg-5", "msg-6", "msg-7"]
        assert data["has_more"] is True

    def test_before_first_message_returns_empty(self, client, sample_messages):
        """before=msg-1 → no messages before it → empty."""
        patches = self._mock_checkpointer(sample_messages)
        with patches[0], patches[1]:
            resp = client.get("/api/glass-box/threads/t-1/messages?before=msg-1")

        data = resp.json()
        assert len(data["messages"]) == 0
        assert data["has_more"] is False
        assert data["oldest_message_id"] is None

    def test_before_unknown_id_returns_all(self, client, sample_messages):
        """before=unknown-id → cursor not found → treats as len(msgs)."""
        patches = self._mock_checkpointer(sample_messages)
        with patches[0], patches[1]:
            resp = client.get(
                "/api/glass-box/threads/t-1/messages?before=nonexistent"
            )

        data = resp.json()
        assert len(data["messages"]) == 10

    def test_empty_thread_returns_empty(self, client):
        """Thread with no messages → empty array."""
        patches = self._mock_checkpointer([])
        with patches[0], patches[1]:
            resp = client.get("/api/glass-box/threads/t-1/messages")

        data = resp.json()
        assert data["messages"] == []
        assert data["has_more"] is False
        assert data["oldest_message_id"] is None

    def test_404_for_unknown_thread(self, client):
        """Non-existent thread → 404."""
        with (
            patch(
                "retrieval_agent.api.routes.conversations.get_checkpointer",
                return_value=AsyncMock(
                    aget_tuple=AsyncMock(return_value=None)
                ),
            ),
            patch(
                "retrieval_agent.api.routes.conversations.create_thread_config",
                return_value={"configurable": {"thread_id": "nope"}},
            ),
        ):
            resp = client.get("/api/glass-box/threads/nope/messages")

        assert resp.status_code == 404

    def test_503_when_checkpointer_not_initialized(self, client):
        """Checkpointer not ready → 503."""
        with patch(
            "retrieval_agent.api.routes.conversations.get_checkpointer",
            side_effect=RuntimeError("not initialized"),
        ):
            resp = client.get("/api/glass-box/threads/t-1/messages")

        assert resp.status_code == 503

    def test_system_reflect_messages_filtered(self, client):
        """Internal system_reflect messages should be stripped out."""
        from retrieval_agent.graph.nodes.reflect import CHECKPOINT_MSG_NAME

        msgs = [
            _FakeMessage("msg-1", "hello"),
            _FakeMessage("msg-2", "reflect-internal"),
            _FakeMessage("msg-3", "answer"),
        ]
        msgs[1].name = CHECKPOINT_MSG_NAME

        patches = self._mock_checkpointer(msgs)
        with patches[0], patches[1]:
            resp = client.get("/api/glass-box/threads/t-1/messages")

        data = resp.json()
        ids = [m["id"] for m in data["messages"]]
        assert "msg-2" not in ids
        assert len(data["messages"]) == 2

    def test_response_shape(self, client, sample_messages):
        """Response must have messages, has_more, oldest_message_id keys."""
        patches = self._mock_checkpointer(sample_messages)
        with patches[0], patches[1]:
            resp = client.get("/api/glass-box/threads/t-1/messages")

        assert set(resp.json().keys()) == {"messages", "has_more", "oldest_message_id"}

    def test_limit_boundary_exact_match(self, client):
        """Exactly limit messages → has_more=False."""
        msgs = [_FakeMessage(f"msg-{i}", f"c-{i}") for i in range(1, 6)]
        patches = self._mock_checkpointer(msgs)
        with patches[0], patches[1]:
            resp = client.get("/api/glass-box/threads/t-1/messages?limit=5")

        data = resp.json()
        assert len(data["messages"]) == 5
        assert data["has_more"] is False
