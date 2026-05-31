"""Unit tests for ``ThinkyActionsClient``.

Covers the locked retry / header / envelope contract:

* ``X-Thinky-Secret`` is attached on every request when configured.
* ``X-Correlation-ID`` is read from the ContextVar, never minted, and
  ``X-Thinky-Run-Id`` is minted per call.
* ``list_skills()`` parses valid payloads, soft-fails on malformed
  entries (log + skip), and surfaces transport errors as
  ``ThinkyActionsError``.
* ``execute_lra()`` propagates headers, body fields, and returns a
  parsed ``ActionResult`` on success.
* Retries: exactly ONE pre-flight retry on ``ConnectError`` /
  ``ConnectTimeout``, NO retries on 4xx / 5xx (per the locked contract
  with the Thinky Actions team).
* Open upstream circuit breaker (``503`` with marker body) collapses
  to a single attempt with ``code="circuit_breaker_open"``.

Matches the house stub-client pattern used by
``test_http_client_retry.py``; respx is available as a dev dep but not
adopted in the suite.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from retrieval_agent.core import thinky_actions_client as ta_client_module
from retrieval_agent.core.correlation import set_correlation_id
from retrieval_agent.core.thinky_actions_client import (
    ThinkyActionsClient,
    ThinkyActionsError,
)
from retrieval_agent.core.thinky_actions_models import ActionResult, SkillDescriptor
from retrieval_agent.core.types import is_failure, is_success


def _response(status: int, body: Any) -> httpx.Response:
    """Build an ``httpx.Response`` matching the path LRA actually calls.

    The attached Request is synthetic — we never route it through real
    I/O — but including it keeps ``response.text`` and ``response.json``
    behaving exactly as they would against the live service.
    """
    if isinstance(body, (dict, list)):
        import json as _json

        content = _json.dumps(body).encode("utf-8")
    else:
        content = str(body).encode("utf-8")
    return httpx.Response(
        status_code=status,
        content=content,
        request=httpx.Request("POST", "http://thinky.local/api/v1/execute_lra"),
        headers={"content-type": "application/json"},
    )


class _StubAsyncClient:
    """Minimal stub: record each request and serve a queued response."""

    def __init__(self, responses: list[httpx.Response | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def request(
        self,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> httpx.Response:
        if not self._responses:  # pragma: no cover — test misconfigured
            raise AssertionError("stub exhausted; enqueue more responses")
        self.calls.append(
            {"method": method, "url": url, "headers": kwargs.get("headers") or {}}
            | {k: kwargs[k] for k in ("json", "params") if k in kwargs}
        )
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def _patch_client(
    monkeypatch: pytest.MonkeyPatch,
    client: ThinkyActionsClient,
    stub: _StubAsyncClient,
) -> None:
    async def _fake_get(self: ThinkyActionsClient) -> Any:
        return stub

    monkeypatch.setattr(ThinkyActionsClient, "_get_client", _fake_get)
    # Collapse backoff so retry tests don't waste half a second on sleep.
    recorded: list[float] = []

    async def _fake_sleep(seconds: float) -> None:
        recorded.append(seconds)

    monkeypatch.setattr(ta_client_module.asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(client, "_sleep_log", recorded, raising=False)


def _build_client(**kwargs: Any) -> ThinkyActionsClient:
    return ThinkyActionsClient(
        base_url="http://thinky.local",
        proxy_secret="s3cret",
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Header / auth contract
# ---------------------------------------------------------------------------


async def test_list_skills_sends_auth_and_correlation_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_correlation_id("req_corr_123")
    client = _build_client()
    stub = _StubAsyncClient([_response(200, [])])
    _patch_client(monkeypatch, client, stub)

    result = await client.list_skills()

    assert is_success(result)
    assert stub.calls[0]["method"] == "GET"
    assert stub.calls[0]["url"] == "/api/v1/skills"
    headers = stub.calls[0]["headers"]
    assert headers["X-Thinky-Secret"] == "s3cret"
    assert headers["X-Correlation-ID"] == "req_corr_123"
    # Fresh run-id per call
    assert headers["X-Thinky-Run-Id"]
    assert "X-Thinky-Model-Override" not in headers, (
        "model-override is benchmarking-only and must never be attached"
    )


async def test_execute_lra_sends_user_id_header_and_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_correlation_id("req_corr_exec")
    client = _build_client()
    stub = _StubAsyncClient(
        [
            _response(
                200,
                {
                    "status": "success",
                    "action_run_id": "cid_123",
                    "latency_ms": 42,
                },
            )
        ]
    )
    _patch_client(monkeypatch, client, stub)

    result = await client.execute_lra(
        skill="html-presentation",
        prompt="make a deck",
        conversation_id="cid_123",
        content="bullet list",
        params={"style": "corporate"},
        retrieval_context={"docs": [{"id": "a"}]},
        budget_ms=15000,
        user_id="user-42",
    )

    assert is_success(result)
    action = result.value
    assert isinstance(action, ActionResult)
    assert action.status == "success"
    assert action.action_run_id == "cid_123"

    headers = stub.calls[0]["headers"]
    body = stub.calls[0]["json"]
    assert headers["X-User-ID"] == "user-42"
    assert headers["X-Correlation-ID"] == "req_corr_exec"
    assert body["skill"] == "html-presentation"
    assert body["prompt"] == "make a deck"
    assert body["conversation_id"] == "cid_123"
    assert body["content"] == "bullet list"
    assert body["params"] == {"style": "corporate"}
    assert body["retrieval_context"] == {"docs": [{"id": "a"}]}
    assert body["budget_ms"] == 15000


async def test_list_skills_parses_descriptors_and_skips_bad_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_correlation_id("req_list")
    client = _build_client()
    stub = _StubAsyncClient(
        [
            _response(
                200,
                [
                    {
                        "id": "ok-skill",
                        "display_name": "OK",
                        "short_description": "A working skill.",
                        "slash_command": "/ok",
                    },
                    # Missing mandatory fields — must be skipped, not fatal.
                    {"display_name": "broken"},
                ],
            )
        ]
    )
    _patch_client(monkeypatch, client, stub)

    result = await client.list_skills()

    assert is_success(result)
    skills = result.value
    assert len(skills) == 1
    assert skills[0].id == "ok-skill"
    assert isinstance(skills[0], SkillDescriptor)


# ---------------------------------------------------------------------------
# Retry policy
# ---------------------------------------------------------------------------


async def test_connect_error_retries_exactly_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_correlation_id("req_retry")
    client = _build_client()
    request = httpx.Request("GET", "http://thinky.local/api/v1/skills")
    connect_err = httpx.ConnectError("boom", request=request)
    stub = _StubAsyncClient([connect_err, _response(200, [])])
    _patch_client(monkeypatch, client, stub)

    result = await client.list_skills()

    assert is_success(result)
    # Two HTTP attempts: the initial call (raises ConnectError) and the
    # single retry that succeeds. Locked contract is exactly one retry.
    assert len(stub.calls) == 2
    # Both attempts share the same run-id — retrying is the same logical
    # call, not a new one. The FE / Thinky Actions logs treat this as one
    # action_run_id (de-dup on the upstream side).
    run_ids = {call["headers"].get("X-Thinky-Run-Id") for call in stub.calls}
    assert len(run_ids) == 1, "retry must preserve X-Thinky-Run-Id for dedup"


async def test_connect_error_surfaces_after_one_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_correlation_id("req_retry_hard")
    client = _build_client()
    request = httpx.Request("GET", "http://thinky.local/api/v1/skills")
    err1 = httpx.ConnectError("boom1", request=request)
    err2 = httpx.ConnectTimeout("boom2", request=request)
    stub = _StubAsyncClient([err1, err2])
    _patch_client(monkeypatch, client, stub)

    result = await client.list_skills()

    assert is_failure(result)
    assert result.error.code == "connect_error"
    assert result.error.retry_safe is True


async def test_4xx_is_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_correlation_id("req_4xx")
    client = _build_client()
    stub = _StubAsyncClient([_response(404, {"detail": "Skill not found"})])
    _patch_client(monkeypatch, client, stub)

    result = await client.execute_lra(
        skill="missing",
        prompt="x",
        conversation_id="cid",
    )

    assert is_failure(result)
    assert result.error.code == "http_404"
    assert len(stub.calls) == 1


async def test_5xx_is_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_correlation_id("req_5xx")
    client = _build_client()
    stub = _StubAsyncClient([_response(502, "upstream boom")])
    _patch_client(monkeypatch, client, stub)

    result = await client.list_skills()

    assert is_failure(result)
    assert result.error.code == "http_502"
    assert len(stub.calls) == 1, "5xx is fail-fast per locked contract"


async def test_circuit_breaker_open_503_fails_fast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_correlation_id("req_breaker")
    client = _build_client()
    breaker_body = '{"error":"Service Unavailable","detail":"circuit breaker is open"}'
    stub = _StubAsyncClient([_response(503, breaker_body)])
    _patch_client(monkeypatch, client, stub)

    result = await client.list_skills()

    assert is_failure(result)
    assert result.error.code == "circuit_breaker_open"
    assert len(stub.calls) == 1


async def test_non_json_body_surfaces_as_invalid_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_correlation_id("req_bad_json")
    client = _build_client()
    stub = _StubAsyncClient([_response(200, "not json, at all")])
    _patch_client(monkeypatch, client, stub)

    result = await client.list_skills()

    assert is_failure(result)
    assert result.error.code == "invalid_response"


async def test_error_envelope_is_structured() -> None:
    """``ThinkyActionsError`` is a frozen dataclass with stable fields."""
    err = ThinkyActionsError(code="x", message="y", status_code=418)
    assert err.code == "x"
    assert err.message == "y"
    assert err.status_code == 418
    assert err.retry_safe is False
