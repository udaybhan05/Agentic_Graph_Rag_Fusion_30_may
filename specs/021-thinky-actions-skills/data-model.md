# Phase 1 — Data Model

Feature: `021-thinky-actions-skills`
Date: 2026-04-22

All types are Pydantic v2 models, defined in `src/retrieval_agent/core/thinky_models.py`. Field shapes mirror the thinky-actions service's OpenAPI (`GET {base}/openapi.json`). When the live schema diverges, the spec-of-record is the OpenAPI; LRA is a consumer.

---

## Core entities (mirror Thinky Actions OpenAPI)

### `SkillDescriptor`

Slim public descriptor returned by `GET /api/v1/skills`. One per published skill.

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | `str` | yes | Stable skill identifier. Used as the LangChain `BaseTool.name`. |
| `display_name` | `str` | yes | Human-readable name for UI surfaces. |
| `short_description` | `str` | yes | ≤ 140 chars. Used verbatim as the `BaseTool.description` the agent LLM sees. |
| `slash_command` | `str \| None` | no | Leading `/` included (e.g. `/create-deck`). Matched by LRA's slash parser in `route_entry`. |
| `category` | `str` | yes | Grouping label for UI. Not used by the graph. |
| `visibility` | `Literal["public", "internal"]` | yes | Only `public` is returned by the skills endpoint. LRA asserts and refuses to bind `internal`. |
| `expected_latency_ms` | `int` | yes | Used by LRA to derive `budget_ms` default (`int(expected * 1.5)` clamped to 120 000). |
| `idempotent` | `bool` | yes | Informs retry policy. Today always `false`; LRA reads the field but does not yet branch on it (see R6). |
| `parameters` | `dict[str, Any]` | yes | JSON Schema object. Drives `pydantic.create_model()` for the tool's `args_schema`. Today always `{"type": "object", "properties": {}, "required": []}` for live skills. |

**Validation rules**:
- If `visibility != "public"` → discard and log warning (defensive; server already filters).
- If `expected_latency_ms > 25_000` → discard and log warning (server already filters; defensive).
- If `slash_command` is present and does not start with `/` → log warning, normalise by prepending `/`.

### `Artifact`

Embedded in `ActionResult` when a skill produces a file.

| Field | Type | Required | Notes |
|---|---|---|---|
| `name` | `str` | yes | Display filename, e.g. `simple-deck.pptx`. |
| `url` | `str` | yes | **Server-relative** path as returned (e.g. `/artifacts/{conversation_id}/{file}`). Rewritten by LRA's tool wrapper to `/api/thinky-artifacts/{conversation_id}/{file}` before exiting `_arun`. |
| `size_bytes` | `int` | yes | For FE to decide inline-vs-download rendering. |
| `content_type` | `str` | yes | MIME type as advertised by the skill. |

### `ActionResult`

Response body of `POST /api/v1/execute_lra`.

| Field | Type | Required | Notes |
|---|---|---|---|
| `status` | `Literal["success", "failure", "needs_input"]` | yes | `needs_input` is reserved; not emitted in v1. |
| `artifact` | `Artifact \| None` | no | Present only on `status == "success"`. |
| `display` | `dict[str, Any] \| None` | no | Optional UI hints from the skill (e.g. `{"title": "...", "preview": "..."}`). Passed through to the `ToolMessage.content` payload unchanged. |
| `error` | `str \| None` | no | Human-readable error when `status == "failure"`. |
| `latency_ms` | `int` | yes | Skill-side elapsed time. |
| `action_run_id` | `str` | yes | Server-assigned UUID. Used for log correlation and (future) `needs_input` resumption. |

**Validation rules**:
- `status == "success"` → `artifact` MUST be present (LRA asserts; treat as `failure` with `error_code: "malformed_upstream"` if violated).
- `status == "failure"` → `error` SHOULD be present; LRA tolerates missing by filling `error: "unspecified skill failure"`.

### `ExecuteLRARequest` (LRA → Thinky Actions body)

LRA constructs this and serializes to JSON.

| Field | Type | Required | Notes |
|---|---|---|---|
| `skill` | `str` | yes | Must match a known `SkillDescriptor.id`. |
| `prompt` | `str` | yes | User intent. See R-prompt-composition rules below. |
| `content` | `str \| None` | no | Caller-pasted / agent-composed auxiliary text. Capped at 50 KB; truncated tail-first with a `[truncated]` marker on the LRA side. |
| `params` | `dict[str, Any] \| None` | no | Skill-specific, from the agent's tool-call arguments (case 3) or an FE-supplied params object (case 2 future). |
| `conversation_id` | `str` | yes | Equals LangGraph `thread_id` (1:1). |
| `conversation_history` | `list[dict[str, Any]] \| None` | no | OpenAI-format messages (`{"role": ..., "content": ..., "tool_call_id": ...}`). Capped at 20 messages OR 100 KB total, whichever first; truncate oldest first. |
| `retrieval_context` | `dict[str, Any] \| None` | no | LRA-defined envelope: `{"summary": str?, "sources": [{"source": str, "snippet": str, "score": float}]}`. Capped at 50 KB serialised. |
| `budget_ms` | `int \| None` | no | Computed as `min(int(descriptor.expected_latency_ms * 1.5), 120_000)` if not supplied by caller. |
| `action_run_id` | `str \| None` | no | **Reserved** for future `needs_input` resumption. Always `None` in v1. Not serialised into the outbound body (omitted via Pydantic `exclude_none=True`). |

**Prompt composition rules**:
- **Case 3** (agent native tool call): `prompt` = most-recent user turn content (verbatim, whitespace-trimmed); `params` = the tool-call arguments dict; `content` = agent-summarised recent retrieval evidence (optional); `retrieval_context` = structured AKB retrieval state when LRA has it.
- **Case 2** (slash dispatch): `prompt` = trailing text after `/<slash-command>` (whitespace-trimmed, preserved verbatim otherwise); `params` = `None` in v1 (FE-modal params flow is a future addition); `content` = agent-accumulated retrieval context from earlier turns in the same thread, if any; `retrieval_context` = same as case 3.

---

## LRA-internal additions to `RetrievalState`

Defined in [src/retrieval_agent/graph/state.py](../../../src/retrieval_agent/graph/state.py). Additive: new optional fields, no existing field changes.

| Field | Type | Default | Purpose |
|---|---|---|---|
| `was_skill_dispatch` | `bool` | `False` | Set by `skill_dispatch` node. Read by `finalize` to gate `extract_preference_signals()` and online-eval. Read by `judge` (defensive; judge already gates on empty `final_answer`). |
| `skill_dispatch_request` | `dict[str, Any] \| None` | `None` | Set by `route_entry` when a valid slash match is found. Carries `{skill_id: str, prompt: str, params: dict \| None}` to the `skill_dispatch` node. Cleared (set to `None`) after the node consumes it. |

**Public exposure**: neither field is added to `PublicState` — they are graph-internal. The artifact URL reaches FE via `state.messages` (the `ToolMessage` emitted by `skill_dispatch`), which PublicState already exposes.

**Reducer behaviour**: `was_skill_dispatch` uses last-write-wins (standard dict reducer). `skill_dispatch_request` is set exactly once per turn (by `route_entry`) and read exactly once (by `skill_dispatch`); no reducer concerns.

---

## Configuration settings model

Defined as `ThinkyActionsSettings` inside `src/retrieval_agent/core/config.py`, populated from `configs/infra.yaml` + env overrides (nested delimiter `__`).

| Field | Type | Default | Env |
|---|---|---|---|
| `enabled` | `bool` | `False` | `THINKY_ACTIONS__ENABLED` |
| `base_url` | `str` | `http://thinky-actions.ignition-internal.svc.cluster.local:8001` | `THINKY_ACTIONS__BASE_URL` |
| `proxy_secret` | `SecretStr` | (required when enabled) | `THINKY_ACTIONS__PROXY_SECRET` |
| `timeout_seconds` | `int` | `130` | `THINKY_ACTIONS__TIMEOUT_SECONDS` |
| `connect_timeout_seconds` | `int` | `5` | `THINKY_ACTIONS__CONNECT_TIMEOUT_SECONDS` |
| `catalog_ttl_seconds` | `int` | `300` | `THINKY_ACTIONS__CATALOG_TTL_SECONDS` |
| `artifact_proxy_prefix` | `str` | `/api/thinky-artifacts` | `THINKY_ACTIONS__ARTIFACT_PROXY_PREFIX` |

**Validation rules**:
- If `enabled=True` and `proxy_secret` missing → raise `ValidationError` at app startup. Fail loud.
- If `enabled=False` → none of the other fields are consulted.

---

## State transitions (case 2 vs case 3)

### Case 2 (slash)

```
START → route_entry
         │ (slash matched; skill_dispatch_request set)
         ▼
       skill_dispatch
         │ (ToolMessage emitted; was_skill_dispatch=True)
         ▼
       finalize (judge auto-skipped; prefs skipped; online-eval skipped)
         │
         ▼
        END
```

### Case 3 (free text, agent picks)

```
START → route_entry
         │ (no slash; fall-through)
         ▼
       conversational_gate
         │ (substantive + lane hint)
         ▼
       agent (bind_tools includes Thinky tools)
         │ (tool_calls include skill name)
         ▼
       tools (tool_node runs skill's _arun → ToolMessage w/ rewritten URL)
         │
         ▼
       reflect
         │ (deterministic checkpoint; may loop back to agent for additional tools)
         ▼
       agent (final text summarises "I generated a deck, link attached")
         │
         ▼
       finalize (judge may run on the summary text; prefs + online-eval normal)
         │
         ▼
        END
```

---

## Error-code taxonomy (in `ToolMessage` failure envelope)

Emitted by the tool wrapper's `_arun` on failure. Consumed by the agent (case 3) or rendered verbatim as the user-visible message (case 2).

| `error_code` | Cause | Example `error` message |
|---|---|---|
| `upstream_4xx` | HTTP 4xx from Thinky Actions (excluding 401/429 which get their own codes below) | "Skill `create-deck` rejected the request: missing required parameter `title`." |
| `upstream_401` | Secret mismatch | "Authentication to the skills service failed." (surfaced; not retried) |
| `upstream_404_skill` | Skill id not recognised server-side (catalog staleness) | "Skill `create-deck` is not available right now." (LRA triggers one-off catalog refresh before emitting) |
| `upstream_5xx` | HTTP 5xx (non-circuit) | "The skills service encountered an error running `create-deck`." |
| `circuit_breaker_open` | 503 with body fragment `"circuit breaker is open"` | "The skills service is temporarily unavailable." |
| `network_preflight` | `httpx.ConnectError` / `ConnectTimeout` after one retry | "Could not reach the skills service." |
| `timeout` | `httpx.ReadTimeout` or request exceeded client timeout | "The skill took too long to respond." |
| `malformed_upstream` | `status == "success"` but `artifact` missing, or JSON parse failure | "The skills service returned an unexpected response." |
| `missing_brief` | Tool wrapper received an empty or whitespace-only `prompt` (user typed a slash command with no brief) | "Please add a brief after /create-deck — e.g. '/create-deck a three-slide summary of our Q4 findings'." |
| `oversize_input` | LRA-side cap hit and truncation would be lossy | (LRA truncates silently per spec; this code is unused in v1 but reserved.) |
