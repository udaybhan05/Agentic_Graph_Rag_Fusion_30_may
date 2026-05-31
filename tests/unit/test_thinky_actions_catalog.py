"""Unit tests for ``ThinkyActionsCatalog``.

Focus on the diff-and-notify semantics (L5): adds / removes / changes
are emitted to listeners exactly once per refresh, and a refresh
failure leaves the previous snapshot intact. The HTTP layer is
stubbed out via the ``ThinkyActionsClient._get_client`` hook (same
pattern used by ``test_thinky_actions_client.py``).
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from retrieval_agent.core import thinky_actions_client as ta_client_module
from retrieval_agent.core.correlation import set_correlation_id
from retrieval_agent.core.thinky_actions_catalog import (
    ThinkyActionsCatalog,
    _diff_catalog,
    reset_catalog,
)
from retrieval_agent.core.thinky_actions_client import ThinkyActionsClient
from retrieval_agent.core.thinky_actions_models import SkillDescriptor


def _response(status: int, body: Any) -> httpx.Response:
    import json as _json

    content = _json.dumps(body).encode("utf-8") if body is not None else b""
    return httpx.Response(
        status_code=status,
        content=content,
        request=httpx.Request("GET", "http://thinky.local/api/v1/skills"),
        headers={"content-type": "application/json"},
    )


class _StubAsyncClient:
    def __init__(self, queue: list[httpx.Response | Exception]) -> None:
        self._queue = list(queue)
        self.calls = 0

    async def request(self, *args: Any, **kwargs: Any) -> httpx.Response:
        self.calls += 1
        nxt = self._queue.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def _patch_client_response_queue(
    monkeypatch: pytest.MonkeyPatch,
    client: ThinkyActionsClient,
    stub: _StubAsyncClient,
) -> None:
    async def _fake_get(self: ThinkyActionsClient) -> Any:
        return stub

    monkeypatch.setattr(ThinkyActionsClient, "_get_client", _fake_get)

    async def _fake_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(ta_client_module.asyncio, "sleep", _fake_sleep)


@pytest.fixture(autouse=True)
def _reset_catalog_singleton() -> None:
    """Catalog is a module-level singleton; clear between tests."""
    reset_catalog()
    yield
    reset_catalog()


def _skill(
    skill_id: str,
    *,
    slash: str | None = None,
    short: str = "",
    visibility: str = "public",
) -> dict[str, Any]:
    return {
        "id": skill_id,
        "display_name": skill_id.replace("-", " ").title(),
        "short_description": short or f"Synthetic {skill_id}.",
        "slash_command": slash,
        "visibility": visibility,
    }


# ---------------------------------------------------------------------------
# Diff helper
# ---------------------------------------------------------------------------


def test_diff_emits_added_removed_and_changed_skills() -> None:
    old = {
        "a": SkillDescriptor(id="a", display_name="A", short_description="old"),
        "b": SkillDescriptor(id="b", display_name="B", short_description="same"),
    }
    new = {
        # "a" short_description drifted → changed
        "a": SkillDescriptor(id="a", display_name="A", short_description="new"),
        # "b" unchanged
        "b": SkillDescriptor(id="b", display_name="B", short_description="same"),
        # "c" is brand new
        "c": SkillDescriptor(id="c", display_name="C", short_description="fresh"),
    }
    # "d" disappeared
    old["d"] = SkillDescriptor(id="d", display_name="D", short_description="gone")

    added, removed, changed = _diff_catalog(old, new)

    assert [s.id for s in added] == ["c"]
    assert removed == ["d"]
    assert [s.id for s in changed] == ["a"]


def test_diff_ignores_latency_and_idempotent_drift() -> None:
    """expected_latency_ms drift alone must not rebuild a tool binding."""
    old = {
        "a": SkillDescriptor(
            id="a",
            display_name="A",
            short_description="same",
            expected_latency_ms=10_000,
            idempotent=False,
        ),
    }
    new = {
        "a": SkillDescriptor(
            id="a",
            display_name="A",
            short_description="same",
            expected_latency_ms=30_000,
            idempotent=True,
        ),
    }
    added, removed, changed = _diff_catalog(old, new)
    assert added == []
    assert removed == []
    assert changed == []


# ---------------------------------------------------------------------------
# Bootstrap behaviour
# ---------------------------------------------------------------------------


async def test_initialize_populates_cache_and_marks_initialised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_correlation_id("req_init")
    client = ThinkyActionsClient(base_url="http://thinky.local", proxy_secret="s")
    catalog = ThinkyActionsCatalog(client=client)
    stub = _StubAsyncClient([_response(200, [_skill("deck", slash="/create-deck")])])
    _patch_client_response_queue(monkeypatch, client, stub)

    await catalog.initialize(refresh_interval_seconds=60)

    assert catalog.is_initialized is True
    assert len(catalog.all_skills()) == 1
    assert catalog.find_by_slash("/create-deck") is not None
    assert catalog.last_refreshed_at > 0


async def test_initialize_soft_fails_and_registers_zero_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bootstrap failure must NOT raise — register zero skills, keep agent alive."""
    set_correlation_id("req_init_fail")
    client = ThinkyActionsClient(base_url="http://thinky.local", proxy_secret="s")
    catalog = ThinkyActionsCatalog(client=client)
    stub = _StubAsyncClient([_response(500, "boom")])
    _patch_client_response_queue(monkeypatch, client, stub)

    await catalog.initialize()

    assert catalog.is_initialized is True
    assert catalog.all_skills() == []


# ---------------------------------------------------------------------------
# Refresh → listener diffing
# ---------------------------------------------------------------------------


async def test_refresh_fires_listener_with_diffed_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_correlation_id("req_refresh")
    client = ThinkyActionsClient(base_url="http://thinky.local", proxy_secret="s")
    catalog = ThinkyActionsCatalog(client=client)
    stub = _StubAsyncClient(
        [
            _response(200, [_skill("deck"), _skill("html")]),
            _response(
                200,
                [
                    _skill("deck", short="REVISED"),
                    _skill("fresh"),
                ],
            ),
        ]
    )
    _patch_client_response_queue(monkeypatch, client, stub)

    await catalog.initialize(refresh_interval_seconds=1)

    events: list[tuple[list[str], list[str], list[str]]] = []

    def _listener(change: Any) -> None:
        added, removed, changed = change
        events.append(([s.id for s in added], list(removed), [s.id for s in changed]))

    catalog.add_listener(_listener)

    await catalog.refresh_once()

    assert events == [(["fresh"], ["html"], ["deck"])]


async def test_refresh_failure_preserves_previous_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_correlation_id("req_refresh_fail")
    client = ThinkyActionsClient(base_url="http://thinky.local", proxy_secret="s")
    catalog = ThinkyActionsCatalog(client=client)
    stub = _StubAsyncClient(
        [
            _response(200, [_skill("deck")]),
            _response(502, "boom"),
        ]
    )
    _patch_client_response_queue(monkeypatch, client, stub)

    await catalog.initialize()

    events: list[Any] = []
    catalog.add_listener(lambda ev: events.append(ev))

    await catalog.refresh_once()

    # Previous snapshot intact, no listener fired
    assert [s.id for s in catalog.all_skills()] == ["deck"]
    assert events == []


async def test_find_by_slash_is_case_insensitive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_correlation_id("req_slash_lookup")
    client = ThinkyActionsClient(base_url="http://thinky.local", proxy_secret="s")
    catalog = ThinkyActionsCatalog(client=client)
    stub = _StubAsyncClient([_response(200, [_skill("deck", slash="/CreateDeck")])])
    _patch_client_response_queue(monkeypatch, client, stub)

    await catalog.initialize()

    assert catalog.find_by_slash("/createdeck") is not None
    assert catalog.find_by_slash("/CREATEDECK") is not None
    assert catalog.find_by_slash("/missing") is None
