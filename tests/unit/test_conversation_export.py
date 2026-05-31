"""Tests for GET /api/internal/conversations/export (A6)."""

from __future__ import annotations

import csv
import io
import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from retrieval_agent.api.routes.export import (
    _is_valid_iso_date,
    _row_to_export_entry,
    router,
)


# =============================================================================
# Pure function tests
# =============================================================================


class TestRowToExportEntry:
    """Tests for _row_to_export_entry — combines a metadata row with messages."""

    def test_single_row_with_messages(self):
        row = {
            "conversation_id": "c-1",
            "created_at": "2026-04-10",
            "metadata": {"title": "Test"},
        }
        messages = [{"role": "human", "content": "hi", "timestamp": ""}]

        result = _row_to_export_entry(row, messages)

        assert result["conversation_id"] == "c-1"
        assert result["title"] == "Test"
        assert len(result["messages"]) == 1

    def test_empty_messages(self):
        row = {
            "conversation_id": "c-2",
            "created_at": "2026-04-10",
            "metadata": {"title": "No msgs"},
        }

        result = _row_to_export_entry(row, [])

        assert result["messages"] == []

    def test_null_metadata_defaults_title(self):
        row = {"conversation_id": "c-3", "created_at": None, "metadata": None}

        result = _row_to_export_entry(row, [])

        assert result["title"] == "Untitled"
        assert result["created_at"] == ""


class TestExportDateValidation:
    """Tests for _is_valid_iso_date used in export endpoint."""

    def test_valid_date(self):
        assert _is_valid_iso_date("2026-04-01") is True

    def test_invalid_format(self):
        assert _is_valid_iso_date("not-a-date") is False

    def test_iso_datetime_rejected(self):
        assert _is_valid_iso_date("2026-04-01T10:00:00Z") is False


# =============================================================================
# HTTP Endpoint Tests
# =============================================================================


class TestExportEndpoint:
    """Tests for GET /api/internal/conversations/export."""

    @pytest.fixture
    def client(self):
        app = FastAPI()
        app.include_router(router, prefix="/api")
        return TestClient(app)

    def _patch_deps(
        self,
        metadata_rows: list[dict[str, Any]],
        checkpoint_messages: dict[str, Any] | None = None,
    ):
        """Return context managers for mocking metadata query + checkpointer."""
        mock_ckpt = AsyncMock()

        if checkpoint_messages is None:
            mock_ckpt.aget_tuple = AsyncMock(return_value=None)
        else:
            class _FakeTuple:
                def __init__(self, msgs: dict[str, Any]):
                    self.checkpoint = {"channel_values": msgs}

            mock_ckpt.aget_tuple = AsyncMock(
                return_value=_FakeTuple(checkpoint_messages)
            )

        return (
            patch(
                "retrieval_agent.api.routes.export._query_metadata",
                new_callable=AsyncMock,
                return_value=metadata_rows,
            ),
            patch(
                "retrieval_agent.api.routes.export.get_checkpointer",
                return_value=mock_ckpt,
            ),
        )

    def test_requires_user_id(self, client):
        """user_id is mandatory — omitting it returns 422."""
        resp = client.get("/api/internal/conversations/export")
        assert resp.status_code == 422

    def test_invalid_format_returns_422(self, client):
        """format must be 'json' or 'csv'."""
        p1, p2 = self._patch_deps([])
        with p1, p2:
            resp = client.get(
                "/api/internal/conversations/export?user_id=u1&format=xml"
            )
        assert resp.status_code == 422

    def test_json_export_empty(self, client):
        """No conversations → empty JSON array."""
        p1, p2 = self._patch_deps([])
        with p1, p2:
            resp = client.get(
                "/api/internal/conversations/export?user_id=u1&format=json"
            )

        assert resp.status_code == 200
        assert resp.headers["content-type"] == "application/json"
        assert "attachment" in resp.headers.get("content-disposition", "")
        data = json.loads(resp.text)
        assert data == []

    def test_csv_export_empty(self, client):
        """No conversations → CSV with header only."""
        p1, p2 = self._patch_deps([])
        with p1, p2:
            resp = client.get(
                "/api/internal/conversations/export?user_id=u1&format=csv"
            )

        assert resp.status_code == 200
        assert "text/csv" in resp.headers["content-type"]
        reader = csv.reader(io.StringIO(resp.text))
        rows = list(reader)
        assert len(rows) == 1  # header only

    def test_json_export_with_conversations(self, client):
        """JSON export includes conversation metadata (messages require checkpoint)."""
        rows = [
            {
                "conversation_id": "c-1",
                "created_at": "2026-04-10",
                "metadata": {"title": "Test Chat"},
            }
        ]
        p1, p2 = self._patch_deps(rows)
        with p1, p2:
            resp = client.get(
                "/api/internal/conversations/export?user_id=u1"
            )

        data = json.loads(resp.text)
        assert len(data) == 1
        assert data[0]["conversation_id"] == "c-1"
        assert data[0]["title"] == "Test Chat"

    def test_date_filters_passed_to_query(self, client):
        """start_date and end_date are included in the SQL query with normalized bounds."""
        p1, p2 = self._patch_deps([])
        with p1 as mock_query, p2:
            client.get(
                "/api/internal/conversations/export"
                "?user_id=u1&start_date=2026-04-01&end_date=2026-04-08"
            )

        sql = mock_query.call_args.args[0]
        params = mock_query.call_args.args[1]
        assert "last_activity_at >= %s" in sql
        assert "last_activity_at <= %s" in sql
        assert "2026-04-01T00:00:00+00:00" in params
        assert "2026-04-08T23:59:59.999999+00:00" in params

    def test_invalid_start_date_returns_422(self, client):
        """Invalid start_date format returns 422."""
        p1, p2 = self._patch_deps([])
        with p1, p2:
            resp = client.get(
                "/api/internal/conversations/export?user_id=u1&start_date=bad"
            )
        assert resp.status_code == 422
        assert "start_date" in resp.json()["detail"]

    def test_invalid_end_date_returns_422(self, client):
        """Invalid end_date format returns 422."""
        p1, p2 = self._patch_deps([])
        with p1, p2:
            resp = client.get(
                "/api/internal/conversations/export?user_id=u1&end_date=2026/04/08"
            )
        assert resp.status_code == 422
        assert "end_date" in resp.json()["detail"]

    def test_inverted_date_range_returns_422(self, client):
        """start_date > end_date returns 422."""
        p1, p2 = self._patch_deps([])
        with p1, p2:
            resp = client.get(
                "/api/internal/conversations/export"
                "?user_id=u1&start_date=2026-04-10&end_date=2026-04-01"
            )
        assert resp.status_code == 422
        assert "must not be after" in resp.json()["detail"]

    def test_content_disposition_has_filename(self, client):
        """Response must include a timestamped filename."""
        p1, p2 = self._patch_deps([])
        with p1, p2:
            resp = client.get(
                "/api/internal/conversations/export?user_id=u1&format=json"
            )

        cd = resp.headers.get("content-disposition", "")
        assert "conversations_" in cd
        assert ".json" in cd

    def test_csv_content_disposition(self, client):
        """CSV response has .csv filename."""
        p1, p2 = self._patch_deps([])
        with p1, p2:
            resp = client.get(
                "/api/internal/conversations/export?user_id=u1&format=csv"
            )

        cd = resp.headers.get("content-disposition", "")
        assert ".csv" in cd

    def test_503_when_checkpointer_unavailable(self, client):
        """Returns 503 when checkpointer not initialized."""
        with (
            patch(
                "retrieval_agent.api.routes.export._query_metadata",
                new_callable=AsyncMock,
                return_value=[],
            ),
            patch(
                "retrieval_agent.api.routes.export.get_checkpointer",
                side_effect=RuntimeError("not ready"),
            ),
        ):
            resp = client.get(
                "/api/internal/conversations/export?user_id=u1"
            )

        assert resp.status_code == 503

    def test_default_format_is_json(self, client):
        """Omitting format defaults to JSON."""
        p1, p2 = self._patch_deps([])
        with p1, p2:
            resp = client.get(
                "/api/internal/conversations/export?user_id=u1"
            )

        assert resp.headers["content-type"] == "application/json"
