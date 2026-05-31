# Contract: Thinky Actions outbound API

Authoritative source: `GET {THINKY_ACTIONS__BASE_URL}/openapi.json`.
This document records the shapes LRA relies on. If the live OpenAPI diverges, the OpenAPI wins and this doc must be updated.

---

## Base URLs

| Environment | URL |
|---|---|
| Local dev (docker-compose, `docker-compose.local.yml` from thinky-actions repo) | `http://localhost:8003` |
| In-cluster (GKE) | `http://thinky-actions.ignition-internal.svc.cluster.local:8001` |

Override via `THINKY_ACTIONS__BASE_URL`.

---

## Required headers (every request)

| Header | Source | Notes |
|---|---|---|
| `X-Thinky-Secret` | `ThinkyActionsSettings.proxy_secret` (from `THINKY_ACTIONS__PROXY_SECRET`) | Shared secret. Provisioned from GSM the same way `KNOWLEDGE_BASE__PROXY_SECRET` is. Never logged. |
| `X-User-ID` | `get_current_user_id()` contextvar | End-user identifier propagated from the inbound request. For background jobs with no end user: fallback string `service:lra`. |
| `X-Correlation-ID` | `get_correlation_id()` contextvar | Forwarded as-is. **Never** minted fresh per Thinky call. |
| `X-Thinky-Run-Id` | Fresh `uuid4()` per outbound call | Client-side request identifier; distinct from `action_run_id` in the response. |

**Forbidden header**: `X-Thinky-Model-Override`. LRA MUST NOT send this — it is a server-internal override gated by a different secret. Server rejects it when arriving from LRA.

---

## `GET /api/v1/skills`

Returns the public catalog.

### Response — 200

```json
[
  {
    "id": "html-presentation",
    "display_name": "HTML Presentation",
    "short_description": "Create a single-file HTML slide deck on brand.",
    "slash_command": "/create-presentation",
    "category": "content",
    "visibility": "public",
    "expected_latency_ms": 15000,
    "idempotent": false,
    "parameters": { "type": "object", "properties": {}, "required": [] }
  },
  {
    "id": "html-landing-pages",
    "display_name": "HTML Landing Page",
    "short_description": "Create a single-file HTML landing page with inline assets.",
    "slash_command": "/create-landing-page",
    "category": "content",
    "visibility": "public",
    "expected_latency_ms": 18000,
    "idempotent": false,
    "parameters": { "type": "object", "properties": {}, "required": [] }
  },
  {
    "id": "powerpoint-deck",
    "display_name": "PowerPoint Deck",
    "short_description": "Create a .pptx deck with imagery and speaker notes.",
    "slash_command": "/create-deck",
    "category": "content",
    "visibility": "public",
    "expected_latency_ms": 22000,
    "idempotent": false,
    "parameters": { "type": "object", "properties": {}, "required": [] }
  }
]
```

### Error responses

- **401** — secret mismatch. Permanent; LRA logs and retries after catalog TTL (not immediately).
- **5xx** — transient. LRA retries on the next scheduled refresh tick; does not retry inline.
- **network error** — LRA boots with zero Thinky tools; background refresh keeps trying.

---

## `POST /api/v1/execute_lra`

Runs a skill synchronously. Server hard cap 120 s.

### Request body (LRA-constructed)

```json
{
  "skill": "powerpoint-deck",
  "prompt": "Summarize our Q4 attrition findings as a six-slide deck.",
  "content": "Optional free text; typically agent-summarised retrieval evidence.",
  "params": {},
  "conversation_id": "thread-abc-123",
  "conversation_history": [
    {"role": "user", "content": "What did we learn about Q4 attrition?"},
    {"role": "assistant", "content": "Three things stood out..."},
    {"role": "user", "content": "Great — turn that into a deck."}
  ],
  "retrieval_context": {
    "summary": "Top 3 findings on Q4 attrition...",
    "sources": [
      {"source": "akb://doc/hr-2026-q4", "snippet": "Voluntary attrition rose 12%...", "score": 0.87},
      {"source": "akb://doc/hr-2026-q3", "snippet": "Comparable baseline...",       "score": 0.71}
    ]
  },
  "budget_ms": 33000
}
```

### Response — 200 (success)

```json
{
  "status": "success",
  "artifact": {
    "name": "q4-attrition-deck.pptx",
    "url": "/artifacts/thread-abc-123/q4-attrition-deck.pptx",
    "size_bytes": 284160,
    "content_type": "application/vnd.openxmlformats-officedocument.presentationml.presentation"
  },
  "display": {"title": "Q4 Attrition — 6 slides"},
  "error": null,
  "latency_ms": 18842,
  "action_run_id": "ar-7f3c-9b2a"
}
```

**LRA post-processing** (see `contracts/lra_tool_wrapper.md`): rewrite `artifact.url` to `/api/thinky-artifacts/thread-abc-123/q4-attrition-deck.pptx` before emitting the `ToolMessage`.

### Response — 200 (failure)

```json
{
  "status": "failure",
  "artifact": null,
  "display": null,
  "error": "Skill exceeded internal token budget.",
  "latency_ms": 104312,
  "action_run_id": "ar-7f3c-9b2b"
}
```

### Response — 4xx

| Status | Body (abbreviated) | LRA handling |
|---|---|---|
| 400 | `{"error": "skill_latency_exceeds_budget"}` | Permanent failure, error_code `upstream_4xx`. Surface to agent. |
| 400 | `{"error": "oversize_payload"}` | Permanent, `upstream_4xx`. Surfaced; indicates LRA-side cap was insufficient — alert in logs. |
| 401 | Secret mismatch | `upstream_401`. Permanent. |
| 404 | Unknown skill id | `upstream_404_skill`. Trigger one-off catalog refresh, then surface. |
| 429 | Rate limit | `upstream_4xx`. Permanent from LRA's POV (no auto-retry). |

### Response — 5xx

| Status | Body marker | LRA handling |
|---|---|---|
| 5xx (any) | — | `upstream_5xx`. No retry. Surface to agent. |
| 503 | body contains `"circuit breaker is open"` | `circuit_breaker_open`. Fail-fast (match KB client). |

---

## Artifact endpoint (NOT called by LRA)

`GET /artifacts/{conversation_id}/{filename}` exists on Thinky Actions but is auth-gated by `X-Thinky-Secret`. LRA does not call it. GBBE calls it on the FE's behalf (decision locked in the upstream Q&A: GBBE proxies).

---

## Not-yet-implemented fields

- `action_run_id` in **request** body: reserved for future `needs_input` resumption. LRA's request model reserves the field but **omits** it from the wire payload in v1 (Pydantic `model_dump(exclude_none=True)`), so the server's current schema is not violated.
- `X-Artifact-Inline-Ok` header: discussed for GBBE, not used by LRA.
