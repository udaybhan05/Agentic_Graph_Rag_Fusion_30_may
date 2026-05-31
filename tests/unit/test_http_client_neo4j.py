"""Unit tests for ``KnowledgeBaseClient.search_neo4j`` response handling.

Covers the Batch A changes: ``X-Debug-Metadata`` is on by default, AKB
``warnings`` and ``metadata.query_executed`` are surfaced as structured
logs, and the raw payload is still returned untouched to the caller.
"""

from __future__ import annotations

from typing import Any

import pytest

from retrieval_agent.core.http_client import KnowledgeBaseClient
from retrieval_agent.core.types import Success


class _FakeResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload


async def _build_client() -> KnowledgeBaseClient:
    return KnowledgeBaseClient(base_url="http://akb.local", user_id="u1")


@pytest.mark.asyncio
async def test_search_neo4j_sends_debug_metadata_header_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = await _build_client()

    captured: dict[str, Any] = {}

    async def fake_request(
        self: KnowledgeBaseClient,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> _FakeResponse:
        captured["method"] = method
        captured["url"] = url
        captured["headers"] = kwargs.get("headers")
        return _FakeResponse({"results": [], "metadata": {}, "warnings": None})

    monkeypatch.setattr(KnowledgeBaseClient, "_request_with_retry", fake_request)

    result = await client.search_neo4j(cypher="MATCH (n) RETURN n", mode="cypher", limit=5)

    assert isinstance(result, Success)
    assert captured["headers"] == {"X-Debug-Metadata": "true"}


@pytest.mark.asyncio
async def test_search_neo4j_can_disable_debug_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = await _build_client()

    captured: dict[str, Any] = {}

    async def fake_request(
        self: KnowledgeBaseClient,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> _FakeResponse:
        captured["headers"] = kwargs.get("headers")
        return _FakeResponse({"results": []})

    monkeypatch.setattr(KnowledgeBaseClient, "_request_with_retry", fake_request)

    await client.search_neo4j(
        cypher="MATCH (n) RETURN n",
        mode="cypher",
        debug_metadata=False,
    )

    assert captured["headers"] is None


@pytest.mark.asyncio
async def test_search_neo4j_surfaces_warnings_via_structlog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = await _build_client()

    async def fake_request(
        self: KnowledgeBaseClient,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> _FakeResponse:
        return _FakeResponse(
            {
                "results": [],
                "metadata": {"query_executed": "MATCH (n) RETURN n LIMIT 100"},
                "warnings": ["slow_query: 2100ms exceeded p95"],
            }
        )

    monkeypatch.setattr(KnowledgeBaseClient, "_request_with_retry", fake_request)

    captured_events: list[tuple[str, dict[str, Any]]] = []

    from retrieval_agent.core import http_client as http_client_module

    original_logger = http_client_module.logger

    class _RecordingLogger:
        def warning(self, event: str, **kwargs: Any) -> None:
            captured_events.append((event, kwargs))

        def info(self, event: str, **kwargs: Any) -> None:
            captured_events.append((event, kwargs))

        def error(self, event: str, **kwargs: Any) -> None:
            captured_events.append((event, kwargs))

        def debug(self, event: str, **kwargs: Any) -> None:
            captured_events.append((event, kwargs))

    monkeypatch.setattr(http_client_module, "logger", _RecordingLogger())
    try:
        result = await client.search_neo4j(cypher="MATCH (n) RETURN n", mode="cypher")
    finally:
        monkeypatch.setattr(http_client_module, "logger", original_logger)

    assert isinstance(result, Success)
    assert result.value["warnings"] == ["slow_query: 2100ms exceeded p95"]

    warning_events = [e for e in captured_events if e[0] == "neo4j_search_warnings"]
    assert len(warning_events) == 1
    assert warning_events[0][1]["warnings"] == ["slow_query: 2100ms exceeded p95"]
    assert warning_events[0][1]["query_executed"].startswith("MATCH (n) RETURN n")

    complete_events = [e for e in captured_events if e[0] == "neo4j_search_complete"]
    assert len(complete_events) == 1
    assert complete_events[0][1]["query_executed"].startswith("MATCH (n) RETURN n")


@pytest.mark.asyncio
async def test_search_neo4j_scrubs_string_literals_before_logging(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PII in Cypher string literals must be replaced with ``'?'`` before logs."""
    client = await _build_client()

    async def fake_request(
        self: KnowledgeBaseClient,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> _FakeResponse:
        return _FakeResponse(
            {
                "results": [],
                "metadata": {
                    "query_executed": (
                        "MATCH (e:Employee) WHERE e.name = 'Lars Bloch' "
                        "OR e.email = \"lars@example.com\" RETURN e LIMIT 5"
                    )
                },
                "warnings": ["slow_query: 2100ms"],
            }
        )

    monkeypatch.setattr(KnowledgeBaseClient, "_request_with_retry", fake_request)

    captured_events: list[tuple[str, dict[str, Any]]] = []

    from retrieval_agent.core import http_client as http_client_module

    class _RecordingLogger:
        def warning(self, event: str, **kwargs: Any) -> None:
            captured_events.append((event, kwargs))

        def info(self, event: str, **kwargs: Any) -> None:
            captured_events.append((event, kwargs))

        def error(self, event: str, **kwargs: Any) -> None:
            captured_events.append((event, kwargs))

        def debug(self, event: str, **kwargs: Any) -> None:
            captured_events.append((event, kwargs))

    original_logger = http_client_module.logger
    monkeypatch.setattr(http_client_module, "logger", _RecordingLogger())
    try:
        await client.search_neo4j(
            cypher="MATCH (e:Employee) WHERE e.name = 'Lars Bloch' RETURN e",
            mode="cypher",
        )
    finally:
        monkeypatch.setattr(http_client_module, "logger", original_logger)

    complete = next(e for e in captured_events if e[0] == "neo4j_search_complete")
    executed = complete[1]["query_executed"]
    assert "'Lars Bloch'" not in executed
    assert "lars@example.com" not in executed
    assert "'?'" in executed
    # Shape is preserved for triage value.
    assert executed.startswith("MATCH (e:Employee)")


@pytest.mark.asyncio
async def test_search_neo4j_returns_payload_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = await _build_client()

    payload = {
        "results": [{"raw_columns": {"id": "1"}}],
        "metadata": {"query_executed": "MATCH (n) RETURN n"},
        "warnings": None,
    }

    async def fake_request(
        self: KnowledgeBaseClient,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> _FakeResponse:
        return _FakeResponse(payload)

    monkeypatch.setattr(KnowledgeBaseClient, "_request_with_retry", fake_request)

    result = await client.search_neo4j(cypher="MATCH (n) RETURN n", mode="cypher")

    assert isinstance(result, Success)
    assert result.value is payload
