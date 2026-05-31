"""Tests for the per-tool wall-clock guard (`_wallclock.with_wallclock`).

The guard wraps any AKB-bound tool coroutine and bounds its total
runtime so a single misbehaving upstream cannot hold the whole agent
turn hostage. On timeout it returns a structured error string (not a
raised exception) so the agent's reflection step can route around it.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from retrieval_agent.tools.definitions import _wallclock
from retrieval_agent.tools.definitions._wallclock import (
    DEFAULT_TOOL_WALLCLOCK_SECONDS,
    get_substep_timings,
    substep,
    with_wallclock,
)


@pytest.mark.asyncio
async def test_returns_inner_value_when_under_budget() -> None:
    async def _ok() -> str:
        return "graph_search OK"

    result = await with_wallclock(_ok, tool_name="graph_search", timeout_seconds=1.0)
    assert result == "graph_search OK"


@pytest.mark.asyncio
async def test_returns_structured_error_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A coroutine slower than the cap returns the timeout sentinel string."""
    captured: list[tuple[str, dict[str, Any]]] = []

    class _RecordingLogger:
        def warning(self, event: str, **kwargs: Any) -> None:
            captured.append((event, kwargs))

    monkeypatch.setattr(_wallclock, "logger", _RecordingLogger())

    async def _slow() -> str:
        await asyncio.sleep(0.5)
        return "should not reach here"

    result = await with_wallclock(
        _slow,
        tool_name="emagine_graph_search",
        timeout_seconds=0.05,
        log_extra={"query": "phillip"},
    )

    assert "Tool 'emagine_graph_search' timed out" in result
    assert "0s" in result  # timeout value is rendered

    timeout_events = [e for e in captured if e[0] == "tool_wallclock_timeout"]
    assert len(timeout_events) == 1
    payload = timeout_events[0][1]
    assert payload["tool_name"] == "emagine_graph_search"
    assert payload["timeout_seconds"] == 0.05
    assert payload["query"] == "phillip"  # log_extra propagated
    assert payload["elapsed_ms"] >= 50


@pytest.mark.asyncio
async def test_default_budget_is_30_seconds() -> None:
    """Lock the default to 30 s — changing it has user-visible effects."""
    assert DEFAULT_TOOL_WALLCLOCK_SECONDS == 30.0


# ─── substep instrumentation (H-4) ────────────────────────────────────────


@pytest.mark.asyncio
async def test_substep_records_named_phase_and_surfaces_via_getter() -> None:
    """``substep`` accumulates per-phase timings inside a wallclock scope
    and ``get_substep_timings`` returns them on the success path."""
    captured: dict[str, float] | None = None

    async def _inner() -> str:
        nonlocal captured
        with substep("planning"):
            await asyncio.sleep(0.02)
        with substep("execution"):
            await asyncio.sleep(0.03)
        captured = get_substep_timings()
        return "ok"

    result = await with_wallclock(_inner, tool_name="t", timeout_seconds=1.0)
    assert result == "ok"
    assert captured is not None
    assert set(captured) == {"planning", "execution"}
    assert captured["planning"] >= 20
    assert captured["execution"] >= 30


@pytest.mark.asyncio
async def test_substep_repeated_name_accumulates() -> None:
    """Repeating the same substep name (e.g. multiple Neo4j round-trips)
    accumulates so the breakdown stays meaningful."""
    snapshot: dict[str, float] | None = None

    async def _inner() -> str:
        nonlocal snapshot
        for _ in range(3):
            with substep("execution"):
                await asyncio.sleep(0.01)
        snapshot = get_substep_timings()
        return "ok"

    await with_wallclock(_inner, tool_name="t", timeout_seconds=1.0)
    assert snapshot is not None
    assert snapshot["execution"] >= 30  # ≥ 3 × 10ms


@pytest.mark.asyncio
async def test_substep_outside_wallclock_is_no_op() -> None:
    """``substep`` and ``get_substep_timings`` must be safe to call
    outside a ``with_wallclock`` scope (unit tests, direct invocations).
    """
    # No exception, no timing recorded.
    with substep("foo"):
        await asyncio.sleep(0.001)
    assert get_substep_timings() == {}


@pytest.mark.asyncio
async def test_timeout_log_carries_substep_breakdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 30 s timeout that previously read as ``elapsed_ms: 30 003`` must
    now carry the per-substep breakdown so on-call can see WHICH phase
    burned the budget."""
    captured: list[tuple[str, dict[str, Any]]] = []

    class _RecordingLogger:
        def warning(self, event: str, **kwargs: Any) -> None:
            captured.append((event, kwargs))

    monkeypatch.setattr(_wallclock, "logger", _RecordingLogger())

    async def _slow() -> str:
        with substep("planning"):
            await asyncio.sleep(0.02)
        with substep("blocked_on_neo4j"):
            await asyncio.sleep(1.0)  # past the cap
        return "should not reach"

    result = await with_wallclock(_slow, tool_name="graph_search", timeout_seconds=0.05)
    assert "timed out" in result

    [(_, payload)] = [e for e in captured if e[0] == "tool_wallclock_timeout"]
    timings = payload["substep_timings_ms"]
    # The completed first phase made it into the breakdown.
    assert "planning" in timings
    assert timings["planning"] >= 20
    # The phase still in flight when the cap fires also reports its
    # elapsed time — ``asyncio.wait_for``'s CancelledError unwinds the
    # ``with`` block, which records the partial elapsed in ``finally``.
    # That's exactly the diagnostic we want: a 30 s timeout that reads
    # "planning 200 ms, blocked_on_neo4j 29 800 ms" pinpoints the slow
    # phase, vs the previous opaque "elapsed_ms: 30 003".
    assert "blocked_on_neo4j" in timings
    assert timings["blocked_on_neo4j"] > 0


@pytest.mark.asyncio
async def test_substep_records_even_when_inner_raises() -> None:
    """Timing is recorded in a ``finally`` so an exception inside the
    block still produces a measurement."""
    snapshot: dict[str, float] | None = None

    async def _inner() -> str:
        nonlocal snapshot
        try:
            with substep("buggy"):
                await asyncio.sleep(0.01)
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        snapshot = get_substep_timings()
        return "ok"

    await with_wallclock(_inner, tool_name="t", timeout_seconds=1.0)
    assert snapshot is not None
    assert snapshot["buggy"] >= 10
