"""Unit tests for ``KnowledgeBaseClient._request_with_retry`` policy.

Covers the cascade-hardening changes:

* Open upstream circuit breaker (``HTTP 503`` carrying
  ``"circuit breaker is open"``) is treated as fail-fast: a single attempt,
  no retries, dedicated structured log line.
* Other 5xx errors are bounded by ``max_5xx_retries`` (default 1) so a
  struggling upstream gets at most one extra chance instead of three.
* Network/connection errors (``httpx.RequestError``) keep the generous
  ``max_retries`` budget — those are typically transient.
* 4xx still raise immediately (no retries) — caller/agent must adapt.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from retrieval_agent.core.http_client import (
    _CIRCUIT_BREAKER_OPEN_MARKER,
    KnowledgeBaseClient,
    _is_circuit_breaker_open,
)

_BREAKER_BODY = (
    '{"error":"Service Unavailable","detail":"Service \'akb\' is unavailable: '
    "Instance 'akb-emagine-default' circuit breaker is open\","
    '"service":"akb","reason":"breaker"}'
)


async def _build_client() -> KnowledgeBaseClient:
    return KnowledgeBaseClient(base_url="http://akb.local", user_id="u1")


def _make_response(status: int, body: str) -> httpx.Response:
    return httpx.Response(
        status_code=status,
        content=body.encode("utf-8"),
        request=httpx.Request("POST", "http://akb.local/api/v1/retrieval/graph-search"),
    )


def test_circuit_breaker_marker_detected_case_insensitive() -> None:
    response = _make_response(503, _BREAKER_BODY.upper())
    assert _is_circuit_breaker_open(response)


def test_circuit_breaker_marker_absent_when_body_unrelated() -> None:
    response = _make_response(503, '{"error":"Service Unavailable"}')
    assert not _is_circuit_breaker_open(response)


def test_breaker_marker_constant_matches_real_proxy_body() -> None:
    """Sanity: marker must match what thinky-proxy actually emits.

    Locks the contract: any future change to the marker string also
    needs the agreed change in thinky-proxy or the fail-fast path
    silently regresses to the old retry-storm behaviour.
    """
    assert _CIRCUIT_BREAKER_OPEN_MARKER in _BREAKER_BODY.lower()


@pytest.mark.asyncio
async def test_request_failfasts_on_open_circuit_breaker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """503 with breaker body → one attempt, raises, no sleep, no retry log."""
    client = await _build_client()

    attempts = 0

    class _StubAsyncClient:
        async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return _make_response(503, _BREAKER_BODY)

    async def _fake_get_client(self: KnowledgeBaseClient) -> Any:
        return _StubAsyncClient()

    monkeypatch.setattr(KnowledgeBaseClient, "_get_client", _fake_get_client)

    sleep_calls: list[float] = []

    async def _fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)

    from retrieval_agent.core import http_client as http_client_module

    monkeypatch.setattr(http_client_module.asyncio, "sleep", _fake_sleep)

    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        await client._request_with_retry("POST", "/api/v1/retrieval/graph-search")

    assert exc_info.value.response.status_code == 503
    assert attempts == 1, "breaker fail-fast must skip retries entirely"
    assert sleep_calls == [], "no backoff sleep on breaker fail-fast"


@pytest.mark.asyncio
async def test_request_retries_5xx_at_most_max_5xx_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Generic 500 → at most max_5xx_retries+1 attempts (default = 2)."""
    client = await _build_client()

    attempts = 0

    class _StubAsyncClient:
        async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return _make_response(500, '{"error":"boom"}')

    async def _fake_get_client(self: KnowledgeBaseClient) -> Any:
        return _StubAsyncClient()

    async def _fake_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(KnowledgeBaseClient, "_get_client", _fake_get_client)
    from retrieval_agent.core import http_client as http_client_module

    monkeypatch.setattr(http_client_module.asyncio, "sleep", _fake_sleep)

    with pytest.raises(httpx.HTTPStatusError):
        await client._request_with_retry("POST", "/api/v1/retrieval/graph-search")

    # Default max_5xx_retries=1 → initial attempt + 1 retry = 2 total.
    assert attempts == client._max_5xx_retries + 1


@pytest.mark.asyncio
async def test_request_does_not_retry_4xx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = await _build_client()

    attempts = 0

    class _StubAsyncClient:
        async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return _make_response(422, '{"error":"validation"}')

    async def _fake_get_client(self: KnowledgeBaseClient) -> Any:
        return _StubAsyncClient()

    monkeypatch.setattr(KnowledgeBaseClient, "_get_client", _fake_get_client)

    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        await client._request_with_retry("POST", "/api/v1/retrieval/graph-search")

    assert exc_info.value.response.status_code == 422
    assert attempts == 1


@pytest.mark.asyncio
async def test_request_retries_request_errors_with_max_retries_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``httpx.RequestError`` keeps the generous ``max_retries`` budget."""
    client = await _build_client()

    attempts = 0

    class _StubAsyncClient:
        async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            raise httpx.ConnectError("dns lookup failed")

    async def _fake_get_client(self: KnowledgeBaseClient) -> Any:
        return _StubAsyncClient()

    async def _fake_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(KnowledgeBaseClient, "_get_client", _fake_get_client)
    from retrieval_agent.core import http_client as http_client_module

    monkeypatch.setattr(http_client_module.asyncio, "sleep", _fake_sleep)

    with pytest.raises(httpx.RequestError):
        await client._request_with_retry("POST", "/api/v1/retrieval/graph-search")

    # Initial attempt + max_retries.
    assert attempts == client._max_retries + 1


@pytest.mark.asyncio
async def test_failfast_emits_dedicated_log(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The breaker fail-fast path must emit ``request_circuit_breaker_open_failfast``."""
    client = await _build_client()

    class _StubAsyncClient:
        async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
            return _make_response(503, _BREAKER_BODY)

    async def _fake_get_client(self: KnowledgeBaseClient) -> Any:
        return _StubAsyncClient()

    monkeypatch.setattr(KnowledgeBaseClient, "_get_client", _fake_get_client)

    captured: list[tuple[str, dict[str, Any]]] = []

    from retrieval_agent.core import http_client as http_client_module

    class _RecordingLogger:
        def warning(self, event: str, **kwargs: Any) -> None:
            captured.append((event, kwargs))

        def info(self, event: str, **kwargs: Any) -> None: ...
        def error(self, event: str, **kwargs: Any) -> None: ...
        def debug(self, event: str, **kwargs: Any) -> None: ...

    monkeypatch.setattr(http_client_module, "logger", _RecordingLogger())

    with pytest.raises(httpx.HTTPStatusError):
        await client._request_with_retry("POST", "/api/v1/retrieval/graph-search")

    failfast_logs = [e for e in captured if e[0] == "request_circuit_breaker_open_failfast"]
    assert len(failfast_logs) == 1
    assert failfast_logs[0][1]["status_code"] == 503
    # Critical: the legacy ``request_retry`` log must NOT fire on this path.
    retry_logs = [e for e in captured if e[0] == "request_retry"]
    assert retry_logs == []
