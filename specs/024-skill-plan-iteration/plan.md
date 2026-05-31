# Implementation Plan: Skill plan-trace as canonical artifact + structured iteration

**Branch**: `024-skill-plan-iteration` | **Date**: 2026-04-27 | **Spec**: [spec.md](./spec.md)
**Input**: Feature specification from `/specs/024-skill-plan-iteration/spec.md`

## Summary

The artifact (`.pptx` or `.html`) becomes a deterministic projection of a typed, persisted **plan**. The plan is the canonical record of what was generated and why; the file the user downloads is just a render of the plan. This unlocks four things, in priority order: (1) iteration via JSON Patch ops on the prior plan, dropping iteration latency from 70-180 s to under 10 s; (2) plan trace exposed in the FE tool-details collapsible so users can reference slides/sections by index; (3) brand and rendering determinism; (4) revision tree with rewind/fork.

The pattern lands in seven sequential PRs (Tracks A through G). Track A ships powerpoint-deck on planner+renderer with a plan sidecar. Tracks B-D add iteration end-to-end across thinky-actions, LRA, and GBBE. Track E delivers the FE plan-trace UI. Tracks F and G extend the planner+renderer pattern to html-presentation and html-landing-pages with a typed component library plus a sanitised freeform escape hatch.

Key technical bets: structured-output planner via Instructor + LiteLLM; deterministic Python renderer using python-pptx (decks) and Jinja2 (HTML); RFC 6902 JSON Patch ops for iteration; GCS for durable plan persistence; LangGraph cross-session memory for hot per-thread plan summaries; `bleach` for HTML sanitisation.

## Technical Context

**Languages / Versions**:
- thinky-actions, LRA: Python 3.13
- GBBE: TypeScript / NestJS (existing)
- glass-box-fe: TypeScript / React (existing)

**Primary Dependencies (new + existing)**:
- thinky-actions (existing): LiteLLM 1.83+, Instructor 1.15+, python-pptx, Pydantic 2.x, FastAPI, Loguru, google-cloud-storage
- thinky-actions (new for this spec): `jsonpatch` (RFC 6902 ops), `Jinja2` (HTML rendering), `bleach` (HTML sanitiser allowlist)
- LRA (existing): LangGraph 1.x, langchain-core, FastAPI, AG-UI / SSE
- LRA (new for this spec): none — uses existing cross-session store + http_client

**Storage**:
- Durable plan record: GCS, same bucket as artifact zips, path `plans/{thread_id}/{skill_id}/{plan_id}.json`. Same retention as artifacts.
- Hot plan record: LangGraph cross-session store on LRA, keyed `(thread_id, skill_id) → {latest_plan_id, summary, schema_version, template_library_version}`. Stores summary only, not full plan.

**Testing**:
- Unit: pytest with `@pytest.mark.asyncio` for async tests, class-based organization, `unittest.mock` for mocking.
- Integration: opt-in compose-stack tests for full end-to-end flow. Marked `@pytest.mark.integration`.
- Determinism: 100-trial byte-identical regression on representative plans. Marked `@pytest.mark.smoke`.
- Golden set: 5 fixtures per skill (15 total) covering common shapes; each carries an expected plan JSON and a brand-pass/fail matrix.

**Target Platform**: Linux containers on GKE (existing — `ignition-internal` namespace). No platform changes.

**Project Type**: Multi-service web platform.

**Performance Goals** (acceptance gates from spec, by skill):

| Skill | First-call p50 | First-call p95 | Iteration p50 | Iteration p95 |
|---|---|---|---|---|
| powerpoint-deck | ≤ 30 s | ≤ 60 s | ≤ 8 s | ≤ 15 s |
| html-presentation | ≤ 50 s | ≤ 90 s | ≤ 10 s | ≤ 20 s |
| html-landing-pages | ≤ 50 s | ≤ 90 s | ≤ 10 s | ≤ 20 s |

**Constraints**:
- 240 s end-to-end skill budget enforced upstream (LRA `_BUDGET_HARD_CAP_MS`, thinky-actions `BUDGET_MS_MAX`). This spec does not raise the cap.
- 9 000-token per-LLM-response cap from PR 22072. Planner and patcher calls stay well below this.
- Existing endpoints unchanged in shape. New fields are additive only. No new authentication surface.

**Scale / Scope**:
- 3 skills end-state, 7 PRs across 4 repos.
- ~30 typed components for html-landing-pages, ~12 for html-presentation, 11 layouts already specced for powerpoint-deck.
- Plans are 5-15 KB each. Per-thread state ≤ 10 KB even after a long iteration chain.

## Constitution Check

The repository's `.specify/memory/constitution.md` is a placeholder. The constitutional gates this plan must clear are taken from the spec's "Acceptance Gates" + the user-supplied gates:

| Gate | Status | Justification |
|---|---|---|
| **Quality preservation** — golden-set diff; pre/post brand-check matrix ≥ equal before merge per track | Pass | Golden-set fixtures defined per skill in Phase 1; brand validator runs both pre-render (Pydantic) and post-render (existing brand-engine). No skill ports to planner+renderer until its golden set is at parity with the LLM-loop baseline. |
| **Cost** — per-iteration cost ≤ 20 % of full regeneration | Pass | Patcher LLM call is ~5 K input + ~500 output tokens vs planner ~10 K input + ~3 K output. Renderer is zero LLM. Token telemetry on the new edit endpoint vs `/execute_lra` verifies the bound. |
| **Backward compat** — existing endpoints unchanged in shape | Pass | `ArtifactResponse` gains optional fields (`plan_id`, `plan_summary`, `plan_url`). LRA's `tool_output_metas` extension is additive. GBBE's new routes are additive. Skills not yet ported keep `mode: llm_loop`. |
| **Latency targets** per Track A-G acceptance gates | Pass | Targets derived from spec; gating-test plan in `quickstart.md`. |
| **Minimal blast radius** — each track independently revertable | Pass | Tracks A-G each scope to one PR per repo. The `mode: planner_renderer` frontmatter flag means a revert flips the skill back to `llm_loop`. Iteration features live behind a separate endpoint. |
| **Configuration over code** for tunables | Pass | `patcher_confidence_floor`, `max_freeform_section_rate`, `template_library_version`, schema versions all live in `core/config.py:PlanningSettings`. |
| **Determinism guarantee** for the renderer | Pass | Pure Python. No clocks, no RNG, no subprocess output. python-pptx + Jinja2 versions pinned. PPT metadata timestamps overridden to a fixed sentinel. Verified by 100-trial byte-identical regression. |

No gate violations. No entries in Complexity Tracking required.

## Project Structure

### Documentation (this feature)

```text
specs/024-skill-plan-iteration/
├── plan.md              # this file
├── spec.md              # phase -1 (already written)
├── research.md          # phase 0 — design decisions per topic
├── data-model.md        # phase 1 — entities + relationships
├── quickstart.md        # phase 1 — per-track validation steps
├── contracts/
│   ├── planner_renderer_contract.md
│   ├── iteration_endpoint_contract.md
│   ├── plan_persistence_contract.md
│   └── frontend_payload_contract.md
├── checklists/
│   └── requirements.md  # phase -1 (already written)
└── tasks.md             # phase 2 (created by /speckit-tasks)
```

### Source code (across repositories)

```text
# thinky-actions (primary)
src/thinky_actions/
├── api/
│   ├── models.py                                # MODIFIED: ArtifactResponse += plan_id, plan_summary, plan_url
│   └── routes/
│       ├── execute.py                           # MODIFIED: passes plan fields through
│       ├── skill_edit.py                        # NEW: POST /api/v1/skills/edit
│       └── skill_plans.py                       # NEW: GET /api/v1/skill-plans/{plan_id}, /history (P3)
├── core/
│   └── config.py                                # MODIFIED: PlanningSettings model
├── skills/
│   ├── executor.py                              # MODIFIED: per-skill mode dispatch
│   ├── planning/                                # NEW PACKAGE
│   │   ├── __init__.py
│   │   ├── planner.py
│   │   ├── patcher.py
│   │   ├── persistence.py
│   │   └── render_dispatch.py
│   ├── powerpoint_deck/
│   │   ├── plan.py                              # MODIFIED: extends PR 22064 models with revision metadata
│   │   └── renderer.py                          # NEW
│   ├── html_presentation/                       # NEW PACKAGE (Track F)
│   │   ├── plan.py
│   │   ├── renderer.py
│   │   └── components/                          # ~12 modules
│   └── html_landing_pages/                      # NEW PACKAGE (Track G)
│       ├── plan.py
│       ├── renderer.py
│       └── components/                          # ~30 modules
skills/
├── powerpoint-deck/SKILL.md                     # MODIFIED: frontmatter mode
├── html-presentation/SKILL.md                   # MODIFIED (Track F)
└── html-landing-pages/SKILL.md                  # MODIFIED (Track G)
tests/
├── unit/                                        # 12+ pins per track
├── integration/                                 # opt-in compose-stack
└── fixtures/golden_plans/                       # NEW: 15 plan/artifact pairs

# langgraph-retrieval-agents (secondary)
src/retrieval_agent/
├── core/http_client.py                          # MODIFIED: call_thinky_skill_edit() wrapper
└── graph/
    ├── cross_session_memory.py                  # MODIFIED: record_plan() helper
    └── nodes/
        ├── agent.py                             # MODIFIED: prompt teaches iteration intent
        ├── slash_dispatch.py                    # MODIFIED: routes to /skills/edit when prior_plan_id present
        └── tool_node.py                         # MODIFIED: forwards plan fields in tool_output_metas

# glass-box-be (proxy)
src/thinky-actions/
├── thinky-actions.controller.ts                 # MODIFIED: 2 new proxy routes
└── thinky-actions.service.ts                    # MODIFIED: plan fetch helper

# glass-box-fe (UI)
src/
├── api/endpoints/skillPlans.ts                  # NEW
└── features/chat/
    ├── components/ToolDetails/
    │   ├── SkillPlanSummary.tsx                 # NEW
    │   ├── SkillPlanExpanded.tsx                # NEW
    │   └── index.ts                             # MODIFIED: dispatch by tool_call_meta.plan_id
    └── utils/dispatchSkillEdit.ts               # NEW
```

**Structure decision**: each repo keeps its existing layout. The new code is grouped by responsibility — `planning/` package in thinky-actions for cross-skill helpers; per-skill packages for skill-specific plan + renderer + components. No structural reorganisation of existing code.

## Implementation Tracks (sequenced PRs)

### Track A — thinky-actions Track 2B core (PR-A, ~3-5 days)

**Goal**: powerpoint-deck on planner + renderer with plan sidecar. No iteration yet.

**Deliverables**:
- `planning/planner.py` — Instructor structured-output call. Retry once on `ValidationError` with the error appended to the next user message. Hard-cap retry depth at 1.
- `powerpoint_deck/renderer.py` — pure Python, python-pptx. Bundled brand template library. Brand-engine validator runs post-render.
- `planning/persistence.py` — GCS save_plan / load_plan. Sidecar in the artifact folder. Async fire-and-forget on save with retry on transient failure.
- `planning/render_dispatch.py` — dispatches by `skill_id` to the correct renderer.
- `executor.py` — reads SKILL.md frontmatter for `mode: planner_renderer`, bypasses the LLM loop. Mode `llm_loop` preserved for any skill not yet ported.
- `api/models.py` — `ArtifactResponse` gains optional `plan_id`, `plan_summary`, `plan_url`.
- `skills/powerpoint-deck/SKILL.md` — frontmatter `mode: planner_renderer`. Body trimmed to planning guidance only.
- 12+ unit tests. Integration test for end-to-end on the golden set.

**Acceptance gate**: powerpoint-deck p50 ≤ 30 s on golden set, 100 % brand pass, byte-identical re-render across 100 trials, plan.json sidecar present.

### Track B — Iteration endpoint (PR-B, ~2 days)

**Goal**: `/api/v1/skills/edit` for powerpoint-deck. Confidence-gated patcher.

**Deliverables**:
- `planning/patcher.py` — Instructor call returning `{operations: list[PatchOp], confidence: float}`. `jsonpatch` library applies ops deterministically.
- `api/routes/skill_edit.py` — pipeline: load prior plan → patcher → confidence check → apply → re-validate → render → persist new revision.
- `api/routes/skill_plans.py` — `GET /api/v1/skill-plans/{plan_id}` (read-only).
- `core/config.py` — `PlanningSettings.patcher_confidence_floor` default 0.5.
- Tests: patcher round-trip, confidence-floor rejection, validation-error retry, multi-revision tree shape.

**Acceptance gate**: iteration p50 ≤ 8 s for powerpoint-deck on iteration golden fixtures; confidence-floor rejection visible.

### Track C — LRA passthrough + agent prompt (PR-C, ~1 day)

**Goal**: LRA surfaces plan to FE; agent dispatches edit endpoint when user iterates.

**Deliverables**:
- `tool_node._build_tool_output_metas` — extended to forward `plan_id`, `plan_summary`, `plan_url`.
- `agent.py` system prompt — gains iteration-intent section. Conservative trigger: only when user references a slide/section by index AND a prior plan exists in cross-session memory.
- `slash_dispatch.py` — when `prior_plan_id` is present, dispatches to `call_thinky_skill_edit`.
- `cross_session_memory.py` — `record_plan(thread_id, skill_id, plan_id, summary)` helper.
- Tests: agent prompt produces correct tool args; tool_node forwards fields; cross-session memory write/read.

**Acceptance gate**: LRA detects iteration intent on test scenarios; tool_output_metas carries plan fields end-to-end.

### Track D — GBBE plan-proxy (PR-D, ~half-day)

**Goal**: GBBE serves plan.json under existing artifact authz.

**Deliverables**:
- `GET /api/skill-plans/:planId` route. Decode planId → conv_id → check authz → proxy.
- `GET /api/skill-plans/:threadId/history` (P3, optional in v1).
- Tests: authz check, proxy round-trip.

**Acceptance gate**: GBBE proxies plan.json with correct authz; missing plan returns 404 with the standard NestJS error envelope.

### Track E — FE plan-trace UI (PR-E, depends on FE team)

**Goal**: Render plan in tool-details. Edit affordances.

**Deliverables**:
- `SkillPlanSummary.tsx` — 4-bullet summary inline.
- `SkillPlanExpanded.tsx` — collapsible slide-by-slide / section-by-section view, per-item edit affordances.
- `ToolDetails/index.ts` — dispatch when `tool_call_meta.plan_id` present.
- `skillPlans.ts` — fetches plan JSON from GBBE proxy.
- `dispatchSkillEdit.ts` — builds structured edit prompt; passes `prior_plan_id`.

**Acceptance gate**: FE renders summary inline + expanded view for every successful skill call; edit affordance populates input.

### Track F — html-presentation extension (PR-F, ~3-4 days)

**Goal**: Extend planner+renderer to html-presentation with ~12 typed components.

**Deliverables**:
- `html_presentation/plan.py` — `PresentationPlan` + `Section` + per-component prop models.
- `html_presentation/renderer.py` — Jinja2 + brand CSS injection. Calls into the freeform sanitiser when a section is `RawHtmlSection`.
- `html_presentation/components/` — ~12 modules, each with a Pydantic prop model + Jinja2 template. Components seeded from `references/component-library.md`.
- SKILL.md frontmatter mode change.
- Tests: per-component prop validation, renderer determinism, freeform-sanitiser, brand validation, freeform telemetry counter.

**Acceptance gate**: html-presentation p50 ≤ 50 s, 100 % brand pass; iteration p50 ≤ 10 s.

### Track G — html-landing-pages extension (PR-G, ~5-7 days)

**Goal**: Full component library for html-landing-pages.

**Deliverables**:
- `html_landing_pages/plan.py`, `renderer.py` (renderer engine shared with Track F).
- `html_landing_pages/components/` — ~30 modules covering Hero, Feature, Testimonial, Pricing, FAQ, CTA, Footer variants. `RawHtmlSection` escape hatch.
- Freeform-section telemetry: counter per skill + alert when freeform rate exceeds `max_freeform_section_rate` (default 0.15).
- SKILL.md frontmatter mode change.
- Tests: per-component validation, freeform telemetry, golden-set fixtures.

**Acceptance gate**: html-landing-pages p50 ≤ 50 s, 100 % brand pass; iteration p50 ≤ 10 s; freeform-section rate ≤ 15 % on golden set.

## Track sequencing

```text
                ┌─────────────────────────────────┐
                │ Track A: PPT planner+renderer    │
                │ (unblocks everything)            │
                └────────────┬─────────────────────┘
                             │
              ┌──────────────┴──────────────┐
              ▼                             ▼
        ┌──────────┐                 ┌────────────┐
        │ Track B  │                 │ Track C    │
        │ Edit EP  │                 │ LRA pass   │
        └────┬─────┘                 └─────┬──────┘
             │                             │
             └──────────────┬──────────────┘
                            ▼
                      ┌────────────┐
                      │ Track D    │
                      │ GBBE proxy │
                      └─────┬──────┘
                            │
                            ▼
                      ┌────────────┐
                      │ Track E    │
                      │ FE UI      │
                      └─────┬──────┘
                            │
              ┌─────────────┴─────────────┐
              ▼                           ▼
        ┌──────────────┐           ┌──────────────┐
        │ Track F      │           │ Track G      │
        │ html-pres    │           │ html-landing │
        └──────────────┘           └──────────────┘
                       (parallel — share renderer engine)
```

A is the unlock. B+C in parallel after A; D after C; E after D. F and G in parallel after E.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Patcher confidence floor calibration | Start at 0.5; instrument both ends — confidence distribution + downstream user-correction rate. Tune via two-week dev shadow. |
| Plan JSON size | Inline `plan_summary` in tool result (≤ 1 KB). Full plan via URL fetch on FE expand. |
| LangGraph cross-session memory cap | Hot store keeps `{plan_id, summary, schema_version, template_library_version}` per (thread, skill) — under 1 KB. Full plan never goes there. |
| GCS write latency | Async fire-and-forget on save with retry on transient failure. Sync read path on iteration uses local cache + GCS fallback. |
| Component library coverage gap | Telemetry first; promote freeform shapes when the same shape recurs ≥ 3 times. Operator-tunable threshold. |
| HTML sanitiser allowlist | `bleach` with brand-approved tag/attr list. Allowlist defined in `html_landing_pages/components/base.py`, shared with `html_presentation`. Sanitiser unit tests cover XSS vectors + escaped brand markup. |
| Determinism guarantee | Pure Python renderer. No clocks, no RNG, no subprocess output in artifact. python-pptx + Jinja2 versions pinned in `pyproject.toml`. PPT metadata timestamps overridden to a fixed sentinel. Verified by 100-trial byte-identical regression. |

## Out of scope (carried from spec)

- Real-time collaboration on plans
- WYSIWYG editor for plans
- Migration to a different LLM (Sonnet 4.6 stays)
- Streaming partial plan/artifact rendering (deferred to spec 023)
- Result cache (Track 3 of spec 022 — independent; can ship in parallel using `sha256(plan_json + template_version)` as the simplified cache key once this lands)
- Arbitrary structural moves ("move slide 5 before slide 3"); v1 supports field-level edits + section add/remove only
- FE rewind affordance: the backend supports historical-revision re-render via `load_plan(plan_id)` (covers SC-011 at the API layer), but no user-clickable rewind UI ships in v1. Deferred alongside the FE revision-history view to a v2 follow-up.
- `/api/v1/skill-plans/{thread_id}/history` revision-tree endpoint (P3, defer)
- Optional `?preserve_template_version=true` on iteration (P3, defer)

## Cross-repo invariants

- All existing endpoints retain their current shape. New fields are additive only.
- LRA / GBBE / FE changes are minimal and additive — old skill responses without plan fields land the same as today.
- Skills not yet ported continue to operate on `mode: llm_loop` (no behaviour change).
- The plan sidecar is best-effort: if GCS persistence fails, the artifact still ships and the plan is logged for manual recovery. Iteration on a missing-plan thread degrades cleanly to full re-generation with a clear user-facing message.

## Re-evaluation post-design

All Constitution Check gates remain Pass after Phase 1 design (data-model, contracts, quickstart). No new violations to track. Proceed to `/speckit-tasks` to generate the executable task list.
