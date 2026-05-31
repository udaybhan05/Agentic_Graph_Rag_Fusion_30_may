# Contract: Config, env vars, and RetrievalState additions

All additions are additive. Nothing in this feature removes or renames existing config keys, env vars, or state fields.

---

## New env vars

| Env var | Type | Default | Meaning |
|---|---|---|---|
| `THINKY_ACTIONS__ENABLED` | bool | `false` | Master feature flag. When `false`, LRA skips catalog fetch, binds zero Thinky tools, and `route_entry` skips slash parsing. |
| `THINKY_ACTIONS__BASE_URL` | str | `http://thinky-actions.ignition-internal.svc.cluster.local:8001` | Thinky Actions base URL. Local dev override: `http://localhost:8003`. |
| `THINKY_ACTIONS__PROXY_SECRET` | secret | (required when `ENABLED=true`) | Shared secret. Loaded via `pydantic.SecretStr`. Provisioned by GSM in the same way as `KNOWLEDGE_BASE__PROXY_SECRET`. |
| `THINKY_ACTIONS__TIMEOUT_SECONDS` | int | `130` | Per-call HTTP timeout. Server hard cap is 120 s; LRA adds 10 s of headroom so a server-side timeout wins before the client does. |
| `THINKY_ACTIONS__CONNECT_TIMEOUT_SECONDS` | int | `5` | TCP connect timeout. Also the boundary used to decide whether to retry (only connect-timeout errors are pre-flight and safe to retry). |
| `THINKY_ACTIONS__CATALOG_TTL_SECONDS` | int | `300` | Background refresh interval for the skills catalog. |
| `THINKY_ACTIONS__ARTIFACT_PROXY_PREFIX` | str | `/api/thinky-artifacts` | Path prefix the tool wrapper rewrites artifact URLs to. Must match the route GBBE exposes to FE. |

**Startup validation**: If `ENABLED=true` and `PROXY_SECRET` is empty, the app MUST fail startup with a clear Pydantic `ValidationError` (`thinky_actions.proxy_secret: missing`).

---

## `configs/infra.yaml` additions

Append at the top level:

```yaml
thinky_actions:
  enabled: false
  base_url: http://thinky-actions.ignition-internal.svc.cluster.local:8001
  # proxy_secret: loaded from env only; never commit to YAML
  timeout_seconds: 130
  connect_timeout_seconds: 5
  catalog_ttl_seconds: 300
  artifact_proxy_prefix: /api/thinky-artifacts
```

---

## `configs/tools.yaml` additions

Per-tool overrides for Thinky skill tools. The loader applies these defaults automatically for every Thinky-origin tool; explicit entries here override.

```yaml
tools:
  # Thinky-origin tools — overrides:
  powerpoint-deck:
    max_result_chars: 0      # prevent truncation of artifact metadata
    zero_cost: true           # do not count toward max_tool_iterations
  html-presentation:
    max_result_chars: 0
    zero_cost: true
  html-landing-pages:
    max_result_chars: 0
    zero_cost: true
```

**Default behaviour when a Thinky tool is not enumerated here**: `thinky_loader` injects `{max_result_chars: 0, zero_cost: true}` at tool-construction time. Enumerating is only needed to deviate from these defaults (e.g. an expensive future skill that should count against the budget).

---

## `RetrievalState` additions (graph/state.py)

```python
class RetrievalState(TypedDict, total=False):
    # ... existing fields unchanged ...

    was_skill_dispatch: bool
    # Set by skill_dispatch node. Read by finalize (gates prefs + online-eval)
    # and observers. Default False (LangGraph treats missing as falsy on .get()).

    skill_dispatch_request: dict[str, Any] | None
    # Set by route_entry when a valid slash match is found.
    # Shape: {"skill_id": str, "prompt": str, "params": dict[str, Any] | None}
    # Cleared (set to None) by skill_dispatch after consumption.
```

**Reducer**: neither field is in `PublicState`. Both use LangGraph's default last-write-wins semantics (no custom reducer needed).

**Backwards compatibility**: Existing checkpoints without these fields are readable — `.get("was_skill_dispatch", False)` is always safe.

---

## `PublicState` — NO CHANGES

Artifact URLs reach FE via `state.messages` (the `ToolMessage` emitted by `skill_dispatch` or `tool_node`), which `PublicState` already exposes. No new field is added; no FE protocol change required beyond GBBE's artifact proxy route (owned by GBBE team, out of scope here).

---

## Feature-flag semantics

| `THINKY_ACTIONS__ENABLED` | Effect |
|---|---|
| `false` | Catalog fetch disabled. Background refresh task not started. `agent_node.bind_tools(...)` receives only AKB tools. `route_entry` skips slash detection entirely (leading `/` in a message is passed through untouched, so the gate + agent see the original text — this matches pre-feature behaviour exactly). `GET /api/glass-box/tools` returns only non-Thinky tools. |
| `true` | Catalog fetch attempted at startup. On success: Thinky tools registered and bound. On failure: warning logged, retry scheduled, LRA continues to boot. `route_entry` enables slash detection against the cached catalog. `GET /api/glass-box/tools` merges Thinky tools into the listing. |

**Rollback**: flip `THINKY_ACTIONS__ENABLED=false` and restart. No migration, no state cleanup. Any in-flight conversations that had already dispatched a Thinky call will see their ToolMessages in history; they render harmlessly as opaque content once the integration is off.

---

## Observability hooks

For every outbound Thinky call (both `list_skills` and `execute_lra`), the client logs a structured record:

```python
logger.info(
    "thinky_actions_call",
    operation="execute_lra" | "list_skills",
    skill=<id or None>,
    status=<HTTP status or "error">,
    action_run_id=<response value or None>,
    latency_ms=<observed client-side>,
    error_code=<taxonomy value or None>,
    correlation_id=<from contextvar>,
    user_id=<from contextvar>,
)
```

No OTel span is created by the LRA client — HTTPX auto-instrumentation already emits one, which is then filtered by `observability/client.py._should_filter_span()`. Keep it this way. Trace stitching to Phoenix is deferred (see spec's "Out of scope").
