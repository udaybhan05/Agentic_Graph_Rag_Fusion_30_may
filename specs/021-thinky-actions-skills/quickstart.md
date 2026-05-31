# Quickstart — Thinky Actions Skills Integration

For developers bringing the feature up on a laptop end-to-end. Assumes you have both repos checked out side-by-side:

```
~/work/langgraph-retrieval-agents/       # this repo
~/work/thinky-actions/                   # the skills service
```

---

## 1. Bring up Thinky Actions locally

From the thinky-actions repo (branch `feature/AI-565-fe-lra-split` or newer):

```bash
cd ~/work/thinky-actions
git checkout feature/AI-565-fe-lra-split
docker compose -f docker-compose.local.yml up --build
```

Wait for the service to bind. Verify:

```bash
curl -s http://localhost:8003/health
# expect: {"status":"ok"}

curl -s http://localhost:8003/api/v1/skills | jq '. | length'
# expect: 3
```

The local compose stack runs with auth bypassed — no `X-Thinky-Secret` needed to hit it from curl. LRA, however, always sends the header (below).

---

## 2. Configure LRA

Add to your local `.env` (this repo):

```bash
THINKY_ACTIONS__ENABLED=true
THINKY_ACTIONS__BASE_URL=http://localhost:8003
THINKY_ACTIONS__PROXY_SECRET=local-dev-secret-change-me
THINKY_ACTIONS__TIMEOUT_SECONDS=130
THINKY_ACTIONS__CONNECT_TIMEOUT_SECONDS=5
THINKY_ACTIONS__CATALOG_TTL_SECONDS=300
```

The local Thinky compose accepts any non-empty secret; the `local-dev-secret-change-me` value matches the thinky-actions local default.

---

## 3. Start LRA

```bash
cd ~/work/langgraph-retrieval-agents
make agent-real
```

Watch startup logs. You should see, within a few seconds:

```
thinky_actions_catalog_loaded  count=3  skills=["html-presentation","html-landing-pages","powerpoint-deck"]
```

If the catalog failed:

```
thinky_actions_catalog_fetch_failed  error=...  retry_in_seconds=300
```

LRA still boots. Fix the error, wait one TTL (or `curl -X POST http://localhost:8000/api/internal/debug/thinky-refresh` if the dev refresh endpoint is enabled), and it will pick up the catalog.

---

## 4. Verify tool discovery

```bash
curl -s http://localhost:8000/api/glass-box/tools | jq '.tools[] | select(.id | startswith("html-") or . == "powerpoint-deck") | .id'
```

Expect the three Thinky skill ids.

---

## 5. Smoke test — case 3 (free text)

```bash
curl -s http://localhost:8000/api/internal/query \
  -H "Content-Type: application/json" \
  -H "X-User-ID: dev-user-1" \
  -H "X-Correlation-ID: smoke-case-3-$(date +%s)" \
  -d '{
    "query": "Create a short HTML deck summarising what we know about Q4 attrition.",
    "conversation_id": "smoke-thread-1",
    "user_context": {"user_id": "dev-user-1"},
    "tools": [
      {"name": "html-presentation", "description": "Create a single-file HTML slide deck on brand.", "parameters": {"type":"object","properties":{},"required":[]}}
    ]
  }' | jq '.answer, .sources, (.execution_meta // {})'
```

In the response, look for a ToolMessage-derived artifact link of the shape `/api/thinky-artifacts/smoke-thread-1/...`. If you see `/artifacts/smoke-thread-1/...` (raw Thinky path), the URL rewrite regressed — fail the smoke test.

---

## 6. Smoke test — case 2 (slash command)

```bash
curl -s http://localhost:8000/api/internal/query \
  -H "Content-Type: application/json" \
  -H "X-User-ID: dev-user-1" \
  -H "X-Correlation-ID: smoke-case-2-$(date +%s)" \
  -d '{
    "query": "/create-presentation A three-slide deck about Thinky Actions integration.",
    "conversation_id": "smoke-thread-2",
    "user_context": {"user_id": "dev-user-1"},
    "tools": [
      {"name": "html-presentation", "description": "...", "parameters": {"type":"object","properties":{},"required":[]}}
    ]
  }' | jq
```

Inspect the trace:
- `execution_meta.tool_rounds` should be 1.
- No gate / agent LLM calls should appear in Phoenix for this turn — only the Thinky outbound HTTPX call (which is filtered from spans) and a minimal finalize span.
- The artifact link again must be `/api/thinky-artifacts/...`.

---

## 7. Verify guardrails

### Cross-session preferences not polluted by slash commands

```bash
curl -s http://localhost:8000/api/internal/query \
  -H "Content-Type: application/json" \
  -H "X-User-ID: dev-user-1" \
  -d '{"query": "/create-deck in euros, three slides only.", "conversation_id": "smoke-thread-3", "user_context": {"user_id": "dev-user-1"}, "tools": [...]}'

# Then inspect the cross-session memory store (backend-dependent):
# Postgres:   SELECT * FROM langgraph_store WHERE key LIKE '%dev-user-1%preferences%';
# Memory:     only available via debug endpoint.
# Expect: no currency preference "EUR" was persisted.
```

### Judge skipped on case 2

In Phoenix UI (`make phoenix-up`), filter traces for the case-2 smoke request. There should be no `judge.*` child spans. `execution_meta.judge_skip_reason` should be `"no_final_answer"`.

### Online eval skipped on case 2

In Phoenix annotations: the case-2 trace should have zero annotations of type `hallucination`, `qa`, `relevance`, `faithfulness`, `answer_relevancy` (since the online-eval path is gated by `was_skill_dispatch`).

---

## 8. Rollback

Flip the flag:

```bash
echo "THINKY_ACTIONS__ENABLED=false" >> .env
make agent-real  # or restart
```

Expected post-rollback behaviour:
- `GET /api/glass-box/tools` no longer lists Thinky tools.
- `/create-*` slash commands pass through untouched (the gate sees the raw text, the agent treats it as free text).
- All non-skill flows identical to pre-feature baseline.

Run the golden suite to confirm zero regression:

```bash
make golden-suite
```

---

## 9. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Startup error `thinky_actions.proxy_secret: missing` | `ENABLED=true` but no secret in `.env` | Set `THINKY_ACTIONS__PROXY_SECRET` or flip `ENABLED=false`. |
| Every call returns `error_code: upstream_401` | Secret mismatch | Align local `.env` value with the thinky-actions compose default. |
| Catalog stays empty after boot | Thinky Actions unreachable | `docker compose -f docker-compose.local.yml ps`; verify port 8003 bound; check corporate proxy vars (unset `HTTP_PROXY` if leaking). |
| Artifact link in chat is `/artifacts/...` (not `/api/thinky-artifacts/...`) | URL rewrite not applied | Check `thinky_loader` injected the wrapper; check `artifact_proxy_prefix` config didn't get overridden to empty. |
| Case 2 slash command produces an empty answer with no artifact | Slash matched a skill but Thinky returned failure; failure envelope rendered as user-visible message | Inspect logs for the correlation id; read the `error` / `error_code` in the surfaced ToolMessage. |
| `max_tool_iterations` exceeded mid-conversation | Thinky tool not added to zero_cost | Verify `configs/tools.yaml` has `zero_cost: true` for the skill id (or rely on loader default). |
