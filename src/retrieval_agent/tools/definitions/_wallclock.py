"""Per-tool wall-clock guard for AKB-bound retrieval tools.

Bounds the entire tool invocation (including any internal LLM calls,
NL→Cypher repair loops, parallel sub-fetches, and HTTP retries) so that
a single misbehaving upstream cannot hold a user turn hostage.

Returns a structured error string (so the agent can adapt) instead of
raising, on the principle that the LLM's reflection step handles a
clean error gracefully but a raised exception bubbles all the way up
and aborts the entire turn.

Substep instrumentation
-----------------------
Tools that want to break down where their wall-clock budget went can
wrap individual phases with ``substep(name)`` (a context manager). The
wallclock helper installs a contextvar-backed timing dict at entry; on
both the success path (via ``get_substep_timings``) and the timeout
path (folded into the ``tool_wallclock_timeout`` log line) the per-step
breakdown is emitted, so a 30 s timeout no longer reads as "30 003 ms,
???" — it reads as "nl_to_cypher_generation 27 800 ms, initial_execution
2 100 ms" or whichever substeps actually burned the budget.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import time
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import structlog

logger = structlog.get_logger()


# Healthy graph_search p99 ≈ 20 s (multiple LLM-planned candidates +
# repair loop + AKB roundtrips). 30 s leaves comfortable headroom while
# still killing pathological retry chains (which historically reached
# 90–110 s on a circuit-broken upstream).
DEFAULT_TOOL_WALLCLOCK_SECONDS: float = 30.0


# ContextVar holding the active timing dict. ``None`` means we're outside
# a ``with_wallclock`` scope, in which case ``substep`` is a no-op so
# helpers stay safely callable from unit tests / direct invocations.
_SUBSTEP_TIMINGS: contextvars.ContextVar[dict[str, float] | None] = contextvars.ContextVar(
    "tool_wallclock_substep_timings", default=None
)


def get_substep_timings() -> dict[str, float]:
    """Snapshot the substep timings recorded so far in the current
    ``with_wallclock`` scope.

    Returns an empty dict when called outside a wall-clock scope (so
    callers can unconditionally fold it into a log line).
    """
    timings = _SUBSTEP_TIMINGS.get()
    return dict(timings) if timings is not None else {}


@contextlib.contextmanager
def substep(name: str) -> Iterator[None]:
    """Record elapsed_ms for the wrapped block under ``name``.

    No-op when called outside a ``with_wallclock`` scope. Repeating the
    same ``name`` accumulates (so ``initial_execution`` + ``fallback_execution``
    can be tracked separately, or a loop body can add up). Unhandled
    exceptions inside the block do NOT prevent the timing from being
    recorded — it's measured in a ``finally``.
    """
    timings = _SUBSTEP_TIMINGS.get()
    if timings is None:
        yield
        return
    start = time.perf_counter()
    try:
        yield
    finally:
        elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
        timings[name] = round(timings.get(name, 0.0) + elapsed_ms, 1)


async def with_wallclock(
    coro_factory: Callable[[], Awaitable[str]],
    *,
    tool_name: str,
    timeout_seconds: float = DEFAULT_TOOL_WALLCLOCK_SECONDS,
    log_extra: dict[str, Any] | None = None,
) -> str:
    """Run ``coro_factory()`` with a wall-clock cap.

    Args:
        coro_factory: Zero-arg callable that returns the tool coroutine.
            Wrapping in a factory (vs. taking a coroutine directly) makes
            it explicit that the coroutine is created inside the timeout
            scope so any cleanup it owns runs under the same deadline.
        tool_name: Identifier used in the timeout log line.
        timeout_seconds: Upper bound for the entire tool invocation.
        log_extra: Optional structured fields added to the timeout log.

    Returns:
        Either the tool's normal string output, or a clean error string
        on timeout. The agent's reflection step treats the error string
        as a regular tool result and routes accordingly.

    Side effects:
        Installs a ``substep`` timing dict via contextvar so the inner
        coroutine can break down where its budget went. The dict is
        always emitted on the timeout log line; success-path tools can
        pull it via ``get_substep_timings()`` for their own log.
    """
    timings: dict[str, float] = {}
    token = _SUBSTEP_TIMINGS.set(timings)
    start = time.perf_counter()
    try:
        return await asyncio.wait_for(coro_factory(), timeout=timeout_seconds)
    except TimeoutError:
        elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
        logger.warning(
            "tool_wallclock_timeout",
            tool_name=tool_name,
            timeout_seconds=timeout_seconds,
            elapsed_ms=elapsed_ms,
            substep_timings_ms=dict(timings),
            **(log_extra or {}),
        )
        return (
            f"Tool '{tool_name}' timed out after {timeout_seconds:.0f}s. "
            "The upstream knowledge base did not respond within the "
            "wall-clock budget. Try a narrower query, switch retrieval "
            "method, or proceed with the information already gathered."
        )
    finally:
        _SUBSTEP_TIMINGS.reset(token)
