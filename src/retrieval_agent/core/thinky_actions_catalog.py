"""In-memory catalog of Thinky Actions skills.

Keeps a map of ``skill_id -> SkillDescriptor`` fresh via the same
deferred-background pattern as ``core/instance_metadata``:

1.  ``initialize()`` runs in a background task during server lifespan.
    The server's ``/health`` endpoint stays responsive regardless of how
    long Thinky Actions takes to answer the first ``GET /api/v1/skills``.
2.  If the initial fetch fails we register zero skills and log a warning
    — no tools bind, and the agent degrades gracefully.
3.  ``start_refresh_task()`` kicks off a periodic refresh (default 5 min).
    On refresh we diff the incoming catalog against the cached one and
    fire a user-supplied callback with ``(added, removed, changed)`` so
    the tool registry can rebuild only the bindings that actually drifted.

The catalog is a process-level singleton (``get_catalog()``) so the
tool factory, the slash dispatcher, and the server lifespan all speak to
the same object. ``reset_catalog()`` exists for tests only.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import structlog

from .thinky_actions_client import ThinkyActionsClient
from .thinky_actions_models import SkillDescriptor
from .types import is_success

logger = structlog.get_logger()


# (added, removed_ids, changed) — emitted on every successful refresh.
CatalogChange = tuple[list[SkillDescriptor], list[str], list[SkillDescriptor]]


# Signature for refresh-diff callbacks. Synchronous by design — the
# registry-level operations they drive (create/drop ``BaseTool``) are
# in-memory and non-blocking.
CatalogListener = Callable[[CatalogChange], None]


@dataclass
class ThinkyActionsCatalog:
    """Process-level cache of Thinky Actions skill descriptors.

    Not thread-safe in the traditional sense, but asyncio-safe:  all
    mutations happen inside the event loop, and the refresh task runs
    serially (one in-flight refresh at a time). Readers (the tool
    factory, ``list_skills`` look-ups) see a consistent dict at any
    suspension point.
    """

    client: ThinkyActionsClient | None = None
    _skills: dict[str, SkillDescriptor] = field(default_factory=dict)
    _listeners: list[CatalogListener] = field(default_factory=list)
    _refresh_task: asyncio.Task[None] | None = None
    _refresh_interval_seconds: int = 300
    _last_refreshed_at: float = 0.0
    _initialized: bool = False

    # ------------------------------------------------------------------
    # Listeners
    # ------------------------------------------------------------------

    def add_listener(self, listener: CatalogListener) -> None:
        """Register a diff callback, fired after every successful refresh.

        Listeners receive ``(added, removed_ids, changed)`` and are
        expected to be fast, synchronous, and exception-safe. We do NOT
        let a listener failure abort the refresh loop — we just log it.
        """
        self._listeners.append(listener)

    def _fire_listeners(self, change: CatalogChange) -> None:
        for listener in list(self._listeners):
            try:
                listener(change)
            except Exception as exc:  # noqa: BLE001 — listener-level soft-fail
                logger.warning(
                    "thinky_actions_catalog_listener_error",
                    listener=getattr(listener, "__qualname__", repr(listener)),
                    error=str(exc)[:200],
                )

    # ------------------------------------------------------------------
    # Public read API
    # ------------------------------------------------------------------

    def all_skills(self) -> list[SkillDescriptor]:
        """Snapshot of every cached skill, ordered by id for determinism."""
        return [self._skills[k] for k in sorted(self._skills)]

    def get(self, skill_id: str) -> SkillDescriptor | None:
        """Return the descriptor for ``skill_id`` or ``None`` if absent."""
        return self._skills.get(skill_id)

    def find_by_slash(self, slash_command: str) -> SkillDescriptor | None:
        """Resolve a slash command (e.g. ``/create-deck``) to a skill.

        Case-insensitive, returns the first match (slash commands are
        expected to be globally unique in the catalog).
        """
        if not slash_command:
            return None
        target = slash_command.casefold()
        for skill in self._skills.values():
            if skill.slash_command and skill.slash_command.casefold() == target:
                return skill
        return None

    @property
    def is_initialized(self) -> bool:
        return self._initialized

    @property
    def last_refreshed_at(self) -> float:
        return self._last_refreshed_at

    def summary(self) -> dict[str, Any]:
        """JSON-serialisable snapshot for diagnostics / health output."""
        return {
            "initialized": self._initialized,
            "skill_count": len(self._skills),
            "skill_ids": sorted(self._skills),
            "last_refreshed_at": self._last_refreshed_at,
            "refresh_interval_seconds": self._refresh_interval_seconds,
        }

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def initialize(self, *, refresh_interval_seconds: int = 300) -> None:
        """First-time catalog fetch. Never raises — on failure, cache stays empty.

        Graceful degradation is the whole point: if Thinky Actions is
        down at boot, we log a warning, register zero Thinky tools, and
        the agent falls back to its AKB / web / utility surface. The
        refresh loop will pick the catalog up on its next tick when the
        service recovers.
        """
        if self.client is None:
            raise RuntimeError("ThinkyActionsCatalog.initialize() requires a configured client")

        self._refresh_interval_seconds = refresh_interval_seconds
        result = await self.client.list_skills()

        if is_success(result):
            self._skills = {s.id: s for s in result.value}
            self._last_refreshed_at = time.time()
            self._initialized = True
            logger.info(
                "thinky_actions_catalog_bootstrap_ok",
                skill_count=len(self._skills),
                skill_ids=sorted(self._skills),
            )
        else:
            # Graceful degradation — see class docstring.
            self._skills = {}
            self._initialized = True  # bootstrap has run, just with zero skills
            logger.warning(
                "thinky_actions_catalog_bootstrap_failed",
                error_code=result.error.code,
                error_message=result.error.message,
                remediation="refresh loop will retry; tools unbound for now",
            )

    def start_refresh_task(self) -> None:
        """Spawn the background refresh loop as a named asyncio task."""
        if self._refresh_task is not None:
            return
        self._refresh_task = asyncio.create_task(
            self._run_refresh_loop(),
            name="thinky_actions_catalog_refresh",
        )

    async def _run_refresh_loop(self) -> None:
        """Periodic refresh — runs until cancelled."""
        logger.info(
            "thinky_actions_catalog_refresh_started",
            interval_seconds=self._refresh_interval_seconds,
        )
        while True:
            await asyncio.sleep(self._refresh_interval_seconds)
            try:
                await self.refresh_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — never propagate out of the loop
                logger.exception("thinky_actions_catalog_refresh_error")

    async def refresh_once(self) -> None:
        """Re-fetch the catalog and diff against the cached copy.

        Failure preserves the previous snapshot (callers keep working
        with a stale but valid catalog), which is strictly better than
        blanking the tool surface on a transient upstream blip.
        """
        if self.client is None:
            return

        result = await self.client.list_skills()
        if not is_success(result):
            logger.warning(
                "thinky_actions_catalog_refresh_failed",
                error_code=result.error.code,
                skill_count_cached=len(self._skills),
            )
            return

        new_skills: dict[str, SkillDescriptor] = {s.id: s for s in result.value}
        added, removed_ids, changed = _diff_catalog(self._skills, new_skills)
        self._skills = new_skills
        self._last_refreshed_at = time.time()

        if added or removed_ids or changed:
            logger.info(
                "thinky_actions_catalog_refreshed",
                added=[s.id for s in added],
                removed=removed_ids,
                changed=[s.id for s in changed],
                total=len(new_skills),
            )
            self._fire_listeners((added, removed_ids, changed))
        else:
            logger.debug(
                "thinky_actions_catalog_refresh_noop",
                skill_count=len(new_skills),
            )

    async def shutdown(self) -> None:
        """Cancel the refresh loop and close the underlying HTTP client."""
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            try:
                await self._refresh_task
            except asyncio.CancelledError:
                pass
            self._refresh_task = None

        if self.client is not None:
            await self.client.close()
        self._skills.clear()
        self._listeners.clear()
        self._initialized = False
        logger.info("thinky_actions_catalog_shutdown")


def _diff_catalog(
    old: dict[str, SkillDescriptor],
    new: dict[str, SkillDescriptor],
) -> CatalogChange:
    """Three-way diff on id + schema-hash.

    A descriptor counts as "changed" if its ``parameters`` JSON Schema
    *or* its ``short_description`` / ``slash_command`` moved (anything
    that affects the bound ``BaseTool``). Expected-latency / idempotent
    drift alone is not interesting to the tool binding.
    """
    added: list[SkillDescriptor] = []
    removed: list[str] = []
    changed: list[SkillDescriptor] = []

    for skill_id, new_skill in new.items():
        old_skill = old.get(skill_id)
        if old_skill is None:
            added.append(new_skill)
        elif _binding_signature(old_skill) != _binding_signature(new_skill):
            changed.append(new_skill)

    for skill_id in old:
        if skill_id not in new:
            removed.append(skill_id)

    return added, removed, changed


def _binding_signature(skill: SkillDescriptor) -> tuple[Any, ...]:
    """Tuple of every field that, if changed, forces a tool rebuild."""
    return (
        skill.id,
        skill.short_description,
        skill.slash_command,
        skill.visibility,
        # JSON Schema is nested dict; ``model_dump`` gives a stable
        # comparable form (pydantic orders keys deterministically).
        _freeze(skill.parameters),
    )


def _freeze(value: Any) -> Any:
    """Recursively convert a JSON-shaped dict to a hashable tuple form.

    Used only for diff equality — fast, avoids ``json.dumps`` round-trips
    per refresh tick.
    """
    if isinstance(value, dict):
        return tuple(sorted((k, _freeze(v)) for k, v in value.items()))
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_catalog: ThinkyActionsCatalog | None = None


def get_catalog() -> ThinkyActionsCatalog:
    """Return the process-level catalog. Creates an empty one on first call."""
    global _catalog
    if _catalog is None:
        _catalog = ThinkyActionsCatalog()
    return _catalog


def reset_catalog() -> None:
    """Clear the singleton. For tests only."""
    global _catalog
    _catalog = None


__all__ = [
    "CatalogChange",
    "CatalogListener",
    "ThinkyActionsCatalog",
    "get_catalog",
    "reset_catalog",
]
