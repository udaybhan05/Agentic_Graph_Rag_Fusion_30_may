# Contract — Planner Aesthetic Directive

**Owner**: `skills/html-presentation/SKILL.md` and `skills/html-landing-pages/SKILL.md` (the body content the planner LLM reads as part of its system prompt under `mode: planner_renderer`).

**Consumer**: the planner LLM call inside `thinky_actions.skills.planning.planner.plan(...)`.

---

## D1 — Block placement

Each `SKILL.md` MUST contain a section titled `## Aesthetic directive` (or equivalent — the section header is matched verbatim by the test that asserts the directive is present). The block MUST appear above the component-list section so the LLM reads it before being shown the typed-component vocabulary.

---

## D2 — Required directive clauses

The directive block MUST include these clauses, verbatim or with negligible rewording:

| Clause | Purpose |
|---|---|
| **Alternate background colours across adjacent sections** (`white` → `cream` → `ink` → `wash`); never two adjacent same. | Forces visual rhythm; mirrors the existing brand-checklist rule "No two adjacent slides share the same background colour". |
| **Use exactly one ink-background section per page** to punctuate, not as the dominant tone. | Prevents all-dark pages and gives every page one strong contrast moment. |
| **Open with a hero variant; close with a CTA banner.** | Fixes the page bookends — common landing-page pattern. |
| **Vary the hero choice by inferred page tone**: `hero_photo` for warm/credibility-led pages, `hero_dark` for technical/exec-summary pages. | Prevents the planner from defaulting to one hero variant always. |
| **Use the new typed components** (Testimonial Carousel, Pricing Table, FAQ Accordion, Logo Cloud, Callout Box) **where they fit the page's purpose**, but **don't over-use any single new component** — at most one Testimonial Carousel and one Pricing Table per page. | Counters the over-fixation risk after Track E lands. |

After Track E adds the new components, the directive references them; before Track E, the new-components clause is a placeholder (or the directive ships with Track C and is amended in Track E — see plan).

---

## D3 — Prompt-path verification (Track C precondition)

Before shipping Track C, verify that the planner module reads SKILL.md body content into the LLM's system prompt under `mode: planner_renderer`. Two possible states:

1. **SKILL.md body is already loaded** — the directive lands automatically. No code change. Track C is purely a markdown edit.
2. **Only frontmatter is loaded** (mode, slash_command, etc.) — the body is dead text. Amend `planner.py` to read SKILL.md body and concatenate it into the LLM system prompt. One-line fix.

Track C's tasks.md MUST include a verification task ("read planner.py to determine which state applies") and a conditional implementation task.

---

## D4 — Test invariants

`tests/unit/test_planner_aesthetic_directive.py` MUST assert these invariants on a 10-page planner-generated golden corpus:

| Invariant | Source clause |
|---|---|
| For each page: no two adjacent sections share the same `bg` value. | "Alternate background colours" |
| For each page: exactly one section has `bg == "ink"`. | "Exactly one ink-background section per page" |
| For each page: the first section's component type is one of `{hero_dark, hero_photo}`. | "Open with a hero variant" |
| For each page: the last section's component type is `cta_banner`. | "Close with a CTA banner" |
| Across the 10-page corpus: at least 30% use `hero_photo`, at least 30% use `hero_dark`. | "Vary the hero choice" |
| Across the 10-page corpus: no single new component (Testimonial Carousel, Pricing Table, FAQ Accordion, Logo Cloud, Callout Box) appears more than 1.5× per page on average. | "Don't over-use" |

Generation is mock-friendly: the test may stub the LLM call with a recorded response set (cassette) so the corpus is deterministic across CI runs.

---

## D5 — Backward compatibility

The directive is *prompt copy*, not a schema change. Existing checkpointed plans rendered against the new directive are unaffected (rendering doesn't re-invoke the planner). Old plans iterated against a new template version go through the existing iteration UX (specced in 024).

---

## D6 — Brand-fidelity guardrail

The directive MUST NOT introduce any clause that conflicts with the existing brand checklist. Before merge, a reviewer (designated by team-of-record) confirms the directive is consistent with `skills/html-*/references/brand-checklist.md`. Any conflict is resolved in favour of the brand checklist.
