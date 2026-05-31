"""Persistence layer for per-request cost records.

Provides idempotent DDL bootstrap, batch insert, and monthly-spend
aggregation queries against the ``cost_records`` table in the shared
``metadata_pool`` PostgreSQL database.

Design mirrors ``metadata_pool.py``:
    - Schema bootstraps idempotently on startup (no Alembic).
    - Writes are fire-and-forget — callers wrap in ``asyncio.create_task``.
    - Reads return empty results if the pool is unavailable.
"""

from __future__ import annotations

from typing import Any

import structlog

from .metadata_pool import execute_metadata, is_pool_available, query_metadata

logger = structlog.get_logger()

# ---------------------------------------------------------------------------
# Schema bootstrap (idempotent — safe to run on every startup)
# ---------------------------------------------------------------------------

_COST_RECORDS_DDL = """\
CREATE TABLE IF NOT EXISTS cost_records (
    id BIGSERIAL PRIMARY KEY,
    -- DEFAULT '' (not NULL) so COUNT(DISTINCT correlation_id) counts
    -- every row; production rows always get a non-empty value from
    -- get_correlation_id() which returns "unknown" for unset ContextVars.
    correlation_id VARCHAR(255) NOT NULL DEFAULT '',
    user_id VARCHAR(255) NOT NULL DEFAULT 'anonymous',
    thread_id VARCHAR(255),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    provider VARCHAR(64) NOT NULL,
    model VARCHAR(128) NOT NULL,
    node_name VARCHAR(64),
    tool_name VARCHAR(128),
    operation VARCHAR(64),
    origin VARCHAR(16) NOT NULL DEFAULT 'lra',
    input_tokens INTEGER,
    output_tokens INTEGER,
    cost_usd NUMERIC(12,6) NOT NULL DEFAULT 0,
    cost_source VARCHAR(32) DEFAULT 'computed'
);

CREATE INDEX IF NOT EXISTS idx_cost_records_user_created
    ON cost_records(user_id, created_at);

CREATE INDEX IF NOT EXISTS idx_cost_records_created
    ON cost_records(created_at DESC);

-- Idempotent migrations for existing deployments.
DO $$
BEGIN
    -- Rename span_id -> correlation_id for deployments that bootstrapped
    -- with the original schema.  The new column is the cross-service
    -- X-Correlation-ID, replacing the LRA-internal OTEL span_id.
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'cost_records' AND column_name = 'span_id'
    ) AND NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'cost_records' AND column_name = 'correlation_id'
    ) THEN
        ALTER TABLE cost_records RENAME COLUMN span_id TO correlation_id;
        ALTER TABLE cost_records ALTER COLUMN correlation_id TYPE VARCHAR(255);
        ALTER TABLE cost_records ALTER COLUMN correlation_id SET DEFAULT '';
        DROP INDEX IF EXISTS idx_cost_records_span;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'cost_records' AND column_name = 'operation'
    ) THEN
        ALTER TABLE cost_records ADD COLUMN operation VARCHAR(64);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'cost_records' AND column_name = 'origin'
    ) THEN
        ALTER TABLE cost_records ADD COLUMN origin VARCHAR(16) NOT NULL DEFAULT 'lra';
    END IF;
END $$;

-- correlation_id index AFTER the DO $$ block so existing deployments
-- that just renamed span_id -> correlation_id can create the index
-- on the newly renamed column.
CREATE INDEX IF NOT EXISTS idx_cost_records_correlation
    ON cost_records(correlation_id);
"""


async def ensure_cost_records_table() -> None:
    """Create ``cost_records`` table if it doesn't exist.

    Called once during ``open_metadata_pool`` alongside the existing
    ``_ensure_metadata_table``. Failures log a warning — the app
    continues without cost persistence rather than crashing.
    """
    from .metadata_pool import _pool  # noqa: PLC0415

    if _pool is None:
        return

    try:
        async with _pool.connection() as conn:
            await conn.execute(_COST_RECORDS_DDL)
        logger.info("cost_records_table_ensured")
    except Exception as exc:
        logger.warning(
            "cost_records_table_ensure_failed",
            error=str(exc)[:300],
            hint="Cost tracking will not persist until the table is created manually",
        )


# ---------------------------------------------------------------------------
# Write helpers
# ---------------------------------------------------------------------------


async def insert_cost_records(
    entries: list[dict[str, Any]],
    *,
    correlation_id: str,
    user_id: str,
    thread_id: str | None = None,
) -> None:
    """Batch-insert cost entries into ``cost_records``.

    Designed to be called via ``asyncio.create_task`` — fire-and-forget.
    Logs on failure, never raises.
    """
    if not entries:
        return

    if not is_pool_available():
        logger.warning(
            "cost_records_pool_unavailable",
            entry_count=len(entries),
            correlation_id=correlation_id,
        )
        return

    placeholders: list[str] = []
    params: list[Any] = []
    for e in entries:
        placeholders.append("(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)")
        # Coalesce None tokens to NULL (Postgres stores NULL, SUM ignores it).
        # This preserves the "unknown" vs "zero" distinction from AKB.
        in_tok = e.get("input_tokens")  # int | None
        out_tok = e.get("output_tokens")  # int | None
        params.extend(
            [
                correlation_id,
                user_id,
                thread_id,
                e.get("provider", ""),
                e.get("model", ""),
                e.get("node_name"),
                e.get("tool_name"),
                e.get("operation"),
                e.get("origin", "lra"),
                in_tok,
                out_tok,
                e.get("cost_usd", 0.0),
                e.get("cost_source", "computed"),
            ]
        )

    sql = (
        "INSERT INTO cost_records "
        "(correlation_id, user_id, thread_id, provider, model, node_name, "
        "tool_name, operation, origin, input_tokens, output_tokens, "
        "cost_usd, cost_source) "
        f"VALUES {', '.join(placeholders)}"  # Safe: placeholders are hardcoded %s literals, not user input
    )

    try:
        ok, rowcount = await execute_metadata(sql, tuple(params))
        if ok:
            logger.debug(
                "cost_records_inserted",
                rows=rowcount,
                correlation_id=correlation_id,
                user_id=user_id,
            )
        else:
            logger.warning(
                "cost_records_insert_failed",
                correlation_id=correlation_id,
                user_id=user_id,
                entry_count=len(entries),
            )
    except Exception as exc:
        logger.warning(
            "cost_records_insert_error",
            error=str(exc)[:300],
            correlation_id=correlation_id,
            entry_count=len(entries),
        )


# ---------------------------------------------------------------------------
# Read helpers
# ---------------------------------------------------------------------------


async def query_monthly_spend(
    user_id: str,
    month: str,
) -> list[dict[str, Any]]:
    """Aggregate per-provider-model cost breakdown for a user in a month.

    Args:
        user_id: The user whose spend to query.
        month: Month string in ``YYYY-MM`` format.

    Returns:
        List of dicts, each with: provider, model, cost_usd,
        input_tokens, output_tokens, invocation_count.
        Empty list if the pool is unavailable or the query fails.
    """
    sql = """
        SELECT
            provider,
            model,
            COALESCE(SUM(cost_usd), 0)::float AS cost_usd,
            COALESCE(SUM(input_tokens), 0) AS input_tokens,
            COALESCE(SUM(output_tokens), 0) AS output_tokens,
            COUNT(*) AS invocation_count
        FROM cost_records
        WHERE user_id = %s
          AND created_at >= (%s || '-01')::timestamptz
          AND created_at < ((%s || '-01')::timestamptz + interval '1 month')
        GROUP BY provider, model
        ORDER BY cost_usd DESC
    """
    return await query_metadata(sql, (user_id, month, month))
