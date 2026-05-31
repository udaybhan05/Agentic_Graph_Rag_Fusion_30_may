# Data Model: Skill plan-trace as canonical artifact + structured iteration

Phase 1 entity definitions for spec 024. These models are the wire format between planner / patcher / renderer / persistence / FE. They map directly to Pydantic classes in `thinky_actions.skills.planning` and per-skill packages.

---

## Entity hierarchy

```text
PlanEnvelope (the persisted record — has the full plan + revision metadata)
└── SkillPlan (discriminator: skill_id)
    ├── SlidePlan         # powerpoint-deck, html-presentation
    │   └── Slide[]
    │       ├── layout: LayoutType
    │       ├── component_ref: ComponentRef     # html-presentation only
    │       ├── content fields (title, bullets, image_hint, ...)
    │       └── speaker_notes
    └── LandingPagePlan   # html-landing-pages
        └── Section[]
            ├── component_ref: ComponentRef
            └── props: ComponentProps  (variant per component)

PatchEnvelope (the patcher's output)
├── operations: list[PatchOperation]   # RFC 6902
└── confidence: float

ChangeRequest (the iteration input)
├── prior_plan_id
├── change_request: str (natural language)
└── thread_id, skill_id

PlanRevision (the GCS-persisted artifact)
├── plan_id, parent_plan_id, schema_version, template_library_version
├── plan: SkillPlan
└── created_at, originating_change_request

CrossSessionPlanRecord (the LangGraph hot record)
└── { latest_plan_id, summary, schema_version, template_library_version, updated_at }
```

---

## Core entities

### PlanEnvelope

The persisted record of a plan revision. Lives in GCS as JSON; loaded into `SkillPlan` for rendering.

| Field | Type | Constraints | Notes |
|---|---|---|---|
| `plan_id` | str (UUID) | required | Globally unique identifier for this revision. |
| `parent_plan_id` | str (UUID) \| None | optional | Points to the prior revision; `None` for root. Forms a tree. |
| `schema_version` | str (semver) | required | E.g., `"1.0.0"`. Bumped on incompatible plan-model changes. |
| `template_library_version` | str (semver) | required | Pinned at render time. Surfaced on iteration if mismatched. |
| `skill_id` | str | required, enum-bounded | One of `powerpoint-deck`, `html-presentation`, `html-landing-pages`. |
| `thread_id` | str | required | Conversation thread that originated this plan. |
| `originating_change_request` | str \| None | optional | Natural-language change request for non-root revisions; `None` for root. |
| `plan` | SkillPlan | required | The actual plan content. Polymorphic on `skill_id`. |
| `created_at` | datetime | required | Set server-side at persistence time. |

**Validation rules**:
- `plan_id` must be unique within the GCS bucket.
- `parent_plan_id`, if provided, must reference an existing plan in the same `thread_id` and `skill_id`.
- Root revisions (`parent_plan_id is None`) must have `originating_change_request is None`.
- Non-root revisions must have `originating_change_request` set.

**State transitions**: PlanEnvelopes are immutable once persisted. Iteration creates a new revision; never mutates the old one.

---

### SkillPlan (abstract / discriminator base)

The actual plan content. Polymorphic over `skill_id`. Three concrete subclasses today.

#### SlidePlan (powerpoint-deck, html-presentation)

| Field | Type | Constraints |
|---|---|---|
| `title` | str | required, max 120 chars |
| `slides` | list[Slide] | required, min 1, max 30 |
| `summary_bullets` | list[str] | required, exactly 4 items, each max 200 chars (used for FE inline summary) |

**Validation rules** (from PR 22064 + new):
- `slides[0].layout` MUST be `LayoutType.TITLE`.
- `slides[-1].layout` MUST be `LayoutType.THANK_YOU`.
- `len(slides) ≤ 30`.

#### LandingPagePlan (html-landing-pages)

| Field | Type | Constraints |
|---|---|---|
| `title` | str | required, max 200 chars |
| `sections` | list[Section] | required, min 1, max 25 |
| `summary_bullets` | list[str] | required, exactly 4 items, each max 200 chars |
| `meta_description` | str \| None | optional, max 160 chars (for SEO) |

**Validation rules**:
- First section SHOULD be a Hero variant (recommended, not enforced — pages can start with a brief intro).
- Last section SHOULD be a Footer variant or CTA variant.
- `len(sections) ≤ 25`.

---

### Slide (powerpoint-deck, html-presentation)

A single slide.

| Field | Type | Constraints |
|---|---|---|
| `layout` | LayoutType | required, enum |
| `title` | str | required, max 120 chars |
| `subtitle` | str \| None | optional, max 200 chars |
| `bullets` | list[str] | optional, max 15 items, each max 300 chars |
| `image` | ImageHint \| None | optional |
| `supergraphic_colour` | enum {lime, cream, charcoal, coral} \| None | optional |
| `speaker_notes` | str \| None | optional, max 2000 chars |
| `component_ref` | ComponentRef \| None | required for html-presentation, omitted for powerpoint-deck |

The `component_ref` field discriminates between the two skills sharing this Slide model:
- powerpoint-deck: `component_ref is None`. The `layout` value alone selects the .pptx template.
- html-presentation: `component_ref` names a component module under `html_presentation/components/`. The `layout` value is a coarse-grained category; the component handles rendering.

---

### Section (html-landing-pages)

A single page section.

| Field | Type | Constraints |
|---|---|---|
| `component_ref` | ComponentRef | required |
| `props` | ComponentProps | required, type-discriminated by `component_ref.name` |

Sections do not have a fixed layout enum; they're typed by their component reference. ~30 component variants total.

---

### LayoutType (enum, powerpoint-deck-shaped)

Existing enum from PR 22064. Closed-world for powerpoint-deck:

```text
TITLE | AGENDA | BREAKER | STATEMENT | CARD_GRID | BULLETS |
SPLIT_IMAGE | TIMELINE | KPIS | COMPARISON | THANK_YOU
```

Same enum reused for html-presentation as a coarse category. Adding a new entry requires a matching template file + renderer case in both renderers.

---

### ComponentRef

A reference to a typed component in the per-skill component library.

| Field | Type | Constraints |
|---|---|---|
| `name` | str | required, must match a registered component name |
| `version` | str (semver) | optional, defaults to current; pin if a plan needs an old version's behaviour |

**Validation rules**:
- `name` must resolve to a registered component in the active library for this skill.
- Unknown names raise `UnknownComponentError` at validation time (before render).

---

### ComponentProps (abstract / discriminator base)

Per-component typed prop model. Each component module defines its own subclass with field-level constraints.

Examples (sketch — full models in component modules):

#### HeroCenteredProps (html-landing-pages)

| Field | Type | Constraints |
|---|---|---|
| `headline` | str | required, max 120 chars |
| `subheadline` | str \| None | optional, max 240 chars |
| `cta` | CTASpec \| None | optional |
| `background` | enum {none, gradient, image} | default `none` |
| `background_image_hint` | ImageHint \| None | required if `background == "image"` |

#### FeatureGrid3Props (html-landing-pages)

| Field | Type | Constraints |
|---|---|---|
| `eyebrow` | str \| None | optional, max 60 chars |
| `heading` | str | required, max 120 chars |
| `items` | list[FeatureItem] | required, exactly 3 items |

#### RawHtmlSection (html-presentation, html-landing-pages)

The freeform escape hatch. Goes through `bleach` sanitiser + brand CSS injection.

| Field | Type | Constraints |
|---|---|---|
| `raw_html` | str | required, max 8000 chars (post-sanitisation) |
| `reason` | str | required, max 200 chars (why a typed component wasn't used — telemetry signal) |

**Validation rules**:
- Sanitisation runs before render; rejected HTML returns `SanitiserError` naming the offending element.
- `reason` is logged for operator visibility into freeform usage patterns.

---

### ImageHint

Renderer directive for an image slot. From PR 22064.

| Field | Type | Constraints |
|---|---|---|
| `asset_id` | str \| None | optional, max 200 chars |
| `semantic_query` | str \| None | optional, max 500 chars |
| `role` | enum {supergraphic, icon, photo, logo, flag} | default `photo` |

**Validation rules**: exactly one of `asset_id` / `semantic_query` must be provided.

---

## Patch entities

### PatchOperation (RFC 6902 shape)

A single edit operation against a plan.

| Field | Type | Constraints |
|---|---|---|
| `op` | enum {add, remove, replace, move, copy, test} | required |
| `path` | str (JSON Pointer) | required |
| `value` | any (JSON-serialisable) | required for `add`, `replace`, `test`; absent for `remove` |
| `from` | str (JSON Pointer) | required for `move`, `copy` |

**v1 supported subset**:
- `add` to a list (e.g., insert a section at index N)
- `remove` from a list or a field
- `replace` field values

**v1 explicitly unsupported** (out of spec scope):
- `move` and `copy` between arbitrary paths (no slide-reordering UX in v1)
- `test` (we don't expose dry-run iteration)

The patcher MUST emit only ops in the supported subset. Validation rejects unsupported ops.

---

### PatchEnvelope (patcher output)

The wire format from the patcher LLM call.

| Field | Type | Constraints |
|---|---|---|
| `operations` | list[PatchOperation] | required, max 20 ops per envelope |
| `confidence` | float | required, [0.0, 1.0] |
| `rationale` | str | required, max 500 chars (plain-language explanation of what the ops do — surfaced to FE on confirmation UX, optional in v1) |

**Validation rules**:
- `confidence < PlanningSettings.patcher_confidence_floor` → reject with regenerate suggestion.
- `len(operations) == 0` → reject (patcher said "no change needed", but we already know there's a change request).
- All ops must use the v1 supported subset.

---

### ChangeRequest (iteration input)

The user-facing iteration input.

| Field | Type | Constraints |
|---|---|---|
| `prior_plan_id` | str (UUID) | required |
| `change_request` | str | required, max 1000 chars |
| `thread_id` | str | required |
| `skill_id` | str | required, must match the prior plan's skill |

Rejected if the prior plan doesn't exist, doesn't match `thread_id`, or doesn't match `skill_id`.

---

## Hot-store entity

### CrossSessionPlanRecord

What LRA stores in LangGraph's cross-session store under key `("plans", thread_id, skill_id)`.

| Field | Type | Constraints |
|---|---|---|
| `latest_plan_id` | str (UUID) | required |
| `summary` | PlanSummary | required |
| `schema_version` | str (semver) | required |
| `template_library_version` | str (semver) | required |
| `updated_at` | datetime | required |

#### PlanSummary (the FE-inline surface)

| Field | Type | Constraints |
|---|---|---|
| `title` | str | required, max 200 chars |
| `slide_count` | int \| None | optional (decks/presentations) |
| `section_count` | int \| None | optional (landing pages) |
| `summary_bullets` | list[str] | required, exactly 4 items |

Total record size MUST stay under 1 KB so the cross-session store stays performant.

---

## State transitions

```text
NEW GENERATION:
  user request → planner.plan() → SlidePlan → render → PlanEnvelope (root, parent=None)
                                                         ↓
                                              GCS save + LRA hot record update

ITERATION:
  ChangeRequest → load PlanEnvelope(prior) → patcher.patch() → PatchEnvelope
                                                                 ↓
                                                          confidence < floor? → REJECT (regenerate suggestion)
                                                                 ↓ ≥ floor
                                                          apply ops to plan → re-validate
                                                                 ↓ valid
                                                          render → PlanEnvelope (parent=prior_plan_id)
                                                                 ↓
                                                  GCS save + LRA hot record update (latest_plan_id advanced)

REWIND:
  user request → load PlanEnvelope(target_id) → render only → return artifact
                                                  (NO patcher LLM call, NO new revision)
```

---

## Backward compatibility

- Existing `ArtifactResponse` shape preserved. New fields (`plan_id`, `plan_summary`, `plan_url`) are optional.
- Skills not yet ported continue with `mode: llm_loop` and emit `ArtifactResponse` without plan fields. LRA / GBBE / FE handle missing plan fields by rendering the artifact-only path.
- LangGraph cross-session store key namespace `("plans", ...)` is new; no collision with existing user-preference keys.
- Schema-version major bumps disable iteration on stale plans but don't break re-rendering them (rewind still works against the original schema).
