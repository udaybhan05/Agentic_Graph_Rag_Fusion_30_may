# Contract: Frontend payload (AG-UI tool-call meta extension)

Spec 024. Defines the additive payload the FE receives via existing AG-UI tool-call events, and the affordances the FE renders.

---

## AG-UI `tool_call_meta` extension

### Existing shape (preserved)

```typescript
type ToolCallMeta = {
  tool_id: string;
  tool_name: string;
  status: "running" | "success" | "error";
  artifact_url?: string;
  // ... other existing fields
};
```

### Additive fields (new in this spec)

```typescript
type ToolCallMeta = {
  // ... existing fields preserved
  plan_id?: string;
  plan_summary?: PlanSummary;
  plan_url?: string;          // GBBE proxy URL for full plan
  template_version_drift?: boolean; // true on iteration when versions differ
};

type PlanSummary = {
  title: string;
  slide_count?: number;       // present for decks / presentations
  section_count?: number;     // present for landing pages
  summary_bullets: string[];  // exactly 4 items
};
```

### Backward compatibility

- Events emitted by skills still on `mode: llm_loop` carry NO new fields. FE renders them exactly as today (artifact link only).
- Events from planner+renderer skills carry the additive fields. FE dispatches to the new collapsible UX when `plan_id` is present.

---

## Inline rendering (always visible)

FE renders a 4-bullet summary inline in the chat after every successful skill call that has `plan_summary`:

```text
✓ Generated Q3 Sales Review (10 slides)
  • Title slide + agenda
  • 5 KPI breakdown slides
  • 3 customer story slides
  • Closing thank-you

  [View details ▾]   [Download deck]
```

The `[View details ▾]` button toggles the expanded view. The download link is the existing artifact URL (unchanged).

---

## Expanded view (collapsible)

Clicking `[View details ▾]` lazily fetches the full plan from GBBE and renders a slide-by-slide / section-by-section table.

### Fetch

```typescript
GET /api/skill-plans/{plan_id}
```

The full plan includes per-slide / per-section detail (layout/component, title, bullets, image hints, speaker notes).

### Layout — powerpoint-deck and html-presentation

```text
Slide 1   TITLE          "Q3 Sales Review"
                         subtitle: "Fiscal Year 2026"           [Edit slide]
─────────────────────────────────────────────────────────────────────────
Slide 2   AGENDA         "Today's agenda"
                         3 bullets                              [Edit slide]
─────────────────────────────────────────────────────────────────────────
Slide 3   KPIS           "Revenue performance"
                         4 KPI cards                            [Edit slide]
...
```

### Layout — html-landing-pages

```text
Section 1  HeroSplit       headline: "Stop guessing — start shipping"
                                                                 [Edit section]
─────────────────────────────────────────────────────────────────
Section 2  FeatureGrid3    heading: "Why developers choose us"
                           3 feature items                       [Edit section]
─────────────────────────────────────────────────────────────────
Section 3  TestimonialCarousel  4 testimonials                   [Edit section]
...
```

---

## Edit affordance

Clicking `[Edit slide N]` or `[Edit section N]` populates the chat input with a structured prompt template:

For powerpoint-deck:
```text
Edit slide 2 (AGENDA — "Today's agenda"):

```

For html-landing-pages:
```text
Edit section 3 (TestimonialCarousel):

```

The user types their change after the colon. On submit, the FE sends the message with `prior_plan_id` set to the current plan's `plan_id` in the tool-args metadata.

LRA's agent recognises the `prior_plan_id` and dispatches to thinky-actions's `/api/v1/skills/edit` endpoint instead of `/execute_lra`.

---

## Template-version drift handling

When the iteration response includes `template_version_drift: true`, FE shows a small banner above the new artifact:

```text
⚠ The brand template has been updated since the original deck.
  Visual style may differ slightly. [Use original style instead]
```

Clicking `[Use original style instead]` re-runs the iteration with `?preserve_template_version=true` (P3 query param; not required in v1).

---

## Revision history (P3, optional in v1)

If GBBE's `/api/skill-plans/:threadId/history` endpoint ships, FE adds a "Show history" affordance to the expanded view:

```text
[Show history ▾]
  v1.0  04/27 10:00  initial generation
  v1.1  04/27 10:05  "change slide 2 title"
  v1.2  04/27 10:08  "remove the testimonial"
  v1.3  04/27 10:12  "add a closing CTA"        ← current
```

Clicking a historical revision rewinds to that revision (renders only, no LLM call) and updates `latest_plan_id`.

---

## Telemetry (FE-side)

FE emits the following events to existing analytics surface:

| Event | Trigger |
|---|---|
| `skill_plan_summary_shown` | inline summary rendered |
| `skill_plan_expanded` | user clicks View details |
| `skill_edit_affordance_used` | user clicks Edit slide / Edit section |
| `skill_iteration_dispatched` | message with prior_plan_id sent |
| `skill_revision_rewind` | user clicks a historical revision (P3) |

These feed the spec's `SC-005` adoption metric (≥ 30 % iterations within a thread) and the freeform/promotion telemetry (Tracks F+G).

---

## Test surface (FE-side, glass-box-fe)

### Unit (Vitest / React Testing Library)

- `SkillPlanSummary` renders 4 bullets when `plan_summary` is present.
- `SkillPlanSummary` renders nothing when `plan_summary` is absent (backward compat with `mode: llm_loop` skills).
- `SkillPlanExpanded` lazy-fetches plan JSON on first expand.
- `SkillPlanExpanded` renders per-slide entries with consistent indices matching the expanded view layout.
- `dispatchSkillEdit` populates input correctly per skill.

### Integration (Cypress or equivalent)

- Generate deck → see inline summary → click View details → see expanded view → click Edit slide 2 → input populated → submit → new artifact arrives faster than original.
- Generate landing page → same flow.
- Skill on `mode: llm_loop` → no plan UI shown, artifact link only.
