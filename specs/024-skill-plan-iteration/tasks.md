# Tasks: Skill plan-trace as canonical artifact + structured iteration

**Input**: Design documents from `/specs/024-skill-plan-iteration/`
**Prerequisites**: spec.md, plan.md, research.md, data-model.md, contracts/, quickstart.md (all present)

**Tests**: Tests-as-tasks were explicitly requested. Test tasks are inline with implementation tasks per track.

**Organization**: Tasks grouped by Track (one Track = one PR = one user-story phase). Track sequencing per `plan.md`: A → (B ∥ C) → D → E → (F ∥ G).

## Format: `[ID] [P?] [Story?] Description with file path`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks in the same phase)
- **[Story]**: User story label per spec.md (US1 through US6)
- All paths absolute. Repos: thinky-actions (TA), langgraph-retrieval-agents (LRA), glass-box-be (GBBE), glass-box-fe (FE).

## Repo path roots

- **TA**: `/Users/anmoljaiswal_m4pro/Documents/azure_repos/thinky-actions`
- **LRA**: `/Users/anmoljaiswal_m4pro/Documents/azure_repos/langgraph-retrieval-agents`
- **GBBE**: `/Users/anmoljaiswal_m4pro/Documents/azure_repos/glass-box-be`
- **FE**: `/Users/anmoljaiswal_m4pro/Documents/azure_repos/glass-box-fe`

---

## Phase 1: Setup (shared infrastructure)

**Purpose**: dependency installs, fixture scaffolding, GCS verification, schema-version constants. Must complete before any other phase.

- [ ] T001 Add `jsonpatch>=1.33` to TA `pyproject.toml` `[project] dependencies` and run `uv lock` in TA
- [ ] T002 [P] Add `Jinja2>=3.1.4` to TA `pyproject.toml` and pin major version (Track F dependency, but harmless to install upfront)
- [ ] T003 [P] Add `bleach>=6.1.0` to TA `pyproject.toml` and pin major version
- [ ] T004 Pin `python-pptx==1.0.2` (or current) in TA `pyproject.toml` so determinism regression has a stable target
- [ ] T005 Run `uv sync` in TA and commit the updated `uv.lock`
- [ ] T006 [P] Create fixture directory `TA/tests/fixtures/golden_plans/` with subdirs `powerpoint_deck/`, `html_presentation/`, `html_landing_pages/` and add a placeholder `.gitkeep` in each
- [ ] T007 [P] Create fixture directory `TA/tests/fixtures/iteration_patches/` with subdirs per skill and `.gitkeep` placeholders
- [ ] T008 Verify GCS bucket access from a TA dev pod via a one-shot script; document the bucket name + path prefix `plans/{thread_id}/{skill_id}/{plan_id}.json` in `TA/docs/plan_persistence.md` (NEW doc)
- [ ] T009 [P] Add schema-version constants to `TA/src/thinky_actions/skills/planning/_schema_versions.py` (NEW file): `POWERPOINT_DECK_SCHEMA_VERSION = "1.0.0"`, `HTML_PRESENTATION_SCHEMA_VERSION = "1.0.0"`, `HTML_LANDING_PAGES_SCHEMA_VERSION = "1.0.0"`, `TEMPLATE_LIBRARY_VERSION = "2026.04"`
- [ ] T010 [P] Add `PlanningSettings` Pydantic model to `TA/src/thinky_actions/core/config.py` with fields: `patcher_confidence_floor: float = 0.5`, `max_freeform_section_rate: float = 0.15`, `template_library_version: str` (defaults from `_schema_versions.py`)
- [ ] T010a [P] Define bleach allowlist constants in `TA/src/thinky_actions/skills/planning/freeform_sanitiser_allowlist.py` (NEW): `ALLOWED_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "ul", "ol", "li", "em", "strong", "a", "br", "span", "div", "blockquote", "code", "pre"}`, `ALLOWED_ATTRIBUTES = {"a": ["href", "title", "rel"], "*": ["class"], "span": ["style"], "div": ["style"]}`, `ALLOWED_PROTOCOLS = {"https", "mailto"}`, `ALLOWED_CSS_PROPERTIES = {"color", "background-color", "font-weight", "text-align"}`, `ALLOWED_CSS_VALUE_PATTERNS = [r"^var\(--brand-[a-z0-9-]+\)$", r"^(left|center|right)$", r"^(bold|normal)$"]`. Inline-document the rationale per entry (why brand needs it, what XSS vector it does NOT enable). Imported by the bleach sanitiser wrapper in T099.

---

## Phase 2: Foundational (cross-skill infrastructure)

**Purpose**: planning package skeleton + base models + executor mode-dispatch hook. Track A unblocks once this lands.

**⚠️ CRITICAL**: Phase 3 cannot begin until Phase 2 completes.

- [ ] T011 Create planning package: `TA/src/thinky_actions/skills/planning/__init__.py` (NEW, empty module)
- [ ] T012 [P] Create base models in `TA/src/thinky_actions/skills/planning/models.py` (NEW): `PlanEnvelope`, `PlanSummary`, `ComponentRef`, `PatchOperation` (RFC 6902 shape), `PatchEnvelope`, `ChangeRequest`, `CrossSessionPlanRecord` per `data-model.md`, AND a `SkillPlan` discriminated-union type alias `SkillPlan = Annotated[Union[SlidePlan, PresentationPlan, LandingPagePlan], Field(discriminator='skill_id')]`. Concrete subclasses imported lazily under `TYPE_CHECKING` to avoid circular imports with the per-skill packages. All extra="forbid".
- [ ] T013 [P] Create exception types in `TA/src/thinky_actions/skills/planning/errors.py` (NEW): `PlannerValidationError`, `PatcherValidationError`, `PlanNotFoundError`, `LowConfidencePatchError`, `SchemaVersionIncompatibleError`, `UnsupportedPatchOpError`, `BrandValidationError`, `RenderError`, `SanitiserError`
- [ ] T014 [P] Stub `TA/src/thinky_actions/skills/planning/planner.py` (NEW) with `async def plan(skill_id: str, request: str, context: dict) -> SkillPlan: raise NotImplementedError("filled by Track A/F/G")`
- [ ] T015 [P] Stub `TA/src/thinky_actions/skills/planning/patcher.py` (NEW) with `async def patch(prior_plan: SkillPlan, change_request: str) -> PatchEnvelope: raise NotImplementedError("filled by Track B")`
- [ ] T016 [P] Stub `TA/src/thinky_actions/skills/planning/persistence.py` (NEW) with `async def save_plan(envelope: PlanEnvelope) -> None`, `async def load_plan(plan_id: str) -> PlanEnvelope`, `async def list_revisions(thread_id: str, skill_id: str | None = None) -> list[PlanEnvelope]` — all raising NotImplementedError
- [ ] T017 [P] Stub `TA/src/thinky_actions/skills/planning/render_dispatch.py` (NEW) with `async def render(plan: SkillPlan, output_dir: Path) -> ArtifactResponse: raise NotImplementedError("filled by Track A/F/G")` — registry of skill_id → renderer to be populated by each track
- [ ] T018 Add SKILL.md frontmatter parser to `TA/src/thinky_actions/skills/registry.py`. Method `Skill.frontmatter_mode -> Literal["llm_loop", "planner_renderer"]`; default `llm_loop` when frontmatter absent or malformed.
- [ ] T019 Modify `TA/src/thinky_actions/skills/executor.py` `execute()` method: read `Skill.frontmatter_mode`. On `planner_renderer`, dispatch to `planner.plan()` → `render_dispatch.render()` → return; on `llm_loop`, preserve current path verbatim. Stub the planner_renderer branch behind a feature-flag `if PLANNER_RENDERER_ENABLED:` (default False) until Track A flips it.
- [ ] T020 [P] Test stub: `TA/tests/unit/test_planning_models.py` (NEW) — `extra="forbid"` rejects unknown fields, `PlanEnvelope` requires `plan_id` + `skill_id` + `thread_id`, root revision (`parent_plan_id is None`) requires `originating_change_request is None`
- [ ] T021 [P] Test stub: `TA/tests/unit/test_executor_mode_dispatch.py` (NEW) — frontmatter `mode: planner_renderer` routes to planner; absence keeps `llm_loop`; malformed frontmatter logs warning and keeps `llm_loop`
- [ ] T022 [P] Test stub: `TA/tests/unit/test_planning_errors.py` (NEW) — each exception class is importable, has `code` attribute matching error taxonomy in `iteration_endpoint_contract.md`

**Checkpoint**: Cross-skill base lands. Track A can now fill the planner + PPT renderer + persistence.

---

## Phase 3: Track A — PPT planner + renderer + persistence (US1 + US3, P1) 🎯 MVP unlock

**Goal**: powerpoint-deck on planner+renderer with plan sidecar. No iteration yet. This is the unlock for Tracks B-G.

**Independent test**: Generate a deck via `/api/v1/execute_lra` with `skill_id=powerpoint-deck`. Verify response includes `plan_id`, `plan_summary`, `plan_url`. Verify `plan.json` sidecar in artifact zip. Verify 100-trial byte-identical re-render.

### Tests for Track A (write FIRST, ensure RED before impl)

- [ ] T023 [P] [US1] Plan validator pin tests in `TA/tests/unit/test_powerpoint_plan_validator.py` (NEW): rejects `>30 slides`, rejects bullet `>300 chars`, rejects title `>120 chars`, requires `slides[0].layout == TITLE`, requires `slides[-1].layout == THANK_YOU`, rejects unknown `LayoutType`, `ImageHint` exactly-one-of constraint
- [ ] T024 [P] [US1] PlanEnvelope round-trip test in `TA/tests/unit/test_persistence.py` (NEW): `save_plan` + `load_plan` returns identical envelope; `load_plan` on miss raises `PlanNotFoundError`; cross-thread `load_plan` raises `PlanAuthzError`
- [ ] T025 [P] [US1] Planner LLM call shape test in `TA/tests/unit/test_planner.py` (NEW): mock LiteLLM; verify `response_format` carries `SlidePlan.model_json_schema()`; verify retry-once-on-ValidationError appends error to user message; verify second `ValidationError` raises `PlannerValidationError`
- [ ] T026 [P] [US6] Renderer determinism regression in `TA/tests/unit/test_powerpoint_renderer.py::test_renderer_byte_identical_100_trials` (NEW), marked `@pytest.mark.smoke`: same plan + same template version → same bytes across 100 runs (covers US6 P2 acceptance)
- [ ] T027 [P] [US1] Brand-validator integration test in `TA/tests/unit/test_powerpoint_renderer.py::test_brand_validator_passes_on_golden_set` — render each of 5 golden plans, run existing `brand-engine.js` validator, assert pass
- [ ] T028 [P] [US1] Mode dispatch integration test in `TA/tests/unit/test_executor_mode_dispatch.py::test_powerpoint_deck_uses_planner_renderer` — set `mode: planner_renderer` in test SKILL.md, mock planner + renderer, assert path taken
- [ ] T029 [P] [US1] ArtifactResponse backward-compat test in `TA/tests/unit/test_artifact_response_shape.py` (NEW): old skill (no plan fields) deserialises cleanly; new skill (with plan fields) deserialises with the extras
- [ ] T030 [US1] Integration test `TA/tests/integration/test_planner_renderer_e2e.py` (NEW), marked `@pytest.mark.integration`: full pipeline `/execute_lra` with golden powerpoint-deck request → ArtifactResponse with plan_id + sidecar present

### Implementation for Track A

- [ ] T031 [US1] Extend `TA/src/thinky_actions/skills/powerpoint_deck/plan.py`: add revision metadata fields to existing `SlidePlan` (`plan_id: str = Field(default_factory=uuid4_str)`, `parent_plan_id: str | None = None`, `schema_version: str = POWERPOINT_DECK_SCHEMA_VERSION`, `template_library_version: str = TEMPLATE_LIBRARY_VERSION`, `originating_change_request: str | None = None`). Add validator: root must have `originating_change_request is None`.
- [ ] T032 [US1] Add `summary_bullets: list[str] = Field(min_length=4, max_length=4)` to `SlidePlan` per `data-model.md` — exactly 4 bullets, each ≤ 200 chars
- [ ] T033 [US1] Implement `TA/src/thinky_actions/skills/planning/planner.py::plan()` per `planner_renderer_contract.md`: Instructor + LiteLLM call with `response_format = json_schema`, retry once on ValidationError, raises `PlannerValidationError` on second failure. System message templated per skill_id; injects skill's `model_json_schema()`.
- [ ] T034 [P] [US1] Implement `TA/src/thinky_actions/skills/powerpoint_deck/renderer.py` (NEW): `async def render(plan: SlidePlan, output_dir: Path, template_lib: TemplateLibrary) -> ArtifactResponse`. Pure-Python python-pptx. Loads .pptx template by `LayoutType`, fills placeholders from `Slide` fields, saves to `output_dir`. PPT metadata `created`/`modified` overridden to `2000-01-01T00:00:00Z` sentinel for determinism.
- [ ] T035 [P] [US1] Add post-render brand-validator subprocess call in `TA/src/thinky_actions/skills/powerpoint_deck/renderer.py`: invoke existing `brand-engine.js` validator, capture output to telemetry (NOT into artifact), raise `BrandValidationError` on non-zero exit
- [ ] T036 [P] [US1] Implement `TA/src/thinky_actions/skills/planning/persistence.py::save_plan()`: serialise `PlanEnvelope` to JSON, write to GCS at `plans/{thread_id}/{skill_id}/{plan_id}.json`, async fire-and-forget with 3 retries on transient failure, log `plan_persist_failed` on permanent failure
- [ ] T037 [US1] Implement `TA/src/thinky_actions/skills/planning/persistence.py::load_plan()`: sync GCS read by `plan_id`, in-process LRU cache (32 entries, 10-minute TTL), raises `PlanNotFoundError` on miss
- [ ] T038 [US1] Implement `TA/src/thinky_actions/skills/planning/render_dispatch.py::render()`: registry mapping `skill_id` → renderer module. powerpoint-deck registered here; html-presentation + html-landing-pages registered in Tracks F + G.
- [ ] T039 [US1] Wire executor `planner_renderer` branch in `TA/src/thinky_actions/skills/executor.py`: replace stub from T019. On `mode: planner_renderer`: call `planner.plan()` → `render_dispatch.render()` → call `persistence.save_plan()` async fire-and-forget → return `ArtifactResponse` with `plan_id`, `plan_summary`, `plan_url` populated.
- [ ] T040 [P] [US1] Modify `TA/src/thinky_actions/api/models.py` `ArtifactResponse`: add optional fields `plan_id: str | None = None`, `plan_summary: PlanSummary | None = None`, `plan_url: str | None = None`. Pydantic `extra="forbid"` preserved.
- [ ] T041 [P] [US1] Modify `TA/src/thinky_actions/api/routes/execute.py`: ensure plan fields from executor's `ArtifactResponse` propagate through `/execute_lra` response. No shape change for `mode: llm_loop` skills (fields stay None).
- [ ] T042 [P] [US1] Add `mode: planner_renderer` frontmatter to `TA/skills/powerpoint-deck/SKILL.md` (top of file, before `# emagine PowerPoint Deck`)
- [ ] T043 [US1] Trim `TA/skills/powerpoint-deck/SKILL.md` body to planning-only guidance: remove all instructions about emitting Python build scripts. Keep slide-design + brand guidance the planner needs to make good choices.
- [ ] T044 [P] [US1] Build the 5 powerpoint-deck golden fixture plans in `TA/tests/fixtures/golden_plans/powerpoint_deck/`: pitch deck, board update, sector pitch, one-pager expansion, tabbed content. Each fixture: input prompt + expected `SlidePlan` JSON + expected post-render brand-pass matrix.
- [ ] T045 [US1] Wire telemetry: log `planning_latency_ms`, `render_latency_ms`, `persist_latency_ms` separately from existing `iteration_usage` log line in `TA/src/thinky_actions/skills/executor.py`
- [ ] T046 [US1] Flip `PLANNER_RENDERER_ENABLED = True` in `TA/src/thinky_actions/skills/executor.py` once Tracks A acceptance gates pass

**Checkpoint Track A**: `/execute_lra` for powerpoint-deck returns `plan_id` + sidecar in zip. p50 ≤ 30s on golden set, 100-trial byte-identical, 100% brand pass. Tracks B and C unblocked.

---

## Phase 4: Track B — Iteration endpoint (US1, P1)

**Goal**: `/api/v1/skills/edit` for powerpoint-deck. Patcher LLM + JSON Patch ops + confidence floor + multi-revision tree.

**Independent test**: Generate a powerpoint-deck via Track A. Then POST `/api/v1/skills/edit` with `prior_plan_id` + `change_request="change slide 2 title to Q3 Highlights"`. Verify new plan_id with `parent_plan_id == prior_plan_id`, latency ≤ 8s, only slide 2 title differs.

### Tests for Track B (write FIRST)

- [ ] T047 [P] [US1] Patcher LLM call shape test in `TA/tests/unit/test_patcher.py` (NEW): mock LiteLLM; verify `response_format` carries `PatchEnvelope.model_json_schema()`; verify confidence floor enforced; verify ops restricted to `add` / `remove` / `replace`
- [ ] T048 [P] [US1] Patcher confidence-floor rejection in `TA/tests/unit/test_patcher.py::test_low_confidence_rejected`: confidence 0.3 → raises `LowConfidencePatchError`
- [ ] T049 [P] [US1] Patcher unsupported op rejection in `TA/tests/unit/test_patcher.py::test_unsupported_op_rejected`: ops with `op: "move"` or `op: "copy"` → raises `UnsupportedPatchOpError`
- [ ] T050 [P] [US1] Patch validation-error retry in `TA/tests/unit/test_patcher.py::test_invalid_patch_retried_once`: first patcher attempt produces a 31-slide plan (cap breach); retry succeeds; assert exactly one retry consumed
- [ ] T051 [P] [US4] Multi-revision tree test in `TA/tests/unit/test_revision_tree.py` (NEW): create v1 → v1.1 → v1.2 → v1.3; assert each `parent_plan_id` chain correct; rewind to v1 by `load_plan` returns v1 content (covers US4 forkable-revisions acceptance)
- [ ] T052 [P] [US4] Schema-version mismatch refusal in `TA/tests/unit/test_patcher.py::test_major_schema_mismatch_refused`: prior plan with `schema_version="0.9.0"` and current is `1.0.0` major bump → 422 `schema_version_incompatible` (covers US4 schema-aware acceptance)
- [ ] T053 [P] [US1] Edit-endpoint integration test in `TA/tests/integration/test_skill_edit_e2e.py` (NEW), opt-in: full POST to `/api/v1/skills/edit` for each of the 5 PPT iteration golden fixtures; assert latency ≤ 8s p50; assert resulting plan diffs only the changed paths
- [ ] T054 [P] [US1] GET `/api/v1/skill-plans/{plan_id}` returns plan in `TA/tests/unit/test_skill_plans_route.py` (NEW): existing plan → 200 with full envelope; missing → 404 `plan_not_found`; cross-thread → 403 `plan_authz_denied`

### Implementation for Track B

- [ ] T055 [US1] Implement `TA/src/thinky_actions/skills/planning/patcher.py::patch()` per `iteration_endpoint_contract.md`: Instructor call returning `PatchEnvelope`; restrict ops to {add, remove, replace}; raise `LowConfidencePatchError` if `confidence < settings.patcher_confidence_floor`; raise `UnsupportedPatchOpError` on disallowed ops
- [ ] T056 [US1] Add `jsonpatch.apply_patch` integration in `TA/src/thinky_actions/skills/planning/patcher.py`: apply ops to prior plan; on `JsonPatchException`, raise `PatcherValidationError`
- [ ] T057 [US1] Add patcher retry-once-on-validation-error to `TA/src/thinky_actions/skills/planning/patcher.py`: first invalid patched plan triggers a second patcher call with the validation error appended to the user message; second failure raises `PatcherValidationError`
- [ ] T058 [P] [US1] Implement `TA/src/thinky_actions/api/routes/skill_edit.py` (NEW): `POST /api/v1/skills/edit` handler per pipeline in `iteration_endpoint_contract.md`: load prior plan → schema-version check → patcher → apply → re-validate → render → persist new revision → return `ArtifactResponse`. Map exceptions to error codes per the contract's error taxonomy.
- [ ] T059 [P] [US1] Implement `TA/src/thinky_actions/api/routes/skill_plans.py` (NEW): `GET /api/v1/skill-plans/{plan_id}` handler. Authz: extract thread from path, verify against caller. Returns full `PlanEnvelope` JSON.
- [ ] T060 [US1] Register the two new routes in `TA/src/thinky_actions/api/router.py`: `app.include_router(skill_edit_router)` + `app.include_router(skill_plans_router)`
- [ ] T061 [P] [US1] Build the 5 powerpoint-deck iteration golden fixtures in `TA/tests/fixtures/iteration_patches/powerpoint_deck/`: change-title, remove-slide, swap-image, add-slide, change-bullets. Each: prior plan + change request + expected ops + expected new plan.
- [ ] T062 [US1] Wire patcher latency telemetry: log `patch_latency_ms`, `patch_validate_latency_ms`, `patch_render_latency_ms` separately. Add `patcher_confidence_check` log line per `iteration_endpoint_contract.md`.

**Checkpoint Track B**: `/api/v1/skills/edit` works end-to-end for powerpoint-deck. Iteration p50 ≤ 8s. Confidence-floor + retry visible in logs. Track D unblocked.

---

## Phase 5: Track C — LRA passthrough + agent prompt (US1 + US2, P1)

**Goal**: LRA dispatches `/skills/edit` when user iterates. Plan summary forwarded to FE via `tool_output_metas`.

**Independent test**: In LRA test harness, simulate user message "change slide 2 title". Verify agent's tool args include `prior_plan_id` from cross-session memory. Verify `slash_dispatch` routes to `/skills/edit`. Verify `tool_output_metas` carries `plan_id`, `plan_summary`, `plan_url`.

### Tests for Track C (write FIRST)

- [ ] T063 [P] [US1] Cross-session plan record write/read in `LRA/tests/unit/test_cross_session_plan_record.py` (NEW): `record_plan(thread_id, skill_id, plan_id, summary)` writes; `get_latest_plan(thread_id, skill_id)` reads; cross-skill isolation (different skill_id, same thread → independent records)
- [ ] T064 [P] [US2] Tool-node plan-meta forwarding in `LRA/tests/unit/test_tool_node_plan_meta.py` (NEW): mock skill response with `plan_id` + `plan_summary` + `plan_url`; verify `_build_tool_output_metas` includes them; verify backward compat (no plan fields → meta unchanged)
- [ ] T065 [P] [US1] Agent iteration-intent test in `LRA/tests/unit/test_agent_iteration_intent.py` (NEW): given a thread with a powerpoint-deck plan in cross-session memory and user message "change slide 2 title", verify agent's tool args include `prior_plan_id`. Negative case: user message "make me a new deck" → no `prior_plan_id`.
- [ ] T066 [P] [US1] Slash-dispatch routing test in `LRA/tests/unit/test_slash_dispatch_iteration.py` (NEW): tool args with `prior_plan_id` → `call_thinky_skill_edit` invoked with the right args; tool args without → `call_thinky_execute_lra` invoked (existing behaviour)
- [ ] T067 [US1] LRA-to-thinky integration test in `LRA/tests/integration/test_iteration_e2e.py` (NEW), opt-in: full turn-1 (generate) → turn-2 (iterate) flow against compose stack. Verify turn-2 latency ≤ 8s and resulting plan has correct parent pointer.

### Implementation for Track C

- [ ] T068 [P] [US1] Add `record_plan()` + `get_latest_plan()` helpers to `LRA/src/retrieval_agent/graph/cross_session_memory.py`: key shape `("plans", thread_id, skill_id)`, value `CrossSessionPlanRecord` per `plan_persistence_contract.md`. Writes through existing LangGraph cross-session store.
- [ ] T069 [P] [US1] Add `call_thinky_skill_edit()` wrapper to `LRA/src/retrieval_agent/core/http_client.py`: POSTs to thinky-actions `/api/v1/skills/edit` with `prior_plan_id`, `change_request`, `thread_id`, `skill_id`, `user_context`. Reuses existing retry policy.
- [ ] T070 [US2] Modify `LRA/src/retrieval_agent/graph/nodes/tool_node.py::_build_tool_output_metas`: when skill response carries `plan_id`/`plan_summary`/`plan_url`, include them in the meta. No-op for skills not yet ported.
- [ ] T071 [US1] Modify `LRA/src/retrieval_agent/graph/nodes/agent.py` system prompt: add iteration-intent section. Include the latest plan summary from cross-session memory when available; teach the model to set `prior_plan_id` in tool args when user references a slide/section by index OR uses words like "edit", "change", "update", "refine" alongside an existing plan reference.
- [ ] T072 [US1] Modify `LRA/src/retrieval_agent/graph/nodes/slash_dispatch.py`: detect `prior_plan_id` in tool args → route to `call_thinky_skill_edit`; absence → existing `call_thinky_execute_lra` path. Wire same observability spans.
- [ ] T073 [US1] Add `record_plan` call to LRA's post-skill-response handler so the cross-session record advances on every successful skill call carrying a plan
- [ ] T074 [P] [US2] Modify finalize / observability so `tool_output_metas` plan fields surface in Phoenix span attributes (extends existing `tool.{tool_id}.*` attributes)

**Checkpoint Track C**: LRA dispatches `/skills/edit` correctly on iteration intent. Plan fields land in `tool_output_metas` end-to-end. Track D unblocked.

---

## Phase 6: Track D — GBBE plan-proxy (US2, P1)

**Goal**: GBBE serves `plan.json` under existing artifact authz so the FE can lazy-fetch.

**Independent test**: After Track A + C are live, hit `https://glass-box-internal-api-dev.emagine.org/api/skill-plans/<plan_id>` with a valid token; assert 200 with full plan; cross-thread fetch → 403; missing → 404.

### Tests for Track D (write FIRST)

- [ ] T075 [P] [US2] GBBE proxy authz test in `GBBE/test/thinky-actions/plan-proxy.spec.ts` (NEW): legitimate user → 200 + plan body; cross-thread → 403; missing planId → 404
- [ ] T076 [P] [US2] GBBE proxy round-trip test: stub thinky-actions `/api/v1/skill-plans/{planId}` response, verify GBBE forwards bytes + content-type unchanged

### Implementation for Track D

- [ ] T077 [US2] Add `GET /api/skill-plans/:planId` route to `GBBE/src/thinky-actions/thinky-actions.controller.ts`. Decode planId → look up the GCS object's parent thread_id (via thinky-actions metadata) → run existing thread-authz check → proxy to `thinky-actions/api/v1/skill-plans/{planId}`.
- [ ] T078 [US2] Add `fetchSkillPlan()` helper to `GBBE/src/thinky-actions/thinky-actions.service.ts`: HTTP GET to thinky-actions, returns response stream
- [ ] T079 [P] [US2] Wire telemetry: log `skill_plan_proxy_hit` and `skill_plan_authz_denied` with thread_id + caller user_id

**Checkpoint Track D**: GBBE serves plan.json correctly. Track E unblocked.

---

## Phase 7: Track E — FE plan-trace UI (US2, P1)

**Goal**: FE renders inline plan summary + expanded view + edit affordances. Lazy-fetches full plan via GBBE on expand.

**Independent test**: Generate a deck via the FE, see inline 4-bullet summary, click "View details ▾", see slide-by-slide table, click "Edit slide 2", verify chat input populated.

### Tests for Track E (write FIRST)

- [ ] T080 [P] [US2] `SkillPlanSummary` unit test in `FE/src/features/chat/components/ToolDetails/SkillPlanSummary.test.tsx` (NEW): renders 4 bullets when `plan_summary` present; renders nothing when absent (backward compat with `mode: llm_loop` skills)
- [ ] T081 [P] [US2] `SkillPlanExpanded` lazy-fetch test in `FE/src/features/chat/components/ToolDetails/SkillPlanExpanded.test.tsx` (NEW): on first expand, calls `fetchSkillPlan(plan_id)`; on subsequent expands, no refetch
- [ ] T082 [P] [US2] `SkillPlanExpanded` index-consistency test: per-slide entries display indices 1..N matching the data; "Edit slide N" button passes correct index
- [ ] T083 [P] [US2] `dispatchSkillEdit` populates input correctly per skill: PPT/HTML-pres prompt template uses "slide N", landing prompt template uses "section N"
- [ ] T084 [US2] Cypress E2E test in `FE/cypress/e2e/plan-trace-iteration.cy.ts` (NEW): full flow — generate deck → expand details → click edit slide 2 → input populated → submit → new artifact arrives faster than original

### Implementation for Track E

- [ ] T085 [P] [US2] Add `FE/src/api/endpoints/skillPlans.ts` (NEW): `fetchSkillPlan(planId: string) -> Promise<PlanEnvelope>` calling GBBE proxy
- [ ] T086 [P] [US2] Add `FE/src/features/chat/components/ToolDetails/SkillPlanSummary.tsx` (NEW): renders the 4-bullet summary inline per `frontend_payload_contract.md`
- [ ] T087 [P] [US2] Add `FE/src/features/chat/components/ToolDetails/SkillPlanExpanded.tsx` (NEW): collapsible slide-by-slide / section-by-section view; lazy-fetches full plan on first expand; per-item "Edit" button
- [ ] T088 [US2] Modify `FE/src/features/chat/components/ToolDetails/index.ts`: dispatch to `SkillPlanSummary` + `SkillPlanExpanded` when `tool_call_meta.plan_id` is present; preserve existing rendering otherwise
- [ ] T089 [P] [US2] Add `FE/src/features/chat/utils/dispatchSkillEdit.ts` (NEW): builds the structured edit prompt template per skill type; populates chat input; passes `prior_plan_id` in tool-args metadata on submit
- [ ] T090 [P] [US2] Add FE telemetry events to existing analytics surface: `skill_plan_summary_shown`, `skill_plan_expanded`, `skill_edit_affordance_used`, `skill_iteration_dispatched` per `frontend_payload_contract.md`

**Checkpoint Track E**: FE renders plan trace + edit affordances. End-to-end iteration UX live. Tracks F + G unblocked.

---

## Phase 8: Track F — html-presentation (US3 + US5, P1 + P2)

**Goal**: Extend planner+renderer to html-presentation with ~12 typed components + freeform escape hatch.

**Independent test**: Generate an html-presentation via `/execute_lra`. Verify p50 ≤ 50s, 100% brand pass. Iterate on it via `/skills/edit`. Verify p50 ≤ 10s.

### Tests for Track F (write FIRST)

- [ ] T091 [P] [US3] PresentationPlan validator test in `TA/tests/unit/test_html_presentation_plan_validator.py` (NEW): same caps as SlidePlan (slide count, bullet count) plus component_ref validation against registered library
- [ ] T092 [P] [US6] Renderer determinism test in `TA/tests/unit/test_html_presentation_renderer.py::test_renderer_byte_identical_100_trials` (NEW), `@pytest.mark.smoke` (covers US6 across HTML skills)
- [ ] T093 [P] [US5] Freeform sanitiser tests in `TA/tests/unit/test_freeform_sanitiser.py` (NEW): assert each tag in `ALLOWED_TAGS` (T010a) passes round-trip; assert tags NOT in the allowlist (`<script>`, `<iframe>`, `<object>`, `<form>`, `<input>`, `<style>`) are stripped; reject inline event handlers (`onclick=`, `onerror=`); reject `javascript:` and `data:` URLs in `href`; preserve `class="brand-..."` and CSS variable references like `style="color: var(--brand-primary)"`; assert non-allowlisted CSS properties (`position`, `float`) are stripped
- [ ] T094 [P] [US3] Per-component prop validation tests in `TA/tests/unit/test_html_presentation_components/test_*.py` (NEW, 12 modules — one per component): each verifies required props, length caps, enum bounds
- [ ] T095 [P] [US3] Mode dispatch test for html-presentation in `TA/tests/unit/test_executor_mode_dispatch.py::test_html_presentation_uses_planner_renderer`
- [ ] T096 [P] [US3] Brand-validation pass on golden html-presentation fixtures (5 fixtures)
- [ ] T097 [P] [US3] Iteration golden-set integration in `TA/tests/integration/test_html_presentation_iteration_e2e.py` (NEW), opt-in: 5 iteration patterns

### Implementation for Track F

- [ ] T098 [US3] Implement `TA/src/thinky_actions/skills/html_presentation/plan.py` (NEW): `PresentationPlan` (extends from base envelope shape), `Section` with `component_ref` + `props`, `RawHtmlSection` shared escape hatch
- [ ] T099 [US3] Implement `TA/src/thinky_actions/skills/planning/components_base.py` (NEW — shared by html-presentation and html-landing-pages): `ComponentBase` Pydantic class, `register_component()` registry keyed by `(skill_id, component_name)`, brand CSS injection helper, freeform sanitiser wrapper using bleach (consumes the allowlist from T010a)
- [ ] T100 [P] [US3] Implement component module `title_slide.py` in `TA/src/thinky_actions/skills/html_presentation/components/` with prop model + Jinja2 template
- [ ] T101 [P] [US3] Implement component `agenda_slide.py` (same shape)
- [ ] T102 [P] [US3] Implement component `section_breaker.py`
- [ ] T103 [P] [US3] Implement component `bullet_slide.py`
- [ ] T104 [P] [US3] Implement component `chart_slide.py`
- [ ] T105 [P] [US3] Implement component `kpi_slide.py`
- [ ] T106 [P] [US3] Implement component `comparison_slide.py`
- [ ] T107 [P] [US3] Implement component `image_split_slide.py`
- [ ] T108 [P] [US3] Implement component `timeline_slide.py`
- [ ] T109 [P] [US3] Implement component `statement_slide.py`
- [ ] T110 [P] [US3] Implement component `card_grid_slide.py`
- [ ] T111 [P] [US3] Implement component `thank_you_slide.py`
- [ ] T112 [US3] Implement `TA/src/thinky_actions/skills/html_presentation/renderer.py` (NEW): Jinja2 environment, dispatches each Section to its component template, brand CSS variable injection at render time
- [ ] T113 [US3] Register html-presentation in `render_dispatch.py` registry from T038
- [ ] T114 [P] [US3] Add `mode: planner_renderer` frontmatter to `TA/skills/html-presentation/SKILL.md` and trim body to planning guidance
- [ ] T115 [P] [US3] Build 5 golden html-presentation fixtures in `TA/tests/fixtures/golden_plans/html_presentation/` (use existing reference patterns)
- [ ] T116 [P] [US3] Build 5 iteration patches for html-presentation in `TA/tests/fixtures/iteration_patches/html_presentation/`

**Checkpoint Track F**: html-presentation on planner+renderer + iteration. Track G unblocked.

---

## Phase 9: Track G — html-landing-pages (US3 + US5, P1 + P2)

**Goal**: Extend to html-landing-pages with ~30 component library + freeform telemetry alerting.

**Independent test**: Generate 20 landing pages from the golden set. Inspect freeform-section telemetry: rate ≤ 15%. Iterate on each: change a hero, remove a section, swap a CTA. All ≤ 10s p50.

### Tests for Track G (write FIRST)

- [ ] T117 [P] [US3] LandingPagePlan validator test in `TA/tests/unit/test_html_landing_plan_validator.py` (NEW)
- [ ] T118 [P] [US6] Renderer determinism in `TA/tests/unit/test_html_landing_renderer.py::test_renderer_byte_identical_100_trials`, `@pytest.mark.smoke`
- [ ] T119 [P] [US3] Per-component prop validation in `TA/tests/unit/test_html_landing_components/test_*.py` (30 modules)
- [ ] T120 [P] [US5] Freeform telemetry test in `TA/tests/unit/test_freeform_telemetry.py` (NEW): counter increments per `RawHtmlSection`; alert fires when rate exceeds threshold over a sample window; promotion candidate emitted when same shape recurs ≥ 3 times
- [ ] T121 [P] [US3] Brand validation on 5 golden landing pages
- [ ] T122 [P] [US3] Iteration golden-set integration in `TA/tests/integration/test_html_landing_iteration_e2e.py` (NEW), opt-in: 5 iteration patterns

### Implementation for Track G

- [ ] T123 [US3] Implement `TA/src/thinky_actions/skills/html_landing_pages/plan.py` (NEW): `LandingPagePlan`, `Section` with `component_ref` + `props`, `RawHtmlSection` (shared with html_presentation via base)
- [ ] T124 [US3] Register html-landing-pages components in the shared `register_component()` registry from T099 (no refactor required — shared base already lives in `TA/src/thinky_actions/skills/planning/components_base.py`)
- [ ] T125 [P] [US3] Implement component `hero_centered.py` in `TA/src/thinky_actions/skills/html_landing_pages/components/`
- [ ] T126 [P] [US3] Implement component `hero_split.py`
- [ ] T127 [P] [US3] Implement component `hero_full_bleed.py`
- [ ] T128 [P] [US3] Implement component `hero_video.py`
- [ ] T129 [P] [US3] Implement component `hero_gradient.py`
- [ ] T130 [P] [US3] Implement component `feature_grid_2.py`
- [ ] T131 [P] [US3] Implement component `feature_grid_3.py`
- [ ] T132 [P] [US3] Implement component `feature_grid_4.py`
- [ ] T133 [P] [US3] Implement component `feature_row.py`
- [ ] T134 [P] [US3] Implement component `feature_full_width.py`
- [ ] T135 [P] [US3] Implement component `testimonial_single.py`
- [ ] T136 [P] [US3] Implement component `testimonial_carousel.py`
- [ ] T137 [P] [US3] Implement component `logo_cloud.py`
- [ ] T138 [P] [US3] Implement component `stats.py`
- [ ] T139 [P] [US3] Implement component `stats_with_chart.py`
- [ ] T140 [P] [US3] Implement component `cta_band.py`
- [ ] T141 [P] [US3] Implement component `cta_split.py`
- [ ] T142 [P] [US3] Implement component `newsletter_signup.py`
- [ ] T143 [P] [US3] Implement component `contact_form.py`
- [ ] T144 [P] [US3] Implement component `book_demo.py`
- [ ] T145 [P] [US3] Implement component `pricing_table.py`
- [ ] T146 [P] [US3] Implement component `pricing_toggle.py`
- [ ] T147 [P] [US3] Implement component `comparison_matrix.py`
- [ ] T148 [P] [US3] Implement component `feature_checklist.py`
- [ ] T149 [P] [US3] Implement component `faq_accordion.py`
- [ ] T150 [P] [US3] Implement component `faq_grid.py`
- [ ] T151 [P] [US3] Implement component `step_by_step.py`
- [ ] T152 [P] [US3] Implement component `process_flow.py`
- [ ] T153 [P] [US3] Implement component `footer_simple.py`
- [ ] T154 [P] [US3] Implement component `footer_multi_column.py`
- [ ] T155 [US3] Implement `TA/src/thinky_actions/skills/html_landing_pages/renderer.py` (NEW): shares Jinja2 engine helpers with `html_presentation/renderer.py`
- [ ] T156 [US3] Register html-landing-pages in `render_dispatch.py` registry from T038
- [ ] T157 [P] [US3] Add `mode: planner_renderer` frontmatter to `TA/skills/html-landing-pages/SKILL.md` and trim body to planning guidance
- [ ] T158 [US5] Implement freeform telemetry counter in `TA/src/thinky_actions/skills/planning/components_base.py`: per-skill counter incremented on each `RawHtmlSection` encountered at render time; alert log line emitted by an aggregator job when rate over 100-call window exceeds `max_freeform_section_rate`
- [ ] T159 [P] [US5] Implement freeform-promotion candidate detector in `TA/src/thinky_actions/skills/planning/components_base.py`: hash the canonicalised tag pattern of each `RawHtmlSection`; when same hash recurs ≥ 3 times across plans, emit `freeform_promotion_candidate` log line for operator review
- [ ] T160 [P] [US3] Build 5 golden html-landing-pages fixtures in `TA/tests/fixtures/golden_plans/html_landing_pages/`
- [ ] T161 [P] [US3] Build 5 iteration patches for html-landing-pages in `TA/tests/fixtures/iteration_patches/html_landing_pages/`

**Checkpoint Track G**: html-landing-pages live with full component library + freeform telemetry. All three skills on planner+renderer + iteration.

---

## Phase 10: Polish & cross-cutting concerns

**Purpose**: telemetry rollups, cross-track regression sweeps, docs.

- [ ] T162 [P] Wire iteration-adoption telemetry in `LRA/src/retrieval_agent/observability/decorators.py`: emit `skill_iteration_dispatched` span attribute so the SC-005 dashboard query (≥ 30% iteration rate) is measurable
- [ ] T163 [P] Wire cost-attribution check in `LRA/src/retrieval_agent/graph/nodes/finalize.py`: log `iteration_cost_ratio = iteration_cost_usd / first_call_cost_usd` per turn so the constitutional gate (≤ 20%) is audited continuously
- [ ] T164 [P] Update `TA/CLAUDE.md` to mention the new `planning/` package, edit endpoint, and component library
- [ ] T165 [P] Update `LRA/CLAUDE.md` to mention plan-aware tool_output_metas + iteration intent in agent prompt
- [ ] T166 [P] Add an architecture overview diagram to `TA/docs/plan_architecture.md` (NEW): planner → renderer → persistence + iteration loop
- [ ] T167 Run cross-skill golden-set regression: all three skills, 5 fixtures each, generate + iterate. Compare brand-validation pre/post against pre-spec baseline. No regressions.
- [ ] T168 [P] Run determinism smoke (100-trial byte-identical) for all three skills nightly via existing `make smoke` (or add target if missing)
- [ ] T169 [P] Verify constitutional gates still pass after each track merge:
  - quality preservation (golden-set diff)
  - cost (iteration ≤ 20% of first-call)
  - backward compat (LLM-loop skill responses unchanged)
  - latency targets per skill
- [ ] T170 Update `LRA/specs/024-skill-plan-iteration/checklists/requirements.md` to check off completed items as tracks merge

---

## Dependencies summary

```text
Phase 1 (Setup)
  ↓
Phase 2 (Foundational)
  ↓
Phase 3 (Track A) ← MVP unlock
  ├─→ Phase 4 (Track B) ─┐
  └─→ Phase 5 (Track C) ─┴─→ Phase 6 (Track D) → Phase 7 (Track E)
                                                  ├─→ Phase 8 (Track F)
                                                  └─→ Phase 9 (Track G)
                                                  ↓
                                              Phase 10 (Polish, continuous)
```

## Parallel execution opportunities

- Within Phase 1: T002, T003, T006, T007, T009, T010 are all `[P]`.
- Within Phase 2: T012-T017, T020-T022 are all `[P]`.
- Within Phase 3: T023-T029 (tests), T034-T035, T040-T044 are `[P]` after their direct deps.
- Within Phase 4: T047-T054 (tests), T058-T061 are `[P]` after T055-T057.
- Within Phase 5: T063-T066 (tests), T068-T069 are `[P]`.
- Within Phase 8: T100-T111 (12 components) are all `[P]` after T098+T099.
- Within Phase 9: T125-T154 (30 components) are all `[P]` after T123+T124.
- Phase 10: T162-T169 mostly `[P]`.

The largest parallel windows are Phase 8 (12 components in parallel) and Phase 9 (30 components in parallel). Both are the longest single phases by elapsed code volume but compress well with parallel agents.

## MVP scope

User Story 1 (US1: refine in seconds, not minutes) plus the prerequisite US3 (cross-skill foundation, scoped to powerpoint-deck initially) is the MVP. That requires Tracks A + B + C + D + E for powerpoint-deck only. **Tracks F and G can ship later** without blocking the MVP user value.

Concrete MVP scope:
- Phase 1, 2, 3, 4, 5, 6, 7
- Skip Phase 8, 9 for v1; ship them in v2

Estimated wall-clock for MVP (one engineer, one repo at a time):
- Phase 1+2: ~half-day
- Phase 3 (Track A): ~3-5 days
- Phase 4 (Track B): ~2 days
- Phase 5 (Track C): ~1 day
- Phase 6 (Track D): ~half-day
- Phase 7 (Track E): coordinated with FE team, ~1-3 days
- **MVP total: ~8-12 days end to end**

Then Tracks F + G in parallel adds another ~5-7 days for full coverage.

## Format validation

All tasks above follow `[ID] [P?] [Story?] Description with file path`:
- Setup (Phase 1) tasks: no story label, file paths included
- Foundational (Phase 2) tasks: no story label, file paths included
- User-story tasks (Phase 3-9): story labels (US1, US2, US3, US5) per spec.md, file paths included
- Polish (Phase 10) tasks: no story label, file paths included
- 170 total tasks
- Parallel `[P]` markers applied where the underlying files are independent
