"""Tests for the feedback endpoint and run_id → span_id cache."""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from retrieval_agent.api.routes.feedback import (
    FeedbackRequest,
    _run_span_cache,
    get_span_for_run,
    record_run_span,
)


@pytest.fixture(autouse=True)
def _clear_cache():
    """Clear the TTL cache before each test."""
    _run_span_cache.clear()
    yield
    _run_span_cache.clear()


def _ownership_pass(*_args, **_kwargs):
    """Mock _query_metadata returning a row (ownership passes)."""
    return [{"1": 1}]


def _ownership_fail(*_args, **_kwargs):
    """Mock _query_metadata returning empty (ownership fails)."""
    return []


class TestRunSpanCache:
    """Tests for the run_id → span_id TTL cache."""

    def test_record_and_retrieve(self):
        """Should store and retrieve run_id → span_id mapping."""
        record_run_span("run-1", "span-abc")
        assert get_span_for_run("run-1") == "span-abc"

    def test_returns_none_for_unknown_run(self):
        """Should return None for an unrecorded run_id."""
        assert get_span_for_run("unknown-run") is None

    def test_overwrites_existing_entry(self):
        """Should overwrite if same run_id is recorded again."""
        record_run_span("run-1", "span-old")
        record_run_span("run-1", "span-new")
        assert get_span_for_run("run-1") == "span-new"

    def test_multiple_entries(self):
        """Should handle multiple distinct run_id → span_id pairs."""
        record_run_span("run-a", "span-1")
        record_run_span("run-b", "span-2")
        record_run_span("run-c", "span-3")
        assert get_span_for_run("run-a") == "span-1"
        assert get_span_for_run("run-b") == "span-2"
        assert get_span_for_run("run-c") == "span-3"


class TestFeedbackRequest:
    """Tests for FeedbackRequest validation."""

    def test_valid_thumbs_up(self):
        """Should accept valid thumbs_up request with user_id."""
        req = FeedbackRequest(
            thread_id="t-1",
            message_id="m-1",
            run_id="r-1",
            user_id="user-1",
            feedback_type="thumbs_up",
        )
        assert req.feedback_type == "thumbs_up"
        assert req.explanation == ""
        assert req.user_id == "user-1"

    def test_valid_thumbs_down_with_explanation(self):
        """Should accept thumbs_down with explanation."""
        req = FeedbackRequest(
            thread_id="t-1",
            message_id="m-1",
            run_id="r-1",
            user_id="user-1",
            feedback_type="thumbs_down",
            explanation="Incorrect info",
        )
        assert req.feedback_type == "thumbs_down"
        assert req.explanation == "Incorrect info"

    def test_rejects_invalid_feedback_type(self):
        """Should reject invalid feedback_type values."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            FeedbackRequest(
                thread_id="t-1",
                message_id="m-1",
                run_id="r-1",
                user_id="user-1",
                feedback_type="neutral",
            )

    def test_rejects_missing_user_id(self):
        """Should reject request without user_id."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            FeedbackRequest(
                thread_id="t-1",
                message_id="m-1",
                run_id="r-1",
                feedback_type="thumbs_up",
            )

    def test_rejects_empty_user_id(self):
        """Should reject empty user_id (min_length=1)."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            FeedbackRequest(
                thread_id="t-1",
                message_id="m-1",
                run_id="r-1",
                user_id="",
                feedback_type="thumbs_up",
            )


class TestFeedbackEndpoint:
    """Tests for POST /api/glass-box/feedback."""

    @pytest.fixture
    def client(self):
        """Create a test client with the feedback router mounted."""
        from fastapi import FastAPI

        from retrieval_agent.api.routes.feedback import router

        app = FastAPI()
        app.include_router(router, prefix="/api")
        return TestClient(app)

    def test_successful_thumbs_up(self, client):
        """Should accept thumbs_up and return feedback_id."""
        record_run_span("run-123", "span-abc")

        with (
            patch(
                "retrieval_agent.api.routes.feedback.add_annotation",
                return_value=True,
            ) as mock_ann,
            patch(
                "retrieval_agent.api.routes.feedback._query_metadata",
                new_callable=AsyncMock,
                side_effect=_ownership_pass,
            ),
        ):
            resp = client.post(
                "/api/glass-box/feedback",
                json={
                    "thread_id": "t-1",
                    "message_id": "m-1",
                    "run_id": "run-123",
                    "user_id": "user-1",
                    "feedback_type": "thumbs_up",
                },
            )

        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert "feedback_id" in data

        mock_ann.assert_called_once()
        call_kwargs = mock_ann.call_args.kwargs
        assert call_kwargs["span_id"] == "span-abc"
        assert call_kwargs["label"] == "thumbs_up"
        assert call_kwargs["score"] == 1.0
        assert call_kwargs["annotator_kind"] == "HUMAN"
        assert call_kwargs["metadata"]["user_id"] == "user-1"

    def test_successful_thumbs_down(self, client):
        """Should accept thumbs_down with score 0.0."""
        record_run_span("run-456", "span-def")

        with (
            patch(
                "retrieval_agent.api.routes.feedback.add_annotation",
                return_value=True,
            ) as mock_ann,
            patch(
                "retrieval_agent.api.routes.feedback._query_metadata",
                new_callable=AsyncMock,
                side_effect=_ownership_pass,
            ),
        ):
            resp = client.post(
                "/api/glass-box/feedback",
                json={
                    "thread_id": "t-1",
                    "message_id": "m-1",
                    "run_id": "run-456",
                    "user_id": "user-1",
                    "feedback_type": "thumbs_down",
                    "explanation": "Bad answer",
                },
            )

        assert resp.status_code == 200
        call_kwargs = mock_ann.call_args.kwargs
        assert call_kwargs["score"] == 0.0
        assert call_kwargs["explanation"] == "Bad answer"
        assert call_kwargs["metadata"]["thread_id"] == "t-1"
        assert call_kwargs["metadata"]["message_id"] == "m-1"

    def test_403_when_user_does_not_own_thread(self, client):
        """Should return 403 when thread_id is not owned by user_id."""
        record_run_span("run-steal", "span-steal")

        with patch(
            "retrieval_agent.api.routes.feedback._query_metadata",
            new_callable=AsyncMock,
            side_effect=_ownership_fail,
        ):
            resp = client.post(
                "/api/glass-box/feedback",
                json={
                    "thread_id": "t-other",
                    "message_id": "m-1",
                    "run_id": "run-steal",
                    "user_id": "attacker",
                    "feedback_type": "thumbs_up",
                },
            )

        assert resp.status_code == 403
        assert "not found or not owned" in resp.json()["detail"].lower()

    def test_404_for_unknown_run_id(self, client):
        """Should return 404 when run_id is not in cache."""
        with patch(
            "retrieval_agent.api.routes.feedback._query_metadata",
            new_callable=AsyncMock,
            side_effect=_ownership_pass,
        ):
            resp = client.post(
                "/api/glass-box/feedback",
                json={
                    "thread_id": "t-1",
                    "message_id": "m-1",
                    "run_id": "nonexistent-run",
                    "user_id": "user-1",
                    "feedback_type": "thumbs_up",
                },
            )

        assert resp.status_code == 404
        assert "not found" in resp.json()["detail"].lower()

    def test_422_for_invalid_feedback_type(self, client):
        """Should return 422 for invalid feedback_type."""
        record_run_span("run-valid", "span-valid")

        resp = client.post(
            "/api/glass-box/feedback",
            json={
                "thread_id": "t-1",
                "message_id": "m-1",
                "run_id": "run-valid",
                "user_id": "user-1",
                "feedback_type": "neutral",
            },
        )
        assert resp.status_code == 422

    def test_422_for_missing_required_fields(self, client):
        """Should return 422 when required fields are missing."""
        resp = client.post(
            "/api/glass-box/feedback",
            json={
                "feedback_type": "thumbs_up",
            },
        )
        assert resp.status_code == 422

    def test_422_for_missing_user_id(self, client):
        """Should return 422 when user_id is missing."""
        record_run_span("run-no-user", "span-no-user")

        resp = client.post(
            "/api/glass-box/feedback",
            json={
                "thread_id": "t-1",
                "message_id": "m-1",
                "run_id": "run-no-user",
                "feedback_type": "thumbs_up",
            },
        )
        assert resp.status_code == 422

    def test_feedback_works_when_phoenix_unavailable(self, client):
        """Should still return 200 even if Phoenix annotation fails."""
        record_run_span("run-nophoenix", "span-nophoenix")

        with (
            patch(
                "retrieval_agent.api.routes.feedback.add_annotation",
                return_value=False,
            ),
            patch(
                "retrieval_agent.api.routes.feedback._query_metadata",
                new_callable=AsyncMock,
                side_effect=_ownership_pass,
            ),
        ):
            resp = client.post(
                "/api/glass-box/feedback",
                json={
                    "thread_id": "t-1",
                    "message_id": "m-1",
                    "run_id": "run-nophoenix",
                    "user_id": "user-1",
                    "feedback_type": "thumbs_up",
                },
            )

        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

    def test_span_id_path_skips_run_cache_lookup(self, client):
        """Direct span_id (durable: read from message ``additional_kwargs``)
        annotates the span without ever touching the run_id TTL cache —
        feedback works on history-reloaded prior turns regardless of
        TTL expiration or worker restart."""
        with (
            patch(
                "retrieval_agent.api.routes.feedback.add_annotation",
                return_value=True,
            ) as mock_ann,
            patch(
                "retrieval_agent.api.routes.feedback._query_metadata",
                new_callable=AsyncMock,
                side_effect=_ownership_pass,
            ),
        ):
            resp = client.post(
                "/api/glass-box/feedback",
                json={
                    "thread_id": "t-1",
                    "message_id": "m-1",
                    "span_id": "span-direct-from-msg",
                    "user_id": "user-1",
                    "feedback_type": "thumbs_up",
                },
            )

        assert resp.status_code == 200
        assert mock_ann.call_args.kwargs["span_id"] == "span-direct-from-msg"

    def test_span_id_preferred_when_both_provided(self, client):
        """Live conversations may have BOTH run_id (cache) and span_id
        (sidecar) — prefer span_id since it's the durable path."""
        record_run_span("run-cached", "span-from-cache")

        with (
            patch(
                "retrieval_agent.api.routes.feedback.add_annotation",
                return_value=True,
            ) as mock_ann,
            patch(
                "retrieval_agent.api.routes.feedback._query_metadata",
                new_callable=AsyncMock,
                side_effect=_ownership_pass,
            ),
        ):
            resp = client.post(
                "/api/glass-box/feedback",
                json={
                    "thread_id": "t-1",
                    "message_id": "m-1",
                    "run_id": "run-cached",
                    "span_id": "span-from-sidecar",
                    "user_id": "user-1",
                    "feedback_type": "thumbs_up",
                },
            )

        assert resp.status_code == 200
        # span_id wins over the cached span — sidecar is authoritative.
        assert mock_ann.call_args.kwargs["span_id"] == "span-from-sidecar"

    def test_400_when_neither_run_id_nor_span_id_provided(self, client):
        """Reject with a clear 400 — old 404 was confusing for callers
        that simply forgot both fields."""
        with patch(
            "retrieval_agent.api.routes.feedback._query_metadata",
            new_callable=AsyncMock,
            side_effect=_ownership_pass,
        ):
            resp = client.post(
                "/api/glass-box/feedback",
                json={
                    "thread_id": "t-1",
                    "message_id": "m-1",
                    "user_id": "user-1",
                    "feedback_type": "thumbs_up",
                },
            )

        assert resp.status_code == 400
        assert "span_id" in resp.json()["detail"]
