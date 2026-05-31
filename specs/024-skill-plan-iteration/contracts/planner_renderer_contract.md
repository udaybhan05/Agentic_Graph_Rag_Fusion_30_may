# Contract: Planner / Renderer pipeline (cross-skill)

Spec 024. Replaces and extends the Track 2 contract from spec 022 (powerpoint-deck only) with cross-skill semantics covering all three skills.

---

## Pipeline

```
                 ┌──────────────────────────────────────┐
                 │ POST /api/v1/execute_lra              │
                 │   body.skill_id ∈ {pptdeck, html-pres,│
                 │                    html-landing}      │
                 └─────────────────┬────────────────────┘
                                   │
                                   ▼
              executor.execute(skill_id, request, context)
                                   │
                          mode == "planner_renderer"?
                                   │
                       ┌─── yes ───┴─── no ───────────────┐
                       ▼                                  ▼
        ╭───── planner.plan() ─────╮           Legacy llm_loop (unchanged)
        │ 1 LLM call               │                       │
        │ Instructor + LiteLLM     │                       ▼
        │ schema = SkillPlan       │              ArtifactResponse (no plan fields)
        │ retry once on            │
        │   ValidationError        │
        ╰────────────┬─────────────╯
                     │ valid SkillPlan
                     ▼
        ╭───── render_dispatch ─────╮
        │ skill_id ──→ renderer:    │
        │   pptdeck   → pptx        │
        │   html-pres → jinja+pptx  │
        │   html-land → jinja       │
        ╰────────────┬───────────────╯
                     │ artifact path
                     ▼
        ╭── post-render brand-engine ──╮
        │ existing validator           │
        │ on violation → ActionResponse│
        │   status=failure             │
        ╰────────────┬─────────────────╯
                     │ pass
                     ▼
        ╭── persistence.save_plan ─────╮
        │ async fire-and-forget        │
        │ GCS sidecar in artifact dir  │
        │ retry on transient failure   │
        ╰────────────┬─────────────────╯
                     │
                     ▼
        ArtifactResponse {
          status: success,
          artifact: ArtifactRef,
          plan_id: uuid,
          plan_summary: PlanSummary,
          plan_url: str,
          latency_ms: { plan: ms, render: ms, persist: ms }
        }
```

---

## Planner LLM call

### System message

The base executor system prompt (Track 1 cache-marked) plus a per-skill planning preamble injected by `planner.plan()`:

```text
You are planning a {skill_id} artifact. Your job is to produce a structured plan
matching the SkillPlan JSON schema. The plan will be rendered deterministically
by a Python renderer; you do NOT emit any code. You ONLY emit the plan.

Constraints (enforced as schema validation):
{constraints derived from skill's Pydantic model}

Reference component library (for HTML skills):
{components and their prop shapes — for HTML skills only}
```

### User message

```text
{user's prompt verbatim, concatenated with their conversation_history and
retrieval_context, up to the LRA-side caps}
```

### Response format

```python
response_format = {
    "type": "json_schema",
    "json_schema": {
        "name": skill_plan_class.__name__,  # SlidePlan / LandingPagePlan
        "strict": True,
        "schema": skill_plan_class.model_json_schema(),
    },
}
```

### Retry policy

- Attempt 1: full call.
- On `ValidationError`: append the validation error message to the user message and retry once.
- On second `ValidationError`: raise `PlannerValidationError` to the caller. No further retries.

### Token budget

- Input: ~5-15 K (system + skill ref + user context + retrieval context).
- Output: ~2-5 K (full SkillPlan JSON).
- Stays well under the 9 000-token per-response cap from PR 22072.

---

## Renderer contract

### Function signature

```python
def render(
    plan: SkillPlan,
    output_dir: Path,
    template_library: TemplateLibrary,
) -> ArtifactResponse:
    """Pure function. Same input → same bytes."""
```

### Determinism guarantees

- No clocks: PowerPoint metadata `created` / `modified` set to `2000-01-01T00:00:00Z` sentinel.
- No RNG: any "choice" was made by the planner and captured in the plan.
- No subprocess output captured into the artifact.
- python-pptx and Jinja2 versions pinned in `pyproject.toml`.
- Brand CSS variables for HTML skills: variable names are stable across template versions; only the values change.

### Skill-specific renderers

#### powerpoint-deck

- Engine: python-pptx.
- Templates: bundled `.pptx` files in `skills/powerpoint-deck/templates/`, one per `LayoutType`.
- Renderer copies the relevant template, fills placeholders from each `Slide`'s fields, saves as `.pptx`.

#### html-presentation

- Engine: Jinja2 with brand CSS injection.
- Templates: per-component `.jinja2` files in `src/thinky_actions/skills/html_presentation/components/`.
- Renderer dispatches each `Slide` to its `component_ref.name` template; falls through to freeform sanitiser when `RawHtmlSection`.

#### html-landing-pages

- Engine: same as html-presentation.
- Templates: per-component `.jinja2` files in `src/thinky_actions/skills/html_landing_pages/components/`.
- Wider component library (~30 vs ~12).

### Brand validation

- Pre-render: Pydantic schema constraints catch most violations (slide count, bullet count, layout choice).
- Post-render: existing `brand-engine.js` validator runs against the rendered artifact for the remaining rules (asset existence, colour combinations, layout-template compatibility).
- On post-render failure: renderer raises `BrandValidationError` with the specific rule that failed; persistence is skipped; the response is `status=failure`.

---

## Persistence contract

### `save_plan(envelope: PlanEnvelope) -> str`

- Serialises `PlanEnvelope` to JSON.
- Writes to GCS at `plans/{thread_id}/{skill_id}/{plan_id}.json`.
- Async fire-and-forget. The artifact response ships before persistence completes.
- On transient failure: 3 retries with exponential backoff. On permanent failure: log `plan_persist_failed` with `plan_id`; the artifact still ships.

### `load_plan(plan_id: str) -> PlanEnvelope`

- Sync read from GCS.
- Raises `PlanNotFoundError` on miss.

### `list_revisions(thread_id: str, skill_id: str) -> list[PlanEnvelope]`

- Returns the revision tree for the given (thread, skill) pair.
- Optional in v1; required for the FE history view (P3).

---

## Test surface

### Unit (per skill)

- Plan validator: rejects out-of-cap slides/sections, missing required fields, invalid layout types, invalid component references.
- Plan validator (Slide): bullet length, title length, image hint exactly-one-of constraint.
- Renderer determinism: same plan → same bytes across 100 trials. Marked `@pytest.mark.smoke`.
- Renderer brand pass: all golden-set fixtures produce artifacts that pass post-render validation.
- Mode dispatch: SKILL.md frontmatter `mode: planner_renderer` activates the new path; `mode: llm_loop` (or absent frontmatter) preserves the old path.

### Integration

- End-to-end: user request → planner → render → artifact + plan sidecar. Marked `@pytest.mark.integration`.
- Backward compatibility: skills still on `mode: llm_loop` produce `ArtifactResponse` without plan fields; downstream consumers handle the missing fields.

### Per-component (HTML skills only)

- Each component module ships a unit test verifying its prop validation + a sample-render snapshot test.
- Freeform sanitiser: bleach allowlist tests covering XSS vectors, escaped brand markup, allowed/disallowed tags.
