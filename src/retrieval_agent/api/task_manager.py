"""Background task lifecycle manager.

Provides a centralized registry for fire-and-forget ``asyncio.Task`` instances
created during request handling (e.g. online evaluation, conversation metadata
upsert).  Without tracking, such tasks risk:

- Being garbage-collected before completion (no strong reference).
- Silently swallowing exceptions (no ``add_done_callback``).
- Being abruptly cancelled during SIGTERM with no cleanup.

Usage::

    from retrieval_agent.api.task_manager import get_task_manager

    mgr = get_task_manager()
    mgr.create_task(some_coroutine(), name="online_eval")

    # In FastAPI lifespan shutdown:
    await mgr.drain(timeout=30.0)
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any, TypeVar

import structlog

logger = structlog.get_logger()

_T = TypeVar("_T")


class BackgroundTaskManager:
    """Manages fire-and-forget asyncio tasks with lifecycle tracking.

    Ensures background tasks are not garbage-collected, have exceptions logged,
    and are gracefully drained during application shutdown.
    """

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[Any]] = set()

    def create_task(
        self,
        coro: Coroutine[Any, Any, _T],
        *,
        name: str | None = None,
    ) -> asyncio.Task[_T]:
        """Create an asyncio task and track it until completion.

        Args:
            coro: The coroutine to schedule.
            name: Optional task name for logging and debugging.

        Returns:
            The created (and tracked) asyncio.Task.
        """
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._on_task_done)
        return task

    def _on_task_done(self, task: asyncio.Task[Any]) -> None:
        """Remove completed task from tracking; log unhandled exceptions."""
        self._tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error(
                "background_task_failed",
                task_name=task.get_name(),
                error=str(exc),
                exc_info=exc,
            )

    async def drain(self, timeout: float = 30.0) -> None:
        """Wait for all tracked tasks to complete, then return.

        Args:
            timeout: Maximum seconds to wait.  Tasks still running after
                the timeout are cancelled.
        """
        if not self._tasks:
            return
        count = len(self._tasks)
        logger.info("draining_background_tasks", count=count)
        _, pending = await asyncio.wait(self._tasks, timeout=timeout)
        if pending:
            logger.warning(
                "background_tasks_cancelled_on_shutdown",
                count=len(pending),
                timeout=timeout,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    @property
    def pending_count(self) -> int:
        """Number of tasks currently in flight."""
        return len(self._tasks)


# Module-level singleton — matches project patterns (get_tool_registry, etc.)
_task_manager = BackgroundTaskManager()


def get_task_manager() -> BackgroundTaskManager:
    """Return the singleton BackgroundTaskManager."""
    return _task_manager
