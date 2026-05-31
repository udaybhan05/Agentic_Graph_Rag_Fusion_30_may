# Implementation Plan: HTML Skills Output Fidelity & Enrichment

**Branch**: `026-html-output-fidelity` | **Date**: 2026-05-04 | **Spec**: [spec.md](./spec.md)
**Input**: Feature specification from `/specs/026-html-output-fidelity/spec.md`

## Summary

Two HTML skills (`html-presentation` and `html-landing-pages`) regressed when they were flipped to `mode: planner_renderer` (PRs 9de7679 / b8f263a): the renderer inlines brand CSS but never wires the brand JavaScript bundle, so navigation chrome (slide dots, prev/next, slide counter, PDF export, iframe/Teams detection on presentations; Tabs keyboard nav and sticky-header behaviour on landing pages) is silently absent from every artifact shipped after the cutover. Marketing-head feedback is "the two HTML formats won't work — too far away from the original Claude-cowork-style skills". Direct user observation also flagged WCAG-AA contrast failures on four lime-on-light selectors.

This plan delivers four sequenced PRs:

- **PR-1** (Tracks A + B): re-inline the brand JS bundle, restore the navigation DOM in the outer doc template, retoken four contrast offenders to pass WCAG-AA, ship a contrast-lint smoke test, and add regression assertions that pin nav DOM + script presence + PDF export.
- **PR-2** (Track C): tighten the planner's `<aesthetic_directive>` block in both `SKILL.md` files so the LLM produces more variety from the existing component catalog.
- **PR-3** (Track D): add brand-safe page-load motion (`em-fade-up` keyframe + per-section `animation-delay`) and hover surprises, all gated behind `prefers-reduced-motion: reduce` for accessibility.
- **PR-4** (Track E): expand the landing-pages typed-component catalog by 5 (TestimonialCarousel, PricingTable, FaqAccordion, LogoCloud, CalloutBox) plus a vertical-orientation Timeline variant. Each is brand-faithful (no gradients/shadows/3D), passes the contrast linter, and inherits existing typography / spacing / colour tokens.

All work lives in `thinky-actions`. LRA / GBBE / glass-box-fe surface contracts unchanged. Brand validator scope unchanged. Plan schema additive only.

## Technical Context

**Language/Version**: Python 3.13 (thinky-actions), inlined HTML/CSS/JavaScript (no transpile)
**Primary Dependencies**: Pydantic v2 (plan models), Jinja2 (templates), MarkupSafe (renderer), bleach (freeform sanitisation), `html2canvas`/`jsPDF` from CDN (PDF export, lazy-loaded at click)
**Storage**: GCS sidecar `plan.json` (durable, unchanged); LangGraph cross-session store (hot, unchanged). Renderer reads `assets/*.css` and `assets/*.js` at render time from the bundled skill directory.
**Testing**: pytest unit + integration (`tests/unit/`, `tests/integration/`); `@pytest.mark.smoke` for the 100-trial byte-identical determinism harness; new `tools/lint_brand_contrast.py` runnable locally and in CI.
**Target Platform**: Linux server (renderer runs in-process); rendered HTML targets Chrome 108+, Safari 15.4+, Firefox 101+, Edge 108+.
**Project Type**: Skill / artifact-renderer service (Python)
**Performance Goals**: html-presentation render p50 ≤ 50 s, p95 ≤ 90 s. html-landing-pages render p50 ≤ 50 s, p95 ≤ 90 s. Same as today; no regression.
**Constraints**: 100% byte-identical render across 100 trials of identical (plan, template_library_version) input; brand validator green on golden corpus; 0 WCAG-AA contrast violations across 22 typed-component templates; all motion gated by `prefers-reduced-motion`; no off-palette hex; no gradients, no glows, no drop shadows on static elements, no 3D effects (emagine brand checklist).
**Scale/Scope**: ~22 typed components after this spec (17 existing + 5 new), 1 vertical-Timeline variant, 2 brand stylesheets (~1200 + ~785 LOC), 2 brand JS bundles (~308 + ~142 LOC), 10 + 10 golden fixtures (2 × 5 per skill).

## Constitution Check

The repo's `.specify/memory/constitution.md` is the unfilled boilerplate template. The operative constitution for this feature is the spec's "Constitutional gates" + the existing emagine brand checklist + WCAG AA. Each gate is enforced by an automated test or linter introduced in this plan.

| Gate | Source | Enforcement | Status |
|---|---|---|---|
| Quality preservation | spec SC-006 | Brand validator green on 10-page golden corpus including new components and motion | ✓ planned |
| Latency p50 ≤ 50 s, p95 ≤ 90 s | spec SC-009 / SC-010 | Existing latency dashboard, no regression vs current baseline | ✓ planned |
| Backward compat | spec assumptions | Plan schema additive only (`enable_nav` defaults True, `orientation` defaults `horizontal`, 5 new component types are new enum values not breaking changes); existing endpoints unchanged | ✓ planned |
| Renderer determinism | spec SC-005 | 100-trial byte-identical regression on a representative plan exercising every component | ✓ planned |
| Accessibility — WCAG AA | spec SC-003 | New `tools/lint_brand_contrast.py` enforced in CI | ✓ planned |
| Accessibility — reduced motion | spec SC-004 | Golden HTML asserts `@media (prefers-reduced-motion: reduce)` block presence | ✓ planned |
| Brand validator | spec SC-006 | Existing brand validator green on golden corpus | ✓ planned |
| Minimal blast radius | spec assumption | Tracks A/B coupled (PR-1), C/D/E independently revertable | ✓ planned |

No violations. No `Complexity Tracking` entries needed.

## Project Structure

### Documentation (this feature)

```text
specs/026-html-output-fidelity/
├── plan.md                                     # This file
├── research.md                                 # Phase 0 — decisions log
├── data-model.md                               # Phase 1 — typed-component plan models
├── quickstart.md                               # Phase 1 — dev workflow
├── contracts/
│   ├── renderer-output.md                      # Every rendered .html MUST contain X
│   ├── brand-contrast.md                       # Contrast linter invariants
│   └── planner-aesthetic-directive.md          # SKILL.md aesthetic-directive contract
├── checklists/
│   └── requirements.md                         # Spec-quality checklist (already 16/16)
└── tasks.md                                    # Phase 2 — generated by /speckit.tasks
```

### Source Code (thinky-actions repo)

```text
# Renderer (extended)
src/thinky_actions/skills/html_presentation/
├── renderer.py                                 # + _read_brand_js(); outer doc template emits nav DOM + <script>{{ brand_js }}</script>
├── plan.py                                     # + PresentationPlan.enable_nav: bool = True
├── components.py                               # unchanged (no new presentation components in this spec)
└── templates/
    └── components/                             # unchanged (cover, hero_split, card_grid_3, …)

src/thinky_actions/skills/html_landing_pages/
├── renderer.py                                 # + _read_brand_js(); outer doc template inlines brand.js after body
├── plan.py                                     # + 5 new ComponentProps models + ComponentType enum entries; TimelineProps.orientation
├── components.py                               # + dispatch entries for the 5 new components
└── templates/
    └── components/
        ├── testimonial_carousel.html.j2        # NEW
        ├── pricing_table.html.j2               # NEW
        ├── faq_accordion.html.j2               # NEW
        ├── logo_cloud.html.j2                  # NEW
        ├── callout_box.html.j2                 # NEW
        └── timeline.html.j2                    # MODIFIED — adds vertical layout when orientation=vertical

# Brand assets (extended)
skills/html-presentation/
├── SKILL.md                                    # + <aesthetic_directive> block
└── assets/
    ├── presentation.css                        # + 4 contrast retokens, --em-stagger, em-fade-up keyframe, prefers-reduced-motion gate, hover primitives
    └── presentation.js                         # unchanged (308 LOC, inlined verbatim by the renderer)

skills/html-landing-pages/
├── SKILL.md                                    # + <aesthetic_directive> block
└── assets/
    ├── brand.css                               # + 4 contrast retokens, --em-stagger, em-fade-up, prefers-reduced-motion gate, hover primitives, CSS for 5 new components
    └── brand.js                                # unchanged (142 LOC, inlined verbatim by the renderer)

# Tooling (new)
tools/
└── lint_brand_contrast.py                      # NEW — WCAG-AA contrast scanner over both stylesheets

# Tests
tests/unit/
├── test_html_presentation_renderer.py          # extended: nav DOM, <script>, PDF export, embed-detection, motion gate, WCAG block
├── test_html_landing_pages_renderer.py         # extended: brand.js inlined, Tabs keyboard-nav reachable, motion gate, WCAG block
├── test_html_landing_pages_components.py       # extended: 5 new components — plan-shape edge cases + render fixtures
├── test_brand_contrast_linter.py               # NEW — drives lint_brand_contrast.py over both stylesheets, asserts 0 violations
└── test_planner_aesthetic_directive.py         # NEW (Track C) — 10-page planner-generated corpus invariants

tests/smoke/
└── test_renderer_byte_identical.py             # extended — 100-trial byte-identical on a plan exercising every component

tests/integration/
└── test_html_skills_render_end_to_end.py       # extended — renders golden plans, asserts brand-validator green
```

**Structure Decision**: This is a single-project Python service (skill renderer). All implementation files are inside `thinky-actions/`. No multi-package or monorepo split needed.

## Complexity Tracking

No constitutional violations to justify. The plan stays additive on plan schema, additive on stylesheet rules, and pure-token on the contrast retokens. The largest single change is Track E (5 new typed components) which is itself an established pattern (~80 LOC each: Pydantic model + Jinja template + dispatch entry + tests + CSS); each component is independently revertable.

| Decision | Trade-off | Why this side |
|---|---|---|
| Inline `presentation.js` / `brand.js` verbatim into a `<script>` block (vs. external `<script src="…">`) | Marginally larger artifact size (+~10 KB minified) vs. self-contained file that runs offline | Spec FR-006 requires deterministic byte-stable output and offline-readable artifact — external script breaks both. Single-file delivery has been the contract since the pre-flip skill. |
| Lazy-load `html2canvas` + `jsPDF` from CDN at click-time (vs. inline the full ~250 KB libraries) | CDN dependency at click vs. larger artifact | The pre-flip skill used the same lazy pattern and shipped reliably; bundling the libraries blows past sensible artifact-size limits and they're only needed when the user clicks export. |
| Extend `TimelineProps` with `orientation: Literal["horizontal","vertical"]` (vs. new `ProcessStepsVerticalProps`) | Minor schema growth on existing model vs. clean per-orientation models | Fewer planner-vocabulary changes; the planner already reasons about Timeline; one boolean keeps the cognitive load minimal. Decision logged in research.md. |
| Use `<details>`/`<summary>` for FAQ accordion (vs. custom JS-driven accordion) | Less style control over the marker vs. native accessibility, keyboard nav, screen-reader compat for free | Native `<details>` is the canonical accessibility pattern and works without JavaScript. We add a tiny CSS rule (`details + details > summary { … }`) for single-open mode rather than wiring fragile state in JS. |
| Renderer injects `style="--em-section-index: N"` per section for staggered reveal (vs. nth-child() in CSS) | Inline styles in markup vs. pure CSS | CSS `nth-child()` would force the cascade to recompute for every section count; an inline custom property pre-resolves the math at render-time and keeps the CSS section-count-agnostic. |
