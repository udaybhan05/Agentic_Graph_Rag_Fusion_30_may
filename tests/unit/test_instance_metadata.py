"""Unit tests for instance metadata failure diagnostics."""

from __future__ import annotations

from typing import Any

import pytest
from structlog.testing import capture_logs

from retrieval_agent.core.instance_metadata import InstanceMetadataStore
from retrieval_agent.core.types import Failure, Success


class TestDynamicFetchFailureContext:
    """Tests for dynamic metadata fetch failure context enrichment."""

    def test_http_failure_includes_status_fields(self) -> None:
        """HTTP failures should include code, name, phrase, and detail."""
        store = InstanceMetadataStore()

        context = store._dynamic_fetch_failure_context("HTTP 503: upstream unavailable")

        assert context["failure_kind"] == "http_status"
        assert context["status_code"] == 503
        assert context["status_name"] == "SERVICE_UNAVAILABLE"
        assert context["status_phrase"] == "Service Unavailable"
        assert context["error_detail"] == "upstream unavailable"
        assert context["error"] == "HTTP 503: upstream unavailable"

    def test_request_failure_classified_without_http_status(self) -> None:
        """Request errors should be classified without status metadata."""
        store = InstanceMetadataStore()

        context = store._dynamic_fetch_failure_context(
            "Request failed: [Errno 8] nodename nor servname provided, or not known"
        )

        assert context["failure_kind"] == "request_error"
        assert "status_code" not in context
        assert "status_name" not in context
        assert "status_phrase" not in context
        assert context["error_detail"] == "[Errno 8] nodename nor servname provided, or not known"

    def test_unknown_failure_classification(self) -> None:
        """Unknown error formats should be marked as unknown."""
        store = InstanceMetadataStore()

        context = store._dynamic_fetch_failure_context("boom")

        assert context["failure_kind"] == "unknown"
        assert context["error"] == "boom"
        assert "status_code" not in context
        assert "error_detail" not in context


class _FakeClient:
    """Async context-manager stub matching KnowledgeBaseClient shape."""

    def __init__(
        self,
        *,
        categories: Success[Any] | Failure[str],
        static: Success[Any] | Failure[str],
        base_url: str = "http://fake-akb:8000",
    ) -> None:
        self._categories = categories
        self._static = static
        self.base_url = base_url

    async def get_categories(self) -> Success[Any] | Failure[str]:
        return self._categories

    async def get_static_schema(self) -> Success[Any] | Failure[str]:
        return self._static


class TestFetchStaticWarnings:
    """Ensure schema-fetch anomalies leave an audit trail.

    A silent empty schema is what caused the "Lars Bloch" graph-search
    outage: the planner emitted a sentinel Cypher, the executor returned
    one row, and nothing in the logs hinted that the static schema had
    never loaded.  These tests pin the warning signals so the next proxy
    / auth drift surfaces at startup instead of at query time.
    """

    @pytest.mark.asyncio
    async def test_static_fetch_failure_emits_warning(self) -> None:
        store = InstanceMetadataStore()
        client = _FakeClient(
            categories=Success(["AKB"]),
            static=Failure("HTTP 404: Not Found"),
        )

        with capture_logs() as logs:
            data = await store._fetch_static(client)

        assert data.graph == {}
        events = {entry["event"] for entry in logs}
        assert "instance_metadata_static_schema_fetch_failed" in events
        assert "instance_metadata_static_schema_empty" in events
        fail_entry = next(
            e for e in logs if e["event"] == "instance_metadata_static_schema_fetch_failed"
        )
        assert fail_entry["status_code"] == 404

    @pytest.mark.asyncio
    async def test_static_fetch_success_with_empty_payload_still_warns(self) -> None:
        store = InstanceMetadataStore()
        client = _FakeClient(
            categories=Success(["AKB"]),
            static=Success({}),
        )

        with capture_logs() as logs:
            data = await store._fetch_static(client)

        assert data.graph == {}
        events = {entry["event"] for entry in logs}
        assert "instance_metadata_static_schema_empty" in events
        assert "instance_metadata_static_schema_fetch_failed" not in events

    @pytest.mark.asyncio
    async def test_non_empty_schema_does_not_warn(self) -> None:
        store = InstanceMetadataStore()
        client = _FakeClient(
            categories=Success(["AKB"]),
            static=Success(
                {
                    "graph": {"node_labels": [{"label": "Person"}]},
                    "relational": {},
                    "vector": {},
                    "strategy": "x",
                }
            ),
        )

        with capture_logs() as logs:
            data = await store._fetch_static(client)

        assert data.graph
        events = {entry["event"] for entry in logs}
        assert "instance_metadata_static_schema_empty" not in events
        assert "instance_metadata_static_schema_fetch_failed" not in events

    @pytest.mark.asyncio
    async def test_categories_failure_warns_but_does_not_block_schema(self) -> None:
        store = InstanceMetadataStore()
        client = _FakeClient(
            categories=Failure("HTTP 401: Unauthorized"),
            static=Success({"graph": {"node_labels": [{"label": "Person"}]}}),
        )

        with capture_logs() as logs:
            data = await store._fetch_static(client)

        assert data.graph
        events = {entry["event"] for entry in logs}
        assert "instance_metadata_categories_fetch_failed" in events
