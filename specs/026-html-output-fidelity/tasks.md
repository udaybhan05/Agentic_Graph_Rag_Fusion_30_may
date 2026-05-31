# Tasks: HTML Skills Output Fidelity & Enrichment

**Feature**: 026-html-output-fidelity
**Branch (LRA spec side)**: `026-html-output-fidelity`
**Branches (thinky-actions implementation side)**: `feat/html-output-fidelity-pr1` (Tracks A+B), `feat/html-output-fidelity-pr2` (Track C), `feat/html-output-fidelity-pr3` (Track D), `feat/html-output-fidelity-pr4` (Track E)
**Repo for all implementation tasks**: `/Users/anmoljaiswal_m4pro/Documents/azure_repos/thinky-actions/`

> **Read order**: spec.md → plan.md → research.md → data-model.md → contracts/*.md → this file. The first PR (Phase 1 + 2 + 3) ships Tracks A+B together — that single PR is the answer to Phillip's "two HTML formats won't work" complaint.

---

## Phase 1 — Setup

- [X] T001 Verify `assets/presentation.js` exists and is unchanged at `skills/html-presentation/assets/presentation.js` (308 LOC sentinel; the file is inlined verbatim by the renderer in Track A)
- [X] T002 Verify `assets/brand.js` exists and is unchanged at `skills/html-landing-pages/assets/brand.js` (142 LOC sentinel)
- [X] T003 Bump `template_library_version` minor in `src/thinky_actions/core/config.py` (e.g. `1.x.y` → `1.(x+1).0`); existing iteration UX already handles a minor bump cleanly per spec 024
- [X] T004 [P] Create branch `feat/html-output-fidelity-pr1` off `main` in the thinky-actions repo and confirm `make test` is green before any code change (baseline)

---

## Phase 2 — Foundational (blocks everything else; ships in PR-1 alongside Tracks A+B)

> The contrast linter is foundational because Track B uses it as a gate, Track D uses it to verify motion didn't break contrast, Track E uses it on every new component. Build it FIRST so the rest of PR-1 has a working linter to lean on.

- [X] T005 Create `tools/lint_brand_contrast.py` implementing the contract in `contracts/brand-contrast.md` (L1-L10): pure-Python CSS parser + WCAG 2.1 contrast computation + `--css PATH...` / `--strict` / `--report PATH` CLI; sort failures by `(stylesheet, line)`; no subprocess
- [X] T006 Create `tools/contrast_allowlist.toml` (empty allowlist; placeholder TOML schema with `[[allow]]` sections; commit empty file with header comment naming the design-review approval requirement for additions)
- [X] T007 Add `make lint-contrast` target in `Makefile` invoking `uv run python tools/lint_brand_contrast.py --css skills/html-presentation/assets/presentation.css --css skills/html-landing-pages/assets/brand.css`
- [X] T008 [P] Create `tests/unit/test_brand_contrast_linter.py::test_zero_failures_on_current_stylesheets` — drives the linter over both production stylesheets. **C6: dual role** — initially marked `@pytest.mark.xfail(reason="passes after T031 retokens land in Track B", strict=True)`; T031 flips it from xfail to expected-pass. Without `strict=True` the test could silently degrade if the underlying fix never lands; with it, an unexpectedly-passing xfail is itself a failure
- [X] T009 [P] Create `tests/unit/test_brand_contrast_linter.py::test_detects_lime_on_white_failure` — fixture stylesheet (`tests/fixtures/contrast/bad_lime.css`) with `.fake-bad { color: var(--em-lime); }` inside `.em-section--white`; assert linter reports a failure with ratio ~1.6
- [X] T010 [P] Create `tests/unit/test_brand_contrast_linter.py::test_alpha_blending_correctness` — fixture (`tests/fixtures/contrast/alpha.css`) with `rgba(255,255,255,0.7)` on `--em-ink` background; assert linter alpha-composites correctly before measuring (expected ratio differs from raw `#FFFFFF` on `#383D38`)
- [X] T011 [P] Create `tests/unit/test_brand_contrast_linter.py::test_allowlist_silences_pair` — fixture intentionally below threshold; matching entry in a temp allowlist file; assert exit 0 with allowlist warnings reported (not failures)
- [X] T012 [P] Create the fixture directories and populate per the spec's 5-per-skill golden-set requirement (SC-001 / SC-002). **Path convention** (closes C5 path drift):
  - `tests/fixtures/golden_plans/` — input JSON plans the renderer consumes.
  - `tests/fixtures/golden_html/` — rendered HTML snapshots used by integration / contrast / brand-validator tests.
  Populate `golden_plans/` with **10 plan JSON files**: 5 for presentation (`presentation_full.json`, `presentation_minimal.json`, `presentation_kpi_heavy.json`, `presentation_quote_heavy.json`, `presentation_embedded.json` with `enable_nav=False`) and 5 for landing pages (`landing_full.json`, `landing_minimal.json`, `landing_with_tabs.json`, `landing_with_breaker.json`, `landing_with_chart.json`). Each plan must validate cleanly through Pydantic. Plans don't need to use new components yet — those fixtures arrive in Track E (T104, T105)
- [X] T013 Extend `tests/smoke/test_renderer_byte_identical.py` to support a parameterised `comprehensive_plan` fixture (loaded from `tests/fixtures/golden_plans/comprehensive_landing.json` and `tests/fixtures/golden_plans/comprehensive_presentation.json`) that Tracks D and E can hook into without restructuring; for now the harness covers the existing component set with 100 trials

---

## Phase 3 — Tracks A + B (PR-1) — User Stories US1 (P1) + US2 (P1)

**Story goal**: Restore the navigation chrome / PDF export / Tabs keyboard nav that the renderer cutover silently dropped, AND fix the four WCAG-AA contrast offenders. Together this is the answer to Phillip's "two HTML formats won't work — too far away from the original" complaint.

**Independent test criteria**: Generate a presentation HTML and a landing page HTML; the presentation has functional nav dots / prev-next / counter / PDF export / iframe detection / keyboard nav; the landing page's Tabs component responds to mouse + arrow keys; running `make lint-contrast` on the two production stylesheets exits 0; the brand validator continues passing.

### Track A — Regression fix (renderer + JS bundle + nav chrome)

- [X] T014 [US1] Add `_read_brand_js()` helper to `src/thinky_actions/skills/html_presentation/renderer.py` mirroring `_read_brand_css()` exactly (raises `RenderError` if `assets/presentation.js` is missing — same hard-fail contract as CSS)
- [X] T015 [US1] Update the outer doc template in `src/thinky_actions/skills/html_presentation/renderer.py` to (a) emit the navigation DOM block (`<div id="navDots">`, `<div class="nav-arrows">` with `<button id="prevBtn">` + `<button id="nextBtn">`, `<div id="slideCounter">`, `<button class="pdf-export-btn" id="pdfExportBtn" onclick="exportPDF()">`) inside `<body>` after the section container, gated on `{% if enable_nav %}`; (b) inline `<script>{{ brand_js }}</script>` after the nav block. Pass `brand_js=Markup(brand_js)` in the render context
- [X] T016 [US1] Add `enable_nav: bool = Field(default=True, description="...")` field to `PresentationPlan` in `src/thinky_actions/skills/html_presentation/plan.py`. Existing checkpointed plans without the field default to True (regression-fix behaviour)
- [X] T017 [US1] Add `_read_brand_js()` helper to `src/thinky_actions/skills/html_landing_pages/renderer.py` mirroring its `_read_brand_css()` (try `landing-page.js` then `brand.js` for parity with the css naming fallback already present)
- [X] T018 [US1] Update the outer doc template in `src/thinky_actions/skills/html_landing_pages/renderer.py` to inline `<script>{{ brand_js }}</script>` after the body's section loop. Pass `brand_js=Markup(brand_js)` in the render context
- [X] T019 [US1] Add the three Phoenix span attributes specced in `data-model.md §9` to both renderers' `render()` end-of-function emission: `renderer.html.has_nav_chrome` (presentation only), `renderer.html.has_brand_js`, `renderer.html.section_animation_count` (=0 for now; Track D wires the increment). Use the existing `add_node_attributes()` / `capture_current_span()` helpers
- [X] T020 [P] [US1] Create `tests/unit/test_html_presentation_renderer.py::test_renders_nav_chrome` — render a fixture from `tests/fixtures/golden_plans/presentation_full.json`; assert rendered HTML string contains `<div id="navDots">`, `<button id="prevBtn">`, `<button id="nextBtn">`, `<div id="slideCounter">`, `<button class="pdf-export-btn"`
- [X] T021 [P] [US1] Create `tests/unit/test_html_presentation_renderer.py::test_inlines_brand_js` — render a fixture; assert rendered HTML contains all five JS markers from `contracts/renderer-output.md §C3`: `function detectEmbed(`, `IntersectionObserver`, `function exportPDF(`, `'html2canvas'`, `'jspdf'`
- [X] T022 [P] [US1] Create `tests/unit/test_html_presentation_renderer.py::test_enable_nav_false_omits_chrome` — render with `PresentationPlan(enable_nav=False, ...)`; assert rendered HTML omits the nav DOM but still inlines the JS bundle (chrome opt-out, JS opt-in by design — JS contains `exportPDF()` etc that are no-ops without the buttons but the bundle stays inert)
- [X] T023 [P] [US1] Create `tests/unit/test_html_landing_pages_renderer.py::test_inlines_brand_js` — render a fixture; assert rendered HTML contains a `<script>` block with brand-JS markers from `contracts/renderer-output.md §C3`: `'em-tab'`, `'em-header'`
- [X] T024 [P] [US1] Create `tests/unit/test_html_landing_pages_renderer.py::test_tabs_component_keyboard_nav_reachable` — fixture plan with a Tabs section; render; assert rendered HTML contains both the tab strip DOM (`class="em-tabs"` etc.) AND the brand-JS bundle (the script wiring keyboard nav)
- [X] T025 [US1] Create `tests/integration/test_html_skills_render_end_to_end.py::test_pdf_export_button_clickable` — render `presentation_full.json`; parse with BeautifulSoup; locate the PDF-export button; assert `onclick="exportPDF()"` and `aria-label="Export presentation as PDF"`. No headless browser; structural assertion only

### Track B — Contrast retoken (4 selectors)

- [X] T026 [US2] Retoken `.em-breaker__num` in `skills/html-landing-pages/assets/brand.css` from `color: var(--em-lime)` → `color: var(--em-ink)`; preserve lime identity by adding `border-top: 4px solid var(--em-lime)` accent line above the number on light-bg breakers
- [X] T027 [US2] Retoken `.em-breaker__tag` in `skills/html-landing-pages/assets/brand.css` from `color: var(--em-lime)` italic → `color: var(--em-ink)` italic on white/cream/wash; keep `.em-breaker--ink .em-breaker__tag { color: var(--em-lime); }` intact (9.7:1 still passes there)
- [X] T028 [US2] Retoken `.em-header__nav a[aria-current="true"]` in `skills/html-landing-pages/assets/brand.css` from `color: var(--em-lime)` → `color: var(--em-ink)` with `font-weight: 500` and `border-bottom: 2px solid var(--em-lime)` to retain the active-state identity
- [X] T029 [US2] Retoken `.em-quote__author` in `skills/html-presentation/assets/presentation.css` from lime italic → `color: var(--em-ink)` italic; add `::before { content: '"'; color: var(--em-lime); }` on the parent `.em-quote` for the lime quote-mark accent
- [X] T030 [US2] Audit both stylesheets for any *other* `color: var(--em-lime)` rules nested under `.em-section--white`, `.em-section--cream`, or `.em-section--wash`; retoken any further offender to `var(--em-ink)` with lime preserved as a non-text accent. Use `grep -nE "color:\s*var\(--em-lime\)"` over both .css files as the starting list, then cross-check with the cascade resolver
- [X] T031 [P] [US2] Update `tests/unit/test_brand_contrast_linter.py::test_zero_failures_on_current_stylesheets` (T008) to now PASS — the four offenders are retokenned. Also asserts JSON report `failures: []` when invoked with `--report`
- [X] T032 [P] [US2] Create `tests/unit/test_html_landing_pages_renderer.py::test_breaker_num_uses_ink` — fixture plan with a Breaker section; render; assert rendered output (or the inlined CSS rule for `.em-breaker__num`) resolves to `var(--em-ink)`, not `var(--em-lime)`
- [X] T033 [US2] Create `tests/integration/test_html_skills_render_end_to_end.py::test_brand_validator_passes_post_retoken` — render `landing_full.json`; invoke the existing brand validator (via `tools.py` `_resolve_binary("node")` + `brand_engine.validate`); assert exit code 0 and zero rule failures

### PR-1 acceptance gate

- [X] T034 Run `make test` (full unit suite) — all green
- [X] T035 Run `make test-smoke` — 100/100 byte-identical determinism
- [X] T036 Run `make lint-contrast` — exit 0, zero failures
- [ ] T037 Run `make brand-validate FIXTURE=tests/fixtures/golden_html/landing_full.html` — exit 0
- [ ] T038 Open PR-1: title `feat(html-skills): restore nav chrome + JS bundle + WCAG contrast retoken (spec 026 Tracks A+B)`. Body lists US1 + US2 acceptance scenarios as a checklist; deploy plan: dev cluster smoke, then UAT with marketing head on 3 generated pages

---

## Phase 4 — Track C (PR-2) — User Story US5 (P3): Planner aesthetic-direction

**Story goal**: Add an `<aesthetic_directive>` block to both `SKILL.md` files (and verify the planner's prompt path actually loads SKILL.md body under renderer mode). The directive pushes the LLM toward variety + page-architecture rhythm even without the new components from Track E.

**Independent test criteria**: Both SKILL.md files contain a `## Aesthetic directive` section with all five required clauses (per `contracts/planner-aesthetic-directive.md §D2`); a 10-page planner-generated golden corpus has no two adjacent same-bg sections, exactly one ink section per page, hero+CTA bookends, and at least 30% each of `hero_photo` / `hero_dark`.

- [ ] T039 [US5] Read `src/thinky_actions/skills/planning/planner.py` to determine which of the two states from `contracts/planner-aesthetic-directive.md §D3` applies: (a) SKILL.md body already loaded into the LLM system prompt — directive lands automatically; (b) only frontmatter is loaded — the body is dead text. If (b), capture the exact location to amend (likely `_build_system_prompt()` or wherever `SkillDescriptor` body content is concatenated)
- [ ] T040 [US5] (CONDITIONAL — only if T039 finds state b) Amend `src/thinky_actions/skills/planning/planner.py` to read SKILL.md body and concatenate it into the LLM system prompt. One-line change typically; preserve any existing SKILL.md frontmatter parsing
- [ ] T041 [US5] Add the `## Aesthetic directive` block to `skills/html-presentation/SKILL.md` ABOVE the component-list section. Block contains the 5 verbatim clauses from `contracts/planner-aesthetic-directive.md §D2`: alternate background colours; exactly one ink-background section per page; open with hero, close with CTA banner; vary hero choice by inferred page tone; (forward-reference clause for Track E new-component caps — acceptable to ship now and amend in Track E)
- [ ] T042 [P] [US5] Add the same `## Aesthetic directive` block to `skills/html-landing-pages/SKILL.md` (parallel to T041 — different file, same directive structure)
- [ ] T043 [P] [US5] Create `tests/unit/test_planner_aesthetic_directive.py::test_skill_md_contains_directive_block` — read both SKILL.md files; assert each contains the literal heading `## Aesthetic directive` AND the five required clause sentinels (key phrases, not full verbatim — quote search by `Alternate background`, `exactly one ink-background`, `Open with a hero`, `Vary the hero`, `over-use`)
- [ ] T044 [US5] Create `tests/unit/test_planner_aesthetic_directive.py::test_planner_loads_skill_md_body_into_prompt` — stub the LLM call (mock `litellm` / Instructor); invoke `planner.plan(skill_id='html-landing-pages', request='build a SaaS marketing page', context={...})`; capture the system prompt argument; assert it contains key phrases from the SKILL.md aesthetic-directive block
- [ ] T045 [US5] Create the LLM cassette: `scripts/regenerate_planner_cassette.py --pages 10 --skill html-landing-pages --output tests/fixtures/cassettes/landing_corpus_v1.yaml`. Each canned brief is a one-line scenario (e.g. "build a SaaS marketing page about API observability", "build a hiring page for a Series B startup", etc.). Run once with a real LLM call; review for variety; commit the resulting cassette
- [ ] T046 [P] [US5] Create `tests/unit/test_planner_aesthetic_directive.py::test_corpus_no_adjacent_same_bg` — load cassette from T045; replay 10 plans; for each plan, assert no two consecutive sections in the plan have the same `bg` value
- [ ] T047 [P] [US5] Create `tests/unit/test_planner_aesthetic_directive.py::test_corpus_exactly_one_ink_section` — same cassette; assert each plan has exactly one section with `bg == "ink"`
- [ ] T048 [P] [US5] Create `tests/unit/test_planner_aesthetic_directive.py::test_corpus_hero_cta_bookends` — same cassette; assert first section component_type is `hero_photo` or `hero_dark`, last section component_type is `cta_banner`
- [ ] T049 [P] [US5] Create `tests/unit/test_planner_aesthetic_directive.py::test_corpus_hero_variety` — same cassette; count `hero_photo` and `hero_dark` occurrences; assert each appears in at least 30% of the corpus (3 of 10)

### PR-2 acceptance gate

- [ ] T050 Run `make test` — all green (the new directive tests pass)
- [ ] T051 Run `make lint-contrast` and `make test-smoke` — no regression vs PR-1 baseline
- [ ] T052 Open PR-2: title `feat(skills): aesthetic-directive prompt for html-presentation + html-landing-pages (spec 026 Track C)`

---

## Phase 5 — Track D (PR-3) — User Story US3 (P2): Brand-safe motion

**Story goal**: Page-load staggered fade-up reveals + hover surprises on cards/CTAs, all gated by `prefers-reduced-motion: reduce` and (for hover) `(hover: hover)`. Brand validator stays green (motion uses opacity + translate only — not gradients, glows, shadows, 3D).

**Independent test criteria**: Every rendered file contains `@keyframes em-fade-up`, every section has `style="--em-section-index: N"` injected, the rendered CSS contains a `@media (prefers-reduced-motion: reduce)` reset block, hover transitions are wrapped in `@media (hover: hover)`, brand validator passes, 100-trial determinism passes.

- [ ] T053 [US3] Add to `skills/html-presentation/assets/presentation.css`:
  - new token `--em-stagger: 80ms;` in `:root`
  - `@keyframes em-fade-up { from { opacity: 0; transform: translateY(16px); } to { opacity: 1; transform: translateY(0); } }`
  - `.em-section { animation: em-fade-up 600ms ease-out backwards; animation-delay: calc(var(--em-stagger) * var(--em-section-index, 0)); }`
  - `.em-card::before { content: ''; position: absolute; top: 0; left: 0; right: 0; height: 4px; background: var(--em-lime); transform: scaleX(0); transform-origin: left center; transition: transform 240ms ease-out; }` and `.em-card { position: relative; overflow: hidden; }`
  - `.em-btn { position: relative; }` + eyebrow underline reveal pattern (lime border-bottom on hover)
  - `@media (hover: hover) { .em-card:hover::before { transform: scaleX(1); } /* + button hover */ }`
  - `@media (prefers-reduced-motion: reduce) { .em-section, .em-card::before, .em-btn { animation: none; transition: none; } }`
- [ ] T054 [US3] Mirror T053 in `skills/html-landing-pages/assets/brand.css` (same tokens, same keyframe, same hover/reduced-motion gates). Reuse the exact selector list so the gate's reset block is symmetric across both stylesheets
- [ ] T055 [US3] Update `src/thinky_actions/skills/html_presentation/renderer.py` `_render_section()` (or the outer-template loop) to inject `style="--em-section-index: {{ loop.index0 }}"` on each `<section>` element. Use `loop.index0` from Jinja so the first section gets `0`, second gets `1`, etc. Update the corresponding outer template block accordingly
- [ ] T056 [US3] Same change in `src/thinky_actions/skills/html_landing_pages/renderer.py` — inject `style="--em-section-index: N"` per section
- [ ] T057 [US3] Update the renderer's Phoenix span attribute `renderer.html.section_animation_count` (placeholder added in T019) to count `--em-section-index:` substrings in the rendered output. Confirm ≥ 0 always; tests in T060 verify the count matches section count
- [ ] T058 [P] [US3] Create `tests/unit/test_html_presentation_renderer.py::test_contains_em_fade_up_keyframe` — render fixture; assert rendered HTML contains `@keyframes em-fade-up` and the keyframe body's signature properties (`opacity: 0`, `transform: translateY(16px)`)
- [ ] T059 [P] [US3] Create `tests/unit/test_html_presentation_renderer.py::test_contains_prefers_reduced_motion_block` — assert rendered HTML contains `@media (prefers-reduced-motion: reduce)` AND that the block resets `animation` and `transition` on `.em-section`, `.em-card::before`, `.em-btn`
- [ ] T060 [P] [US3] Create `tests/unit/test_html_presentation_renderer.py::test_each_section_has_em_section_index` — render fixture with N sections; for each `<section>` element assert `style="--em-section-index: K"` with K matching its 0-based index
- [ ] T061 [P] [US3] Create `tests/unit/test_html_landing_pages_renderer.py::test_motion_primitives_present` — render fixture; assert `@keyframes em-fade-up`, `--em-stagger`, `@media (prefers-reduced-motion: reduce)` all present in the inlined CSS
- [ ] T062 [P] [US3] Create `tests/unit/test_html_landing_pages_renderer.py::test_hover_in_hover_media_query` — assert hover transitions on `.em-card:hover` and `.em-btn:hover` are wrapped inside `@media (hover: hover)` so they don't latch on touch devices
- [ ] T063 [US3] Create `tests/integration/test_html_skills_render_end_to_end.py::test_brand_validator_passes_post_motion` — render fixture with motion primitives; brand validator exits 0 (motion uses opacity/translate only — no forbidden patterns)
- [ ] T064 [US3] Create `tests/smoke/test_renderer_byte_identical.py::test_motion_does_not_break_determinism` — extend the comprehensive smoke; 100 trials of identical input post Track D produce byte-identical output (confirms that section-index injection is deterministic, no time-varying inputs)

### PR-3 acceptance gate

- [ ] T065 Run `make test` — all green
- [ ] T066 Run `make test-smoke` — 100/100 byte-identical
- [ ] T067 Run `make lint-contrast` — exit 0 (motion didn't break contrast)
- [ ] T068 Run `make brand-validate` on a fixture rendered post-motion — exit 0
- [ ] T069 Eyeball the rendered fixture in browser (default + reduced-motion mode toggled in browser devtools); both look correct
- [ ] T070 Open PR-3: title `feat(html-skills): brand-safe page-load motion + hover surprises (spec 026 Track D)`

---

## Phase 6 — Track E (PR-4) — User Story US4 (P2): 5 new typed components

**Story goal**: Expand `html-landing-pages` typed-component vocabulary by 5 (TestimonialCarousel, PricingTable, FaqAccordion, LogoCloud, CalloutBox) and add a vertical-orientation Timeline variant. Each component is brand-faithful, contrast-clean, prefers-reduced-motion gated.

**Independent test criteria**: Each of 5 new components passes plan-shape unit tests, render unit tests, contrast-linter pass, brand-validator pass, and a determinism smoke that includes the new component types. The vertical Timeline backward-compats existing horizontal plans (default = horizontal).

### Foundational — schema + dispatch

- [ ] T071 [US4] Extend `src/thinky_actions/skills/html_landing_pages/plan.py` `ComponentType` enum with 5 new entries: `TESTIMONIAL_CAROUSEL = "testimonial_carousel"`, `PRICING_TABLE = "pricing_table"`, `FAQ_ACCORDION = "faq_accordion"`, `LOGO_CLOUD = "logo_cloud"`, `CALLOUT_BOX = "callout_box"`. Existing values' string ordinals MUST not shift — append only
- [ ] T072 [US4] Extend `TimelineProps` in `src/thinky_actions/skills/html_landing_pages/plan.py` with `orientation: Literal["horizontal", "vertical"] = Field(default="horizontal", description="...")`. Backward compat: existing checkpointed plans default to horizontal
- [ ] T073 [US4] Update `ComponentProps` discriminated union in `src/thinky_actions/skills/html_landing_pages/plan.py` to include the 5 new prop classes (added in T074-T078). Pydantic v2 picks the matching model at parse time by `type` enum value

### TestimonialCarousel

- [ ] T074 [US4] Add `TestimonialQuote` (BaseModel) and `TestimonialCarouselProps` (BaseModel) to `src/thinky_actions/skills/html_landing_pages/plan.py` per `data-model.md §4.1`. Field constraints: `quotes` 1-5 items; quote `body` 20-320 chars; `author`/`role`/`org` length caps; `auto_rotate_ms` 4000-12000
- [ ] T075 [US4] Create `src/thinky_actions/skills/html_landing_pages/templates/components/testimonial_carousel.html.j2`. Layout: 3-card slider in lime-active-dot style; sharp corners; flat fills; eyebrow + quote-block typography. Use `_chrome.html.j2` extends pattern (eyebrow + h2)
- [ ] T076 [US4] Add `ComponentType.TESTIMONIAL_CAROUSEL → "testimonial_carousel.html.j2"` to the `_TEMPLATE_NAMES` dict in `src/thinky_actions/skills/html_landing_pages/components.py`
- [ ] T077 [US4] Add CSS for `.em-carousel`, `.em-carousel__viewport`, `.em-carousel__slide`, `.em-carousel__dots`, `.em-carousel__dot[aria-current="true"]` (lime), and the `@keyframes em-carousel-rotate` auto-rotation in `skills/html-landing-pages/assets/brand.css` (~60 LOC); include `@media (prefers-reduced-motion: reduce) { .em-carousel { animation: none; } }`
- [ ] T078 [P] [US4] Create `tests/unit/test_testimonial_carousel.py` covering plan-shape edge cases per the test list in the speckit-tasks input: `test_plan_shape_caps_quotes` (6 quotes raises), `test_plan_shape_min_quote_length` (<20 chars raises), `test_renders_lime_active_dot`, `test_auto_rotate_disables_under_reduced_motion`

### PricingTable

- [ ] T079 [US4] Add `PricingTier` and `PricingTableProps` to `src/thinky_actions/skills/html_landing_pages/plan.py` per `data-model.md §4.2`. Add `model_validator(mode="after")` to PricingTableProps enforcing at-most-one `is_featured=True` tier
- [ ] T080 [US4] Create `src/thinky_actions/skills/html_landing_pages/templates/components/pricing_table.html.j2`. Layout: 2-4 column responsive table; featured tier has lime top-accent line; sharp corners
- [ ] T081 [US4] Add `ComponentType.PRICING_TABLE → "pricing_table.html.j2"` to `_TEMPLATE_NAMES` in `components.py`
- [ ] T082 [US4] Add CSS for `.em-pricing-table`, `.em-pricing-tier`, `.em-pricing-tier--featured` (lime top accent), `.em-pricing-tier__features`, `.em-pricing-tier__cta` (~70 LOC) in `skills/html-landing-pages/assets/brand.css`; row-bg-tint on cell hover wrapped in `@media (hover: hover)`
- [ ] T083 [P] [US4] Create `tests/unit/test_pricing_table.py`: `test_at_most_one_featured_tier`, `test_features_min_max` (2 or 8 raises; 3-7 valid), `test_renders_featured_lime_accent`

### FaqAccordion

- [ ] T084 [US4] Add `FaqItem` and `FaqAccordionProps` to `src/thinky_actions/skills/html_landing_pages/plan.py` per `data-model.md §4.3`. Field constraints: `items` 3-12; question 5-200 chars; answer 10-800 chars; `single_open: bool = True`
- [ ] T085 [US4] Create `src/thinky_actions/skills/html_landing_pages/templates/components/faq_accordion.html.j2` using native `<details>` + `<summary>` (accessibility). When `p.single_open`, add `data-faq-group` attribute on the wrapper `<div>` so brand.js can wire single-open mode
- [ ] T086 [US4] Add `ComponentType.FAQ_ACCORDION → "faq_accordion.html.j2"` to `_TEMPLATE_NAMES`
- [ ] T087 [US4] Extend `skills/html-landing-pages/assets/brand.js` with ~15 LOC: listener on `details[data-faq-group] details` for `toggle` events; when one opens, close siblings. Document in inline comment
- [ ] T088 [US4] Add CSS for `.em-faq`, `.em-faq__item`, `summary` (cursor + Safari `::-webkit-details-marker { display: none }` + Firefox `list-style: none`) (~50 LOC) in `brand.css`
- [ ] T089 [P] [US4] Create `tests/unit/test_faq_accordion.py`: `test_uses_native_details_summary` (rendered output contains `<details>` and `<summary>`), `test_single_open_via_brand_js` (when `single_open=True`, the rendered HTML's `<details>` wrapper has `data-faq-group`)

### LogoCloud

- [ ] T090 [US4] Add `LogoEntry` and `LogoCloudProps` to `src/thinky_actions/skills/html_landing_pages/plan.py` per `data-model.md §4.4`. Add `model_validator(mode="after")` to LogoEntry enforcing exactly-one of `image_url` / `image_path`. Required: `alt_text` 1-80 chars
- [ ] T091 [US4] Create `src/thinky_actions/skills/html_landing_pages/templates/components/logo_cloud.html.j2`. Grid layout 4-12 logos; sharp corners; `loading="lazy"` on `<img>` for performance
- [ ] T092 [US4] Add `ComponentType.LOGO_CLOUD → "logo_cloud.html.j2"` to `_TEMPLATE_NAMES`
- [ ] T093 [US4] Add CSS for `.em-logo-cloud`, `.em-logo-cloud__item img` (`filter: grayscale(1)` resting; `@media (hover: hover) { .em-logo-cloud__item:hover img { filter: grayscale(0); } }` for full-colour-on-hover) (~50 LOC) in `brand.css`
- [ ] T094 [P] [US4] Create `tests/unit/test_logo_cloud.py`: `test_alt_text_required` (missing alt_text raises), `test_exactly_one_image_source` (both image_url and image_path raises; neither raises)

### CalloutBox

- [ ] T095 [US4] Add `CalloutBoxProps` to `src/thinky_actions/skills/html_landing_pages/plan.py` per `data-model.md §4.5`. Field constraints: `kind: Literal["info","caution","disclaimer"]`; headline 1-120 chars; body 10-600 chars
- [ ] T096 [US4] Create `src/thinky_actions/skills/html_landing_pages/templates/components/callout_box.html.j2`. Renders kind-specific accent border-left color (`info → --em-lime`, `caution → --em-coral`, `disclaimer → --em-mute`)
- [ ] T097 [US4] Add `ComponentType.CALLOUT_BOX → "callout_box.html.j2"` to `_TEMPLATE_NAMES`
- [ ] T098 [US4] Add CSS for `.em-callout`, `.em-callout--info { border-left: 4px solid var(--em-lime); }`, `.em-callout--caution { border-left: 4px solid var(--em-coral); }`, `.em-callout--disclaimer { border-left: 4px solid var(--em-mute); }` (~50 LOC) in `brand.css`. Sharp corners; flat fills
- [ ] T099 [P] [US4] Create `tests/unit/test_callout_box.py`: `test_kind_enum_validation` (`kind="warning"` raises), `test_renders_kind_specific_accent` (each of the 3 kinds renders the expected border-color)

### Vertical Timeline variant

- [ ] T100 [US4] Update `src/thinky_actions/skills/html_landing_pages/templates/components/timeline.html.j2` to branch on `p.orientation`: when `vertical`, add `em-timeline--vertical` class to the outer `<div>` instead of the default horizontal layout class. Both layouts share the same phase-card markup
- [ ] T101 [US4] Add CSS for `.em-timeline--vertical` (~30 LOC) in `skills/html-landing-pages/assets/brand.css`: stacks phases top-to-bottom with `border-left: 3px solid var(--em-lime)` connector + lime numbered bullets
- [ ] T102 [P] [US4] Create `tests/unit/test_timeline.py`: `test_orientation_default_horizontal` (plan without `orientation` resolves to horizontal — backward compat), `test_vertical_orientation_renders_stacked` (`orientation="vertical"` adds the `em-timeline--vertical` class)

### Cross-component validation

- [ ] T103 [US4] Extend `tests/unit/test_brand_contrast_linter.py` with `test_all_new_components_pass` — drives the contrast linter over the post-Track-E `brand.css`; assert 0 failures (every new-component selector + bg pairing is WCAG AA clean)
- [ ] T104 [US4] Create `tests/integration/test_html_skills_render_end_to_end.py::test_brand_validator_passes_with_new_components` — render a fixture page using one of each new component (`tests/fixtures/golden_plans/landing_with_all_new_components.json`); brand validator exits 0
- [ ] T105 [US4] Build the comprehensive landing-pages determinism fixture at `tests/fixtures/golden_plans/comprehensive_landing.json` covering **all 22 components** — 17 existing types (sticky_header, hero_photo, hero_dark, section_header, card_grid, kpi_strip, breaker, timeline-horizontal, timeline-vertical, statement, tabs, data_table, chart_block, cta_banner, footer, icon_tile_grid, feature_list) PLUS the 5 new ones (testimonial_carousel, pricing_table, faq_accordion, logo_cloud, callout_box). Then build `tests/fixtures/golden_plans/comprehensive_presentation.json` covering all 13 presentation components with `enable_nav=True`. Extend `tests/smoke/test_renderer_byte_identical.py::test_full_plan_with_new_components_deterministic` to run 100 trials per fixture (200 total renders) — closes FR-021's "every existing AND every new component type" requirement; failure prints the byte offset of the first divergence
- [ ] T106 [US4] Update the SKILL.md aesthetic-directive Track-E forward-reference clause from T041/T042 to its final form: "Use the new typed components (Testimonial Carousel, Pricing Table, FAQ Accordion, Logo Cloud, Callout Box) where they fit; at most one Testimonial Carousel and one Pricing Table per page"
- [ ] T107 [US4] Add a 10-page generated golden corpus regression: `scripts/regenerate_planner_cassette.py --pages 10 --skill html-landing-pages --output tests/fixtures/cassettes/landing_corpus_v2.yaml` (post-Track-E; uses real LLM call once). Then add `tests/unit/test_planner_aesthetic_directive.py::test_corpus_v2_no_over_use_of_new_components` — assert no single new component appears more than 1.5× per page on average across the corpus

### PR-4 acceptance gate

- [ ] T108 Run `make test` — all green (~30+ new tests across the 5 components)
- [ ] T109 Run `make test-smoke` — 100/100 byte-identical with new-component fixture
- [ ] T110 Run `make lint-contrast` — exit 0
- [ ] T111 Run `make brand-validate` on a fixture using one of each new component — exit 0
- [ ] T112 Open PR-4: title `feat(html-landing-pages): 5 new typed components + vertical Timeline (spec 026 Track E)`

### Coverage closures (C2, C3 from analyze)

- [ ] T119 [US4] **C2 — 10-page golden corpus + brand-validator gate (closes SC-006).** Create `tests/fixtures/golden_html/ten_page_corpus/` with 10 rendered HTML files generated from 10 distinct landing-page plans (under `tests/fixtures/golden_plans/ten_page_corpus/*.json`). Across the 10 plans, **every** typed component (all 22) MUST appear in at least one plan. Add `tests/integration/test_html_skills_render_end_to_end.py::test_brand_validator_passes_on_ten_page_corpus` that runs the brand validator on each rendered file and asserts 0 failures aggregate (matches SC-006's "10-page golden corpus that includes every typed component"). Use the cassette mechanism from T045/T107 to make plan generation deterministic
- [ ] T120 [US4] **C3 — Component-diversity invariant (closes SC-007).** Add `tests/unit/test_planner_aesthetic_directive.py::test_corpus_diverse_component_use` driven by the v2 cassette (T107). For the 10-page corpus, count unique component types per page; assert the average is ≥ 6. Pair with the existing `test_corpus_v2_no_over_use_of_new_components` (T107) — together they pin both diversity (≥6 distinct) and balance (≤1.5× per new-component on average)

---

## Phase 7 — Polish & Cross-Cutting

- [ ] T113 [P] Update `thinky-actions/CLAUDE.md` (or equivalent agent-context file) with: (a) renderer-output contract pointer (`specs/026-html-output-fidelity/contracts/renderer-output.md`), (b) contrast-linter pointer, (c) the 22-component catalog table for the planner reference. Defers to spec docs for full detail
- [ ] T114 [P] Add a CI job entry (`.github/workflows/*.yml` or `.ci/build.yaml`) to run `make lint-contrast` on every PR. Failure blocks merge
- [ ] T115 [P] Update `thinky-actions/Makefile` doc strings under each new target (`lint-contrast`, `render-fixture`) so `make help` shows them with one-line descriptions
- [ ] T116 [P] Add a span-attribute documentation note in `docs/observability/` (or equivalent) describing the three new Phoenix attributes (`renderer.html.has_nav_chrome`, `has_brand_js`, `section_animation_count`) — lets the observability team surface them in dashboards
- [ ] T117 Marketing-head UAT — generate 3 representative pages (one presentation, two landing pages including one with new components from Track E) and walk Phillip through them. Record explicit written approval ("matches Claude cowork output") as the SC-008 acceptance gate
- [ ] T118 K8s smoke after PR-1 deploys — render a presentation against the dev cluster's thinky-actions endpoint; verify nav chrome works in browser; verify Tabs keyboard nav on a landing-pages render; eyeball contrast on a Breaker-section render

---

## Dependencies summary

```
Phase 1 (Setup) ──────► Phase 2 (Foundational)
                                 │
                                 ▼
                       Phase 3 (Tracks A+B / PR-1) ──► PR-1 lands
                                                        │
                                            ┌───────────┼───────────┐
                                            ▼           ▼           ▼
                                       Phase 4       Phase 5      Phase 6
                                       (Track C)    (Track D)    (Track E)
                                       (PR-2)       (PR-3)       (PR-4)
                                            │           │           │
                                            └───────────┼───────────┘
                                                        ▼
                                                  Phase 7 (Polish)
```

**Track A and Track B share PR-1**: both target US1+US2 (the marketing-head first impression). They touch different files but the same CI pipeline; ship coupled.

**Tracks C, D, E ship as independent PRs after PR-1 lands**: any order works, but the suggested order is C → D → E (planner directive first because it's free polish; then motion because it's visual polish; then components because it's the largest schema change).

---

## Parallel execution opportunities

Tasks marked `[P]` are parallelisable within the same phase / track because they touch different files with no dependencies on incomplete tasks. Concrete examples:

- **Phase 2 contrast-linter test scaffolding (T008-T011)** — all four parallelisable; same module, different test functions.
- **Track A test creation (T020-T024)** — all five parallelisable; same module, different test functions.
- **Track B retokens (T026-T029)** — sequential within a single CSS file (`brand.css`) because they live close together; the retoken on `presentation.css` (T029) parallelises with the others.
- **Track E component implementations** — the 5 components are largely independent; T074/T079/T084/T090/T095 (plan models), T075/T080/T085/T091/T096 (templates), T077/T082/T088/T093/T098 (CSS) can all run in parallel within their respective slot. Dispatch entries (T076/T081/T086/T092/T097) all touch the same `_TEMPLATE_NAMES` dict in `components.py` and must run sequentially.
- **Phase 7 polish (T113-T116)** — all four parallelisable.

---

## Implementation strategy

**MVP scope**: PR-1 (Phase 1 + 2 + 3 / Tracks A+B). After PR-1 lands, Phillip's "two HTML formats won't work" complaint is resolved — every rendered file has functional nav chrome / PDF export / Tabs keyboard nav, and the four contrast offenders are fixed. Tracks C/D/E are compounding enrichments on top.

**Incremental delivery**:

| PR | What ships | Outcome |
|---|---|---|
| **PR-1** (Phase 3) | Tracks A + B | Marketing head approves "matches Claude cowork output" baseline |
| **PR-2** (Phase 4) | Track C | Pages feel less repetitive across briefs |
| **PR-3** (Phase 5) | Track D | Pages feel modern via brand-safe motion |
| **PR-4** (Phase 6) | Track E | Vocabulary expansion enables industry-standard layouts |

Each PR is independently revertable without leaving the codebase in a broken state. Each PR has its own acceptance gate (test suite + smoke + lint + brand-validate + UAT for PR-1).

**Priority labels vs PR ordering** (closes C7 from analyze): the spec assigns US3 = P2 (motion) and US5 = P3 (planner directive). The PR ordering in this plan inverts that: US5 ships first (PR-2) ahead of US3 (PR-3). This is intentional — US5 is essentially a copy edit and tightens the planner's output for *every* subsequent track, including the new components in PR-4. Shipping US5 cheaply and early compounds value with US3 and US4. The P-numbering in spec.md continues to reflect *user-impact priority* (motion is more visible than directive copy); the PR ordering reflects *delivery cost / leverage*. Both views are correct; the disconnect is intentional, not an oversight.

---

## Format validation

All 120 tasks above use the exact checklist format: `- [ ] TXXX [P]? [USy]? <description with absolute or repo-relative file path>`. Setup phase (T001-T004), Foundational phase (T005-T013), and Polish phase (T113-T118) have no `[USy]` label per the template rule. Phase 3-6 tasks all carry the matching `[US1]` / `[US2]` / `[US3]` / `[US4]` / `[US5]` label, including the two coverage closures T119 + T120 added to close analyze-found gaps C2 and C3. `[P]` markers applied only to genuinely parallelisable tasks.
