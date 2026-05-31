# Contract: Plan persistence + plan-fetch endpoints

Spec 024. Defines GCS layout, hot-store schema, and the read-only fetch endpoints.

---

## GCS layout

### Bucket

Same bucket as artifact zips. No new infra.

### Object path

```text
plans/{thread_id}/{skill_id}/{plan_id}.json
```

### Object body

`PlanEnvelope` serialised as JSON (UTF-8). Typical size 5-15 KB.

### Metadata (GCS object metadata)

| Key | Value |
|---|---|
| `schema-version` | semver string |
| `template-library-version` | semver string |
| `parent-plan-id` | UUID or empty for root |
| `created-at` | ISO 8601 |

### Retention

Same as artifact zips (existing retention policy on the bucket — TBD per ops, typically 30-90 days).

### Authorisation

Reuses the existing artifact authz pattern: requests are authorised by `(thread_id, user_id)` mapping checked against the thread's owner. The plan-fetch endpoint extracts `thread_id` from the requested `plan_id` (via the GCS path) and runs the same authz check.

---

## Hot-store layout (LangGraph cross-session store)

### Key

```python
("plans", thread_id, skill_id)
```

### Value

`CrossSessionPlanRecord`:

```python
{
    "latest_plan_id": "uuid",
    "summary": {
        "title": "Q3 Sales Review",
        "slide_count": 10,        # decks/presentations
        "section_count": None,    # landing pages use this instead
        "summary_bullets": ["...", "...", "...", "..."]
    },
    "schema_version": "1.0.0",
    "template_library_version": "2026.04",
    "updated_at": "2026-04-27T10:00:00Z"
}
```

Total record size MUST be under 1 KB.

### Lifecycle

- Written by LRA on every successful skill response that carries a plan (via `cross_session_memory.record_plan(...)`).
- Read by the agent prompt to determine whether iteration intent is plausible (i.e., does a plan exist for this thread+skill).
- Updated atomically on iteration: `latest_plan_id` advances, `summary` replaced.
- Survives pod restarts because the store backend is configurable (Memory in dev, Postgres in prod via `CHECKPOINTER__BACKEND=postgres`).

---

## Read-only endpoints

### `GET /api/v1/skill-plans/{plan_id}` (thinky-actions)

Returns the full `PlanEnvelope` JSON.

#### Response

```json
{
  "plan_id": "uuid",
  "parent_plan_id": "uuid|null",
  "schema_version": "1.0.0",
  "template_library_version": "2026.04",
  "skill_id": "powerpoint-deck",
  "thread_id": "uuid",
  "originating_change_request": "string|null",
  "plan": { "...": "..." },
  "created_at": "2026-04-27T10:00:00Z"
}
```

#### Errors

| HTTP | Code | Cause |
|---|---|---|
| 404 | `plan_not_found` | `plan_id` doesn't exist in GCS |
| 403 | `plan_authz_denied` | Caller's thread doesn't match plan's thread |

#### Caller

GBBE proxies this endpoint as `GET /api/skill-plans/:planId` for the FE.

### `GET /api/v1/skill-plans/{thread_id}/history` (P3, optional in v1)

Returns the revision tree for `(thread_id, all skills)`.

#### Response

```json
{
  "thread_id": "uuid",
  "revisions": [
    {
      "plan_id": "uuid",
      "parent_plan_id": "uuid|null",
      "skill_id": "powerpoint-deck",
      "summary": { "title": "..." },
      "created_at": "..."
    }
  ]
}
```

Used by the FE to render a "show v1 / v1.1 / v1.2 forks" affordance.

#### Status

P3 — not required in v1. Skipped if not delivered.

---

## GBBE proxy routes (Track D)

GBBE adds two routes that proxy the thinky-actions endpoints under the same authz pattern as the existing artifact proxy.

### `GET /api/skill-plans/:planId`

```text
1. Decode planId → look up the GCS object's parent thread_id.
2. Run existing thread-authz check against the requesting user.
3. Proxy to thinky-actions /api/v1/skill-plans/{planId}.
4. Return the response stream.
```

### `GET /api/skill-plans/:threadId/history` (P3)

Same pattern, proxying `/api/v1/skill-plans/{threadId}/history`.

---

## Persistence module API (`thinky_actions.skills.planning.persistence`)

```python
async def save_plan(envelope: PlanEnvelope) -> None:
    """Write the envelope to GCS. Async fire-and-forget with retry on transient failure."""

async def load_plan(plan_id: str) -> PlanEnvelope:
    """Read by plan_id. Raises PlanNotFoundError on miss."""

async def list_revisions(thread_id: str, skill_id: str | None = None) -> list[PlanEnvelope]:
    """Returns all revisions for a thread, optionally filtered by skill. P3 helper for the history endpoint."""
```

### Failure semantics

- `save_plan` failure: log `plan_persist_failed` with `plan_id` + reason. The artifact still ships. Iteration on a failed-persist plan returns `plan_not_found` (rare; documented behaviour).
- `load_plan` cold path: ~50-200 ms GCS read latency. Acceptable.
- `load_plan` hot path: thinky-actions in-process LRU cache by `plan_id`, capped at 32 entries with 10-minute TTL. Cache miss falls through to GCS.

---

## Test surface

### Unit

- `save_plan` round-trip on a temp GCS bucket.
- `save_plan` retry-and-log behaviour on transient failure.
- `load_plan` returns expected envelope; raises `PlanNotFoundError` on miss.
- Hot-store record write/read via LangGraph cross-session store (mocked backend).

### Integration

- End-to-end: generate plan via `/execute_lra` → fetch via `/skill-plans/{plan_id}` → bytes match.
- GBBE proxy authz: legitimate user gets 200; cross-thread fetch gets 403.

### Negative

- Fetch nonexistent plan_id → 404.
- Fetch plan from a different thread → 403.
- Hot-store read with no record → empty result (graceful, no error).
