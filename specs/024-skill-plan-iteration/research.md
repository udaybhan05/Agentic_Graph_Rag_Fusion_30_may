# Research: Skill plan-trace as canonical artifact + structured iteration

Phase 0 design decisions for spec 024. Each decision states what was chosen, why, and what alternatives were ruled out.

---

## R1 — Patch representation: RFC 6902 JSON Patch ops

**Decision**: Use [RFC 6902](https://datatracker.ietf.org/doc/html/rfc6902) JSON Patch operations as the wire format between the patcher LLM call and the patch application step.

**Rationale**:
- Standard, well-specified, deterministic application.
- Mature Python library (`jsonpatch`) handles the application; we don't reimplement.
- Each op has `{op, path, value}` — small token cost vs re-emitting the full plan (a 30-slide deck is ~5 K tokens; one patch op is 20-50).
- Operations are reviewable, reversible (each op has a known inverse), and diffable.
- Shape pairs naturally with Pydantic-validated targets (`path` is a JSON Pointer into the plan, `value` is structured JSON).

**Alternatives considered**:
- *Re-emit full plan*: simpler prompt but 10× more tokens per iteration, and harder to undo.
- *Custom patch DSL*: would need our own parser and validator. RFC 6902 is already understood by humans, libraries, and the LLM training data.
- *RFC 7396 JSON Merge Patch*: simpler but cannot express deletions or array operations cleanly. Insufficient for our use cases (e.g. removing a section).

---

## R2 — Structured-output mechanism: Instructor + LiteLLM (already in stack)

**Decision**: Use Instructor 1.15+ with LiteLLM for both planner and patcher LLM calls. Schema is derived from the Pydantic models (`SlidePlan.model_json_schema()` for the planner, a `PatchEnvelope` model for the patcher).

**Rationale**:
- Already in thinky-actions's dependency tree. No new top-level dependency.
- LiteLLM forwards OpenAI-style `response_format = {"type": "json_schema", ...}` to Anthropic Sonnet 4.6, which supports structured output natively.
- Validation is automatic; on parse failure, Instructor's retry hook plus our explicit retry-once-with-error-appended pattern (PR 22064 precedent) handles transient malformation.
- Lifecycle hooks already wired (PR 22057) so per-call telemetry comes free.

**Alternatives considered**:
- *Function-calling tool-use with a constrained schema*: same outcome with more ceremony. The structured-output route is the canonical Instructor pattern.
- *Switch to OpenAI direct*: not warranted; Sonnet 4.6 + Vertex remains our model choice.
- *Hand-rolled JSON parsing with retry*: that's what Instructor wraps. No need to reimplement.

---

## R3 — Plan persistence: GCS sidecar + LangGraph hot record

**Decision**: Two-tier storage. Durable plan record lives in GCS at `plans/{thread_id}/{skill_id}/{plan_id}.json`, in the same bucket as artifact zips. Hot per-thread record lives in LangGraph's cross-session store, keyed `(thread_id, skill_id) → {latest_plan_id, summary, schema_version, template_library_version}`.

**Rationale**:
- GCS gives us durable, retention-aligned storage with the same authz pattern we already use for artifacts. No new bucket, no new IAM.
- LangGraph cross-session store gives sub-millisecond reads on the hot path (every iteration does a lookup; we don't want a GCS round-trip per iteration). Already used for user preferences (currency, response format).
- Storing only `(plan_id, summary)` in the hot store keeps it under 1 KB per (thread, skill) — well within memory budget. Full plan goes to FE on expand via the GBBE proxy.
- GCS write is async fire-and-forget on save with retry on transient failure. The artifact ships even if persistence fails (graceful degradation; the plan is logged for manual recovery).

**Alternatives considered**:
- *Postgres*: overkill for ~5-15 KB JSON blobs with no relational queries. We're not querying plans by content; we're fetching by ID. Postgres adds infra surface for no win.
- *In-process cache only*: lost on pod restart. Iterating after a deploy would fail. GCS gives us survivability.
- *Stuff full plan into LangGraph state*: blows past the practical state-size budget. Kept it small for sub-ms reads.

---

## R4 — HTML rendering engine: Jinja2 + bleach + brand CSS injection

**Decision**: Jinja2 for component templates. `bleach` for the freeform-section sanitiser allowlist. Brand CSS variables injected into the template scope at render time.

**Rationale**:
- Jinja2 is the standard Python templating engine — well-known, fast, deterministic, no surprises. Components render in milliseconds.
- `bleach` is the most-used Python HTML sanitiser. Battle-tested allowlist behaviour. We use it only for the freeform escape hatch; typed components don't go through it.
- Brand CSS injection happens once per render — the component templates reference `var(--brand-primary)` etc., and the renderer wraps the output in a `<style>` block with the brand variables for the active template version.

**Alternatives considered**:
- *Mako, Tornado templates*: Jinja2 is more widely known and has better Python tooling.
- *Direct HTML string manipulation*: error-prone and not what templating engines are for.
- *Allow arbitrary HTML in components without sanitisation*: opens an XSS surface and a brand-violation surface. `bleach` allowlist is the disciplined path.

---

## R5 — PowerPoint rendering: python-pptx + bundled .pptx templates

**Decision**: python-pptx as the rendering library. Bundled `.pptx` template files (one per `LayoutType`) loaded from the skill's `templates/` directory. Renderer copies the relevant template, fills placeholders from the plan, saves to the output folder.

**Rationale**:
- python-pptx is mature, well-documented, the de-facto standard. Already in the dependency tree.
- Layout templates as `.pptx` files (not generated XML) means brand designers can iterate on the templates without touching Python code. Track 2A presupposed this approach.
- Brand validation runs post-render via the existing `brand-engine.js` validator (called via subprocess; output captured but not in the artifact).

**Alternatives considered**:
- *Generate PPTX XML by hand*: this is what the LLM was doing before, and the source of most failure modes (negative dimensions, malformed XML). Move away from this entirely.
- *Use a different deck library (Apache POI via subprocess)*: heavier and slower; python-pptx is sufficient.

---

## R6 — Patcher confidence floor: 0.5 default, operator-tunable

**Decision**: The patcher emits a `confidence: float` field in `[0.0, 1.0]` indicating how confident it is that its ops correctly translate the user's change request. Below the floor (default 0.5), the system refuses iteration and recommends full regeneration. The threshold is configurable via `PlanningSettings.patcher_confidence_floor`.

**Rationale**:
- Vague iteration requests ("make it better", "polish slide 3") are the dominant failure mode. Without a confidence floor, the patcher invents structure (high-risk) or refuses inconsistently.
- A self-reported confidence is imperfect but it's what current LLMs offer. We pair it with downstream observation (user-correction rate) so we can calibrate.
- Operator-tunable: starts at 0.5, will be tuned via two-week shadow data on dev. If users frequently reject "low-confidence" patches that turn out to be correct, lower the floor; if they correct "high-confidence" patches, raise it.

**Alternatives considered**:
- *No confidence gate, accept everything*: leads to silent miss-translations of vague requests. Bad UX.
- *Token-probability proxy from LLM*: not exposed by Sonnet's API in a useful way.
- *Two-LLM-call ensemble*: doubles cost, not justified at this stage.

---

## R7 — Schema versioning: semver per skill, refuse-on-major

**Decision**: Each plan model declares its `schema_version: str` (semver). Adding optional fields = minor bump (forward-compatible, iteration auto-upgrades). Removing fields or changing required fields = major bump (forward-incompatible, iteration refuses with regenerate suggestion).

**Rationale**:
- Schema evolution is unavoidable; planners get richer over time. Hard-coding "current schema" everywhere creates a forced migration on every change.
- Refuse-on-major rather than auto-migrate-on-major because old plans shouldn't silently produce different output after a major schema change. User should be aware they're regenerating.
- Forward-compatible additions are common and shouldn't disrupt iteration; auto-upgrade handles them.

**Alternatives considered**:
- *Auto-migrate everything*: silent drift; user can't tell whether their iteration changed because of their request or because of a schema migration.
- *Hard-pin schema version per persisted plan with no migration*: forces full regeneration on every minor change, defeating the iteration value prop.
- *Stamp schema version but don't enforce*: makes the field decorative. Worse than not having it.

---

## R8 — Iteration intent detection: explicit-only (conservative)

**Decision**: A skill call is treated as iteration only when the agent's tool args explicitly include `prior_plan_id`. Free-text mention of "the prior deck" without an identifier defaults to new generation. The agent populates `prior_plan_id` only when the user's message references a slide/section by index (or a known content keyword) AND a prior plan for the same skill exists in cross-session memory for the current thread.

**Rationale**:
- False-positive iteration on a fresh-start request is catastrophic UX (user wanted a new deck, got a patched old one).
- False-negative (full re-gen when user wanted iteration) is recoverable (user just types "no, edit the previous deck instead").
- Start conservative; loosen later with telemetry data on miss rate.

**Alternatives considered**:
- *Liberal: agent infers iteration from conversation history*: too easy to misfire on ambiguous "make a deck about X" mid-conversation.
- *FE-only signal: user must click an explicit "Edit" button*: works but loses natural-language conversational UX. Hybrid (this decision) is best of both: agent-detected iteration when signals are clear, explicit FE-driven iteration as fallback.

---

## R9 — Freeform-section escape hatch: typed sanitisation + telemetry-driven promotion

**Decision**: HTML skills define a `RawHtmlSection` component as part of the plan model. Renderer routes these through `bleach` with a brand-approved allowlist + brand CSS variable injection. Telemetry counts freeform usage per skill; alerts fire when the rate exceeds `max_freeform_section_rate` (default 0.15). Recurring freeform shapes are promoted to typed components when the same shape (canonicalised by tag pattern) recurs ≥ 3 times.

**Rationale**:
- Pure-typed component library is too restrictive for an open medium like HTML. Some users legitimately need novel layouts.
- Pure-freeform regresses to the current LLM-loop world (lost determinism, brand drift).
- Hybrid with telemetry-driven promotion: typed-by-default, freeform-by-exception, with a feedback loop to expand the library.

**Alternatives considered**:
- *No escape hatch (fail-closed)*: forces users with novel needs back to the old LLM-loop path. Bad migration story.
- *Unlimited freeform*: defeats the spec's expressiveness goals. Need the alert.
- *Promote on first occurrence*: too noisy; one-offs aren't worth a typed component.

---

## R10 — Renderer determinism enforcement

**Decision**: The renderer is a pure function of `(plan, template_library_version)`. Concretely:
- No clocks. PowerPoint metadata `created`/`modified` timestamps are overridden to a fixed sentinel (`2000-01-01T00:00:00Z`).
- No RNG. Any "choice" the renderer makes is captured in the plan, not generated at render time.
- No subprocess output goes into the artifact (brand-engine validator output is captured separately for telemetry but doesn't affect the artifact).
- python-pptx and Jinja2 versions are pinned in `pyproject.toml`.
- Verified by a 100-trial byte-identical regression test (Track A onwards). Marked `@pytest.mark.smoke` so it runs on every PR.

**Rationale**:
- Determinism is what makes the result-cache (Track 3 of spec 022) trivial later: cache key becomes `sha256(plan_json + template_library_version)`.
- Determinism is what makes "I only changed the title, why did slide 5 also drift?" never happen.
- Without enforcement at the test layer, drift creeps in via dependency upgrades; the 100-trial test catches it.

**Alternatives considered**:
- *Trust developers to maintain determinism manually*: drift is inevitable without a test gate.
- *Run only N=10 trials*: the bug class we're guarding against (e.g. dict iteration order, hash randomisation) shows up in tail trials. 100 is cheap and high-confidence.

---

## R11 — LangGraph cross-session memory schema

**Decision**: Add a new key shape under the existing cross-session store namespace:

```python
# Key: ("plans", thread_id, skill_id)
# Value:
{
    "latest_plan_id": "uuid",
    "summary": {
        "title": "Q3 Sales Review",
        "slide_count": 10,
        "summary_bullets": ["...", "..."]
    },
    "schema_version": "1.0.0",
    "template_library_version": "2026.04",
    "updated_at": "2026-04-27T10:00:00Z"
}
```

**Rationale**:
- Reuses the existing cross-session store (Memory backend by default, Postgres when `CHECKPOINTER__BACKEND=postgres`); no new infra.
- Keyed by (thread, skill) so each skill maintains its own latest plan in the conversation.
- Stores the summary the FE needs inline (4 bullets); full plan stays on GCS.
- Aligned with the existing user-preferences storage pattern (deterministic non-LLM extraction, persisted to the Store).

**Alternatives considered**:
- *Single-key per thread (collide all skills)*: ambiguous when user has both a deck and a landing page in the same thread.
- *Store full plan in cross-session memory*: fast reads but blows the practical state-size budget; LangGraph's checkpoint serialisation is not designed for 15 KB blobs per thread × N threads.

---

## R12 — FE collapsible payload shape (additive to AG-UI tool events)

**Decision**: The plan summary rides on existing AG-UI tool-call events as additional fields on `tool_call_meta`:

```typescript
type ToolCallMeta = {
  // ... existing fields
  plan_id?: string;
  plan_summary?: {
    title: string;
    slide_count?: number;       // present for decks/presentations
    section_count?: number;     // present for landing pages
    summary_bullets: string[];  // 4 bullets
  };
  plan_url?: string;            // GBBE proxy URL
};
```

**Rationale**:
- Reuses AG-UI tool-event protocol — the FE already knows how to render `tool_call_meta`.
- Additive; existing events without these fields render exactly as before.
- The full plan ships only on FE expand (lazy load via the GBBE proxy URL), keeping the tool event small.

**Alternatives considered**:
- *New top-level AG-UI event type for plan*: doubles protocol surface. Easier to extend tool-call-meta.
- *Stuff the full plan inline*: blows the AG-UI event size budget for long decks; FE expansion latency is fine.

---

## Summary of decisions

| ID | Topic | Decision |
|---|---|---|
| R1 | Patch format | RFC 6902 JSON Patch |
| R2 | Structured output | Instructor + LiteLLM |
| R3 | Persistence | GCS durable + LangGraph hot |
| R4 | HTML rendering | Jinja2 + bleach + brand CSS injection |
| R5 | PPT rendering | python-pptx + bundled templates |
| R6 | Confidence floor | 0.5 default, tunable |
| R7 | Schema versioning | semver, refuse-on-major |
| R8 | Iteration intent | Explicit `prior_plan_id` only |
| R9 | Freeform escape | Typed sanitisation + telemetry promotion |
| R10 | Determinism | Pure-function renderer, pinned versions, 100-trial regression |
| R11 | Hot store schema | `("plans", thread_id, skill_id)` keyed |
| R12 | FE payload | Additive on AG-UI `tool_call_meta` |

All NEEDS CLARIFICATION resolved.
