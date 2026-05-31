# TECH-DEBT-001: Feedback Run-Span Cache is Per-Process

**Created:** 2026-03-18
**Severity:** Medium
**Component:** `src/retrieval_agent/api/routes/feedback.py`
**Reporter:** Code review (Tatiana / Claude revalidation)

## Problem

`_run_span_cache` is a `TTLCache` (in-memory module global). In a multi-worker deployment
(`uvicorn --workers N`, multiple K8s replicas), a feedback request routed to a different
worker than the one that produced the `run_id` will return 404 — silently losing user feedback.

## Current State

- Single-worker deployment (`uvicorn --workers 1`) — no data loss today.
- Cache: `TTLCache(maxsize=10_000, ttl=3600)` — 1 hour retention, 10k entries.
- No metrics on cache miss rate.

## Impact

- **Silent feedback loss** in any multi-worker or multi-replica deployment.
- No observability into how many feedbacks are lost (no cache-miss metric).
- Blocks horizontal scaling of the agent service.

## Proposed Fix

### Option A: Redis-backed cache (recommended)

```python
# Replace TTLCache with Redis
import redis.asyncio as redis

_redis: redis.Redis | None = None

async def record_run_span(run_id: str, span_id: str, user_id: str = "") -> None:
    await _redis.setex(f"run_span:{run_id}", 3600, span_id)

async def get_span_for_run(run_id: str) -> str | None:
    return await _redis.get(f"run_span:{run_id}")
```

Pros: Shared across workers, consistent TTL, proven at scale.
Cons: Adds Redis dependency (GBBE already uses Redis, so infra is available).

### Option B: Small Postgres table

```sql
CREATE TABLE run_span_mapping (
    run_id TEXT PRIMARY KEY,
    span_id TEXT NOT NULL,
    user_id TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX idx_run_span_created ON run_span_mapping(created_at);
-- Periodic cleanup: DELETE FROM run_span_mapping WHERE created_at < NOW() - INTERVAL '1 hour';
```

Pros: No new dependency, uses existing Postgres.
Cons: Slightly higher latency than Redis, needs cleanup job.

### Option C: Sticky routing

Route feedback requests to the same worker that handled the original run.
Pros: No infrastructure changes.
Cons: Complex, fragile, doesn't survive worker restarts.

## Interim Mitigation

- Add a `feedback_cache_miss` counter metric to track loss rate.
- Document single-worker constraint in deployment runbook.

## Acceptance Criteria

- [ ] Feedback lookups work across multiple workers/replicas.
- [ ] Cache-miss metric is emitted and dashboarded.
- [ ] TTL and max capacity are configurable via environment variables.
