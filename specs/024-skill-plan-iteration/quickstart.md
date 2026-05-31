# Quickstart: Skill plan-trace + structured iteration

Phase 1 validation steps for spec 024. Each track has a dev-loop validation block plus a deploy-validation block.

---

## Pre-requisites

- thinky-actions repo cloned at `~/Documents/azure_repos/thinky-actions`.
- LRA repo cloned at `~/Documents/azure_repos/langgraph-retrieval-agents`.
- GBBE repo cloned at `~/Documents/azure_repos/glass-box-be`.
- glass-box-fe repo cloned at `~/Documents/azure_repos/glass-box-fe`.
- `kubectl` configured against the dev cluster (`ignition-internal` namespace).
- GCS bucket access for the artifact bucket (existing, no new creds).

---

## Track A — thinky-actions Track 2B core

**Goal**: powerpoint-deck on planner+renderer with plan sidecar.

### Dev validation

```bash
cd ~/Documents/azure_repos/thinky-actions

# Install new deps
uv sync

# Unit tests for the planner / renderer / persistence path
CHECKPOINTER__BACKEND=memory uv run pytest tests/unit/test_planner.py \
  tests/unit/test_powerpoint_renderer.py \
  tests/unit/test_persistence.py \
  tests/unit/test_render_dispatch.py \
  tests/unit/test_planning_models.py \
  -v

# Determinism regression (100-trial byte-identical)
uv run pytest tests/unit/test_powerpoint_renderer.py::test_renderer_byte_identical_100_trials -v

# Mode dispatch test: SKILL.md frontmatter mode: planner_renderer routes to new path
uv run pytest tests/unit/test_executor_mode_dispatch.py -v

# Integration (compose-stack required, opt-in)
docker compose up -d
RUN_INTEGRATION=1 uv run pytest tests/integration/test_planner_renderer_e2e.py -v
```

### Deploy validation

```bash
# After PR-A merges and rolls out
kubectl logs -n ignition-internal deploy/thinky-actions --since=1h \
  | grep "iteration_usage\|plan_persisted\|brand_validation"

# Trigger a deck generation via FE or curl
curl -X POST https://thinky-actions-internal-api-dev.emagine.org/api/v1/execute_lra \
  -H "Content-Type: application/json" \
  -H "X-User-ID: dev-user" \
  -d '{"skill_id": "powerpoint-deck", "request": "Q3 sales review", ...}'

# Inspect the response — should include plan_id, plan_summary, plan_url
# Inspect the artifact zip — should include plan.json sidecar alongside .pptx
```

### Acceptance gate

- [ ] powerpoint-deck p50 ≤ 30 s on golden set (5 fixtures).
- [ ] 100 % brand pass on golden set.
- [ ] 100-trial byte-identical re-render on representative plan.
- [ ] `plan.json` sidecar present in the artifact folder for every successful generation.
- [ ] `mode: llm_loop` path unchanged for any skill not yet ported (backward compat).

---

## Track B — Iteration endpoint

**Goal**: `/api/v1/skills/edit` for powerpoint-deck.

### Dev validation

```bash
cd ~/Documents/azure_repos/thinky-actions

CHECKPOINTER__BACKEND=memory uv run pytest tests/unit/test_patcher.py \
  tests/unit/test_skill_edit_route.py \
  tests/unit/test_skill_plans_route.py \
  -v

# Iteration round-trip on golden fixtures
uv run pytest tests/unit/test_iteration_golden_fixtures.py -v

# Confidence floor rejection
uv run pytest tests/unit/test_patcher.py::test_low_confidence_rejected -v
```

### Deploy validation

```bash
# After PR-A and PR-B both deploy
PRIOR_PLAN_ID="<from a previous deck generation>"
curl -X POST https://thinky-actions-internal-api-dev.emagine.org/api/v1/skills/edit \
  -H "Content-Type: application/json" \
  -H "X-User-ID: dev-user" \
  -d "{\"prior_plan_id\": \"$PRIOR_PLAN_ID\", \"change_request\": \"change slide 2 title to Q3 Highlights\", \"thread_id\": \"...\", \"skill_id\": \"powerpoint-deck\"}"

# Verify response carries new plan_id with parent_plan_id == PRIOR_PLAN_ID
# Verify latency < 10 s

# Test the rewind path
curl -X GET https://thinky-actions-internal-api-dev.emagine.org/api/v1/skill-plans/$PRIOR_PLAN_ID
# Verify the prior plan content is intact
```

### Acceptance gate

- [ ] Iteration p50 ≤ 8 s for powerpoint-deck on iteration golden fixtures.
- [ ] Confidence-floor rejection visible in logs and surfaces 422 with clear message.
- [ ] Multi-revision tree shape correct: parent pointers chain v1 → v1.1 → v1.2 → v1.3.
- [ ] Validation-error retry visible (test fixture forces a first-attempt invalid patch, succeeds on retry).
- [ ] `GET /api/v1/skill-plans/{plan_id}` returns the plan; 404 on miss.

---

## Track C — LRA passthrough + agent prompt

**Goal**: LRA carries plan to FE; agent dispatches edit endpoint when user iterates.

### Dev validation

```bash
cd ~/Documents/azure_repos/langgraph-retrieval-agents

CHECKPOINTER__BACKEND=memory uv run pytest \
  tests/unit/test_cross_session_plan_record.py \
  tests/unit/test_slash_dispatch_iteration.py \
  tests/unit/test_tool_node_plan_meta.py \
  tests/unit/test_agent_iteration_intent.py \
  -v

# Integration (compose-stack required, opt-in)
RUN_INTEGRATION=1 uv run pytest tests/integration/test_iteration_e2e.py -v
```

### Deploy validation

```bash
# After PR-C deploys
kubectl logs -n ignition-internal deploy/retrieval-agents --since=1h \
  | grep "tool_output_metas\|prior_plan_id\|cross_session_plan"

# Generate deck → ask agent to "change slide 2 title" → verify
# - LRA receives the iteration intent
# - tool args carry prior_plan_id
# - dispatch goes to /api/v1/skills/edit (not /execute_lra)
# - FE receives plan_summary + plan_id in tool_output_metas
```

### Acceptance gate

- [ ] LRA detects iteration intent on test scenarios.
- [ ] `tool_output_metas` carries `plan_id`, `plan_summary`, `plan_url` end-to-end.
- [ ] Cross-session memory record written on every successful skill call carrying a plan.
- [ ] Agent prompt produces correct tool args on iteration scenarios (prior_plan_id present in tool args, not just text).

---

## Track D — GBBE plan-proxy

**Goal**: GBBE serves plan.json under existing artifact authz.

### Dev validation

```bash
cd ~/Documents/azure_repos/glass-box-be

npm test -- thinky-actions/plan-proxy.spec.ts

# Manual:
npm run start:dev
curl http://localhost:3000/api/skill-plans/<plan_id> \
  -H "Authorization: Bearer <test-token>"
```

### Deploy validation

```bash
# After PR-D deploys
curl -X GET https://glass-box-internal-api-dev.emagine.org/api/skill-plans/<plan_id> \
  -H "Authorization: Bearer <jwt>"

# Verify:
# - 200 with full plan JSON for legitimate user
# - 403 for cross-thread fetch (different user)
# - 404 for missing plan_id
```

### Acceptance gate

- [ ] GBBE proxies `/api/skill-plans/:planId` with correct authz.
- [ ] Authz: legitimate user 200, cross-thread 403, missing 404.

---

## Track E — FE plan-trace UI

**Goal**: Render plan in tool-details collapsible. Edit affordances.

### Dev validation

```bash
cd ~/Documents/azure_repos/glass-box-fe

npm install
npm test -- features/chat/components/ToolDetails

npm run dev
# Open http://localhost:5173, generate a deck, expand tool details, click Edit slide 2
```

### Deploy validation

User-facing E2E:
1. Generate a deck via the FE.
2. Verify inline 4-bullet summary visible immediately under the tool result.
3. Click "View details ▾" — verify expanded view shows per-slide entries.
4. Click "Edit slide 2" — verify chat input populated with structured prompt.
5. Type "change to 'Q3 Highlights'" and submit.
6. Verify the next response is faster than the original generation (UI shows iteration latency in dev mode).

### Acceptance gate

- [ ] FE renders inline 4-bullet summary for every plan-bearing skill call.
- [ ] Expanded view shows per-slide / per-section entries.
- [ ] Edit affordance populates chat input correctly.
- [ ] Skills on `mode: llm_loop` (legacy) render artifact link only — no broken UI.

---

## Track F — html-presentation extension

**Goal**: planner+renderer for html-presentation with ~12 typed components.

### Dev validation

```bash
cd ~/Documents/azure_repos/thinky-actions

CHECKPOINTER__BACKEND=memory uv run pytest \
  tests/unit/test_html_presentation_renderer.py \
  tests/unit/test_html_presentation_components.py \
  tests/unit/test_freeform_sanitiser.py \
  -v

# Per-component tests (one per component module)
uv run pytest tests/unit/test_html_presentation_components/ -v
```

### Deploy validation

Generate a representative html-presentation, verify:
- p50 ≤ 50 s.
- Plan sidecar present.
- Iteration on the same plan (e.g. "change the agenda slide") completes in ≤ 10 s.
- Brand validation passes 100 % on golden set.

### Acceptance gate

- [ ] html-presentation p50 ≤ 50 s on golden set.
- [ ] 100 % brand pass.
- [ ] Iteration p50 ≤ 10 s.
- [ ] Per-component tests pass.
- [ ] Freeform sanitiser unit tests pass (XSS vectors blocked, brand-approved markup passes).

---

## Track G — html-landing-pages extension

**Goal**: Full ~30-component library for html-landing-pages.

### Dev validation

```bash
cd ~/Documents/azure_repos/thinky-actions

CHECKPOINTER__BACKEND=memory uv run pytest \
  tests/unit/test_html_landing_renderer.py \
  tests/unit/test_html_landing_components.py \
  tests/unit/test_freeform_telemetry.py \
  -v

# Component-by-component tests
uv run pytest tests/unit/test_html_landing_components/ -v
```

### Deploy validation

- Generate 20 landing pages from the golden set.
- Inspect freeform-section telemetry: rate ≤ 15 %.
- Inspect any flagged freeform shapes for promotion candidates.
- Iterate on each: change a hero, remove a section, swap a CTA. All ≤ 10 s.

### Acceptance gate

- [ ] html-landing-pages p50 ≤ 50 s on golden set.
- [ ] 100 % brand pass.
- [ ] Iteration p50 ≤ 10 s.
- [ ] Freeform-section rate ≤ 15 % on golden set.
- [ ] Freeform-promotion telemetry surfaces ≥ 1 candidate after 100 generations on dev (sanity check that promotion path works).

---

## Cross-cutting validation (post-Track G)

### End-to-end iteration adoption (SC-005)

After Track E + F + G are live, watch for 2 weeks. Target: ≥ 30 % of skill calls within an active thread are iterations rather than full regenerations.

```bash
# Dashboard query (Phoenix or equivalent observability surface)
# Filter: spans with parent_plan_id != None / total skill spans within active threads
```

### Cost (constitutional gate)

```bash
# Compare avg cost per /execute_lra (full regen) vs avg cost per /skills/edit (iteration)
# Target: iteration cost ≤ 20 % of full regen cost
```

### Determinism (constitutional gate)

```bash
# Nightly job runs the 100-trial byte-identical regression on the dev cluster
# Alert on any non-zero diff
```
