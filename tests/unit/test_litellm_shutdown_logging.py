"""Unit tests for ``server._stop_litellm_logging_worker`` log-level routing.

The helper drains LiteLLM's ``GLOBAL_LOGGING_WORKER`` during FastAPI
lifespan shutdown. Three observable shapes:

1. ``TimeoutError`` — capped wait elapsed → WARNING.
2. ``RuntimeError("Event loop is closed")`` — the known shutdown-race
   fingerprint emitted by ``task.cancel()`` calling ``loop.call_soon``
   on a closing loop. Expected; should be DEBUG (not ERROR), so it
   doesn't burn an alert-worthy log line on every gunicorn worker
   recycle (~once per 5199 requests via ``max_requests``).
3. Any other ``Exception`` (or differently-shaped ``RuntimeError``) —
   genuine breakage we want to surface → ``logger.exception`` (ERROR).

The previous code lumped (2) and (3) together as ERROR, drowning real
failures in expected-shutdown noise.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from retrieval_agent.server import _stop_litellm_logging_worker


class _RecordingLogger:
    """Captures (level, event, kwargs) tuples for assertion."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def debug(self, event: str, **kw: Any) -> None:
        self.calls.append(("debug", event, kw))

    def info(self, event: str, **kw: Any) -> None:
        self.calls.append(("info", event, kw))

    def warning(self, event: str, **kw: Any) -> None:
        self.calls.append(("warning", event, kw))

    def exception(self, event: str, **kw: Any) -> None:
        self.calls.append(("exception", event, kw))


@pytest.fixture
def recording_logger(monkeypatch: pytest.MonkeyPatch) -> _RecordingLogger:
    """Replace ``server.logger`` with a capturing fake."""
    fake = _RecordingLogger()
    from retrieval_agent import server as server_mod

    monkeypatch.setattr(server_mod, "logger", fake)
    return fake


def _patch_worker(stop_side_effect: BaseException | None = None) -> Any:
    """Build a context manager that swaps GLOBAL_LOGGING_WORKER.stop().

    When ``stop_side_effect`` is None the stop coroutine resolves cleanly.
    Otherwise it raises the provided exception.
    """
    worker = MagicMock()
    if stop_side_effect is None:
        worker.stop = AsyncMock()
    else:
        worker.stop = AsyncMock(side_effect=stop_side_effect)
    # The helper does ``from litellm.litellm_core_utils.logging_worker
    # import GLOBAL_LOGGING_WORKER`` inside the function body, so we
    # patch that module-level binding.
    return patch(
        "litellm.litellm_core_utils.logging_worker.GLOBAL_LOGGING_WORKER",
        worker,
    )


@pytest.mark.asyncio
async def test_clean_stop_emits_no_warn_or_error(recording_logger) -> None:
    with _patch_worker(stop_side_effect=None):
        await _stop_litellm_logging_worker(timeout=1.0)
    levels = {lvl for lvl, _, _ in recording_logger.calls}
    assert "warning" not in levels
    assert "exception" not in levels


@pytest.mark.asyncio
async def test_event_loop_closed_runtime_error_logs_at_debug(
    recording_logger,
) -> None:
    """The known shutdown-race shape demotes to DEBUG."""
    with _patch_worker(
        stop_side_effect=RuntimeError("Event loop is closed"),
    ):
        await _stop_litellm_logging_worker(timeout=1.0)

    debug_events = [c for c in recording_logger.calls if c[0] == "debug"]
    exception_events = [c for c in recording_logger.calls if c[0] == "exception"]
    assert any(ev == "litellm_logging_worker_stop_loop_closed" for _, ev, _ in debug_events)
    assert exception_events == [], (
        "Expected the known shutdown-race RuntimeError to demote to DEBUG, "
        "not ERROR (otherwise we burn an alert-worthy line on every "
        "gunicorn worker recycle)."
    )


@pytest.mark.asyncio
async def test_other_runtime_error_still_logs_at_error(
    recording_logger,
) -> None:
    """A differently-shaped RuntimeError is genuine breakage → ERROR."""
    with _patch_worker(stop_side_effect=RuntimeError("totally different problem")):
        await _stop_litellm_logging_worker(timeout=1.0)

    exception_events = [c for c in recording_logger.calls if c[0] == "exception"]
    assert any(ev == "litellm_logging_worker_stop_failed" for _, ev, _ in exception_events)


@pytest.mark.asyncio
async def test_non_runtime_exception_still_logs_at_error(
    recording_logger,
) -> None:
    """ValueError / ConnectionError / etc. are genuine breakage → ERROR."""
    with _patch_worker(stop_side_effect=ValueError("worker exploded")):
        await _stop_litellm_logging_worker(timeout=1.0)

    exception_events = [c for c in recording_logger.calls if c[0] == "exception"]
    assert any(ev == "litellm_logging_worker_stop_failed" for _, ev, _ in exception_events)


@pytest.mark.asyncio
async def test_timeout_logs_at_warning_with_timeout_value(
    recording_logger,
) -> None:
    """Timeout exceeded → WARNING with the configured timeout for context."""
    import asyncio as _asyncio

    async def _hangs() -> None:
        await _asyncio.sleep(10)

    with _patch_worker(stop_side_effect=None):
        # Override stop to actually hang past the helper's timeout.
        from litellm.litellm_core_utils.logging_worker import (  # noqa: PLC0415
            GLOBAL_LOGGING_WORKER,
        )

        GLOBAL_LOGGING_WORKER.stop = _hangs  # type: ignore[assignment]
        await _stop_litellm_logging_worker(timeout=0.05)

    warning_events = [c for c in recording_logger.calls if c[0] == "warning"]
    assert any(
        ev == "litellm_logging_worker_stop_timeout" and kw.get("timeout_s") == 0.05
        for _, ev, kw in warning_events
    )
