"""Shared async connection pool for conversation_metadata operations.

Provides a centralized, non-blocking PostgreSQL connection pool used by
both ``conversations.py`` (REST endpoints) and ``copilot.py`` (post-stream
metadata upsert).

Design:
    - Uses ``psycopg_pool.AsyncConnectionPool`` (psycopg 3's native async pool).
    - A ``asyncio.Semaphore`` caps concurrent metadata queries so a burst of
      requests (e.g., page-load hydrating 10 conversations) doesn't exhaust the
      pool or overload PostgreSQL.
    - Pool is initialized once during server lifespan (``open_metadata_pool``)
      and closed on shutdown (``close_metadata_pool``).
    - If the postgres backend is not configured, all operations gracefully
      return empty results / False.

Usage:
    # Read rows
    rows = await query_metadata("SELECT ... WHERE id = %s", (some_id,))

    # Write (INSERT / UPDATE / DELETE) — returns (success, rowcount)
    ok, rowcount = await execute_metadata("DELETE ... WHERE id = %s", (some_id,))

    # Health probe
    healthy = await check_metadata_health()
"""

from __future__ import annotations

import asyncio
from typing import Any

import structlog

logger = structlog.get_logger()

# ---------------------------------------------------------------------------
# Module state
# ---------------------------------------------------------------------------

_pool: Any | None = None  # psycopg_pool.AsyncConnectionPool
_semaphore: asyncio.Semaphore | None = None
_missing_conversation_metadata_table_logged = False


# ---------------------------------------------------------------------------
# Schema bootstrap (idempotent — safe to run on every startup)
# ---------------------------------------------------------------------------

_METADATA_TABLE_DDL = """\
CREATE TABLE IF NOT EXISTS conversation_metadata (
    conversation_id VARCHAR(255) PRIMARY KEY,
    user_id VARCHAR(255),
    strategy VARCHAR(255),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    last_activity_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    message_count INTEGER DEFAULT 0,
    metadata JSONB DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_conversation_user_id
    ON conversation_metadata(user_id);

CREATE INDEX IF NOT EXISTS idx_conversation_last_activity
    ON conversation_metadata(last_activity_at DESC);

CREATE OR REPLACE FUNCTION update_last_activity()
RETURNS TRIGGER AS $$
BEGIN
    NEW.last_activity_at = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trigger_update_last_activity ON conversation_metadata;
CREATE TRIGGER trigger_update_last_activity
    BEFORE UPDATE ON conversation_metadata
    FOR EACH ROW
    EXECUTE FUNCTION update_last_activity();
"""


async def _ensure_metadata_table() -> None:
    """Create ``conversation_metadata`` table if it doesn't exist.

    Runs idempotent DDL (``IF NOT EXISTS`` / ``CREATE OR REPLACE``) through the
    pool immediately after it opens.  This is the sole owner of the table
    schema — no external migration scripts or init SQL files are needed.

    Failures are logged as warnings — the app continues without analytics
    rather than crashing on startup.
    """
    if _pool is None:
        return

    try:
        async with _pool.connection() as conn:
            await conn.execute(_METADATA_TABLE_DDL)
        logger.info("metadata_table_ensured")
    except Exception as exc:
        logger.warning(
            "metadata_table_ensure_failed",
            error=str(exc)[:300],
            hint="Analytics will not work until the table is created manually",
        )


# ---------------------------------------------------------------------------
# Lifecycle (called from server.py lifespan)
# ---------------------------------------------------------------------------


async def open_metadata_pool(
    postgres_url: str,
    *,
    min_size: int = 1,
    max_size: int = 5,
    max_concurrent: int = 10,
    timeout: float = 10.0,
) -> None:
    """Initialize the async connection pool for metadata operations.

    Args:
        postgres_url: Full PostgreSQL DSN.
        min_size: Minimum idle connections kept alive.
        max_size: Maximum connections the pool will create.
        max_concurrent: Semaphore limit — caps how many coroutines
            can wait for / hold a connection simultaneously.
        timeout: Seconds to wait for a connection before raising.
    """
    global _pool, _semaphore  # noqa: PLW0603

    from psycopg_pool import AsyncConnectionPool

    _pool = AsyncConnectionPool(
        conninfo=postgres_url,
        min_size=min_size,
        max_size=max_size,
        timeout=timeout,
        open=False,  # we open explicitly below
        kwargs={"autocommit": True},
    )
    await _pool.open()
    _semaphore = asyncio.Semaphore(max_concurrent)

    await _ensure_metadata_table()

    from .cost_persistence import ensure_cost_records_table

    await ensure_cost_records_table()

    logger.info(
        "metadata_pool_opened",
        min_size=min_size,
        max_size=max_size,
        max_concurrent=max_concurrent,
    )


async def close_metadata_pool() -> None:
    """Gracefully close the pool (call during shutdown)."""
    global _pool, _semaphore  # noqa: PLW0603

    if _pool is not None:
        try:
            await _pool.close()
            logger.info("metadata_pool_closed")
        except Exception as exc:
            logger.warning("metadata_pool_close_error", error=str(exc))
        finally:
            _pool = None
            _semaphore = None


def is_pool_available() -> bool:
    """Return True if the metadata pool is initialised and open."""
    return _pool is not None


# ---------------------------------------------------------------------------
# Query helpers (used by conversations.py and copilot.py)
# ---------------------------------------------------------------------------


async def query_metadata(sql: str, params: tuple[Any, ...] | None = None) -> list[dict[str, Any]]:
    """Execute a read query and return rows as dicts.

    Returns an empty list if the pool is unavailable or the query fails.
    """
    if _pool is None or _semaphore is None:
        return []

    async with _semaphore:
        try:
            async with _pool.connection() as conn:
                cur = await conn.execute(sql, params or ())
                columns = [desc.name for desc in cur.description] if cur.description else []
                rows = await cur.fetchall()
                return [dict(zip(columns, row, strict=False)) for row in rows]
        except Exception as exc:
            logger.warning("metadata_query_failed", error=str(exc), sql=sql[:120])
            return []


async def execute_metadata(sql: str, params: tuple[Any, ...] | None = None) -> tuple[bool, int]:
    """Execute a write query (INSERT / UPDATE / DELETE).

    Returns:
        (success, rowcount) — ``success`` is True when the query ran without
        error; ``rowcount`` is the number of rows affected (useful for
        distinguishing "not found" from "updated").
    """
    if _pool is None or _semaphore is None:
        return False, 0

    async with _semaphore:
        try:
            async with _pool.connection() as conn:
                cur = await conn.execute(sql, params or ())
                return True, cur.rowcount
        except Exception as exc:
            global _missing_conversation_metadata_table_logged  # noqa: PLW0603

            # Common in fresh environments before metadata table migration.
            # Log prominently once, then suppress repeats to debug noise.
            error_text = str(exc)
            undefined_table = (
                "does not exist" in error_text and "conversation_metadata" in error_text
            )
            touches_metadata_table = "conversation_metadata" in sql

            if undefined_table and touches_metadata_table:
                if not _missing_conversation_metadata_table_logged:
                    logger.warning(
                        "metadata_table_missing",
                        error=error_text,
                        sql=sql[:120],
                        hint="Run migrations to create conversation_metadata table",
                    )
                    _missing_conversation_metadata_table_logged = True
                else:
                    logger.debug(
                        "metadata_table_still_missing",
                        sql=sql[:120],
                    )
            else:
                logger.warning("metadata_execute_failed", error=error_text, sql=sql[:120])
            return False, 0


# ---------------------------------------------------------------------------
# Health probe
# ---------------------------------------------------------------------------


async def check_metadata_health() -> dict[str, Any]:
    """Quick PostgreSQL connectivity check for the /health endpoint.

    Runs ``SELECT 1`` through the pool.  Returns a dict describing status.
    """
    if _pool is None:
        return {"connected": False, "reason": "pool_not_initialized"}

    try:
        async with _pool.connection() as conn:
            await conn.execute("SELECT 1")
        pool_stats = _pool.get_stats()
        return {
            "connected": True,
            "pool_size": pool_stats.get("pool_size", 0),
            "pool_available": pool_stats.get("pool_available", 0),
            "requests_waiting": pool_stats.get("requests_waiting", 0),
        }
    except Exception as exc:
        return {"connected": False, "error": str(exc)[:200]}
