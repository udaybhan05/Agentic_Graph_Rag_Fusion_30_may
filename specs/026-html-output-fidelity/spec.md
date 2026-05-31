# Feature Specification: HTML Skills Output Fidelity & Enrichment

**Feature Branch**: `026-html-output-fidelity`
**Created**: 2026-05-03
**Status**: Draft
**Input**: User description: "HTML skills output enrichment + critical-regression fix — restore navigation chrome / PDF export / interactive scripts that were silently dropped when html-presentation and html-landing-pages flipped to planner_renderer mode; fix four WCAG-AA contrast violations on lime text against light backgrounds; add brand-safe page-load motion and component variety so the HTML outputs match what the original Claude-cowork-style skills produced; satisfy marketing-head feedback that 'the two HTML formats won't work, as they are too far away from the original'."

## User Scenarios & Testing *(mandatory)*

### User Story 1 — Restore the interactive chrome users had before the renderer cutover (Priority: P1)

A user requests an HTML presentation via `/create-presentation`. The download opens in a browser and they expect to navigate slide-by-slide using on-screen dot indicators, prev/next arrows and keyboard shortcuts; they expect a slide counter that tracks scroll position; and they expect a one-click PDF export so they can share the deck offline. Today, none of this is in the rendered file — only the slide bodies are. The same class of regression hits the landing-pages skill, where Tabs components are emitted but their keyboard navigation never wires up because the brand JavaScript bundle is not inlined.

**Why this priority**: This is the headline of the marketing head's complaint ("too far away from the original skills made in Claude cowork"). The pre-flip skill produced fully-functional decks; the renderer cutover silently dropped the interactive layer. Until this is back, every other enrichment is moot — the artifacts feel obviously broken next to what users had before.

**Independent Test**: Generate a presentation via the existing skill flow, open the resulting `.html` file, and confirm: dot indicators appear and clicking each navigates to its slide; left/right arrow keys advance and reverse; the slide counter (e.g. "3 / 10") tracks scroll position; the PDF-export button produces a multi-page PDF on click. Generate a landing page that includes a Tabs component, open it, and confirm tabs respond to mouse click *and* arrow-key navigation. Both confirmations are independent of any other change in this spec.

**Acceptance Scenarios**:

1. **Given** a user has generated an HTML presentation file, **When** they open it in a modern browser (Chrome 108+, Safari 15.4+, Firefox 101+, Edge 108+), **Then** they see slide dot indicators on the right edge, prev/next arrow buttons in the corner, a slide counter, and a PDF-export button — all functional without any console errors.
2. **Given** a user opens the same file embedded in Microsoft Teams or another iframe context, **When** the page loads, **Then** the layout adapts to the constrained container (the embed-detection script flips a CSS class) so content stays legible without scroll-snap fighting the iframe.
3. **Given** a user clicks the PDF-export button, **When** the export script runs, **Then** a PDF file containing all slides downloads to their machine and the rendered `.html` file's bytes remain unchanged (export is client-side, lazy-loaded, deterministic-render-preserving).
4. **Given** a user generates a landing page that includes a Tabs component, **When** they tab into the tab strip and press Left/Right arrows, **Then** the active tab cycles correctly and the tab panels switch.
5. **Given** the same plan is rendered twice with the same template library version, **When** the resulting `.html` files are compared byte-for-byte, **Then** they are identical (the inlined JavaScript is a static asset; no clocks, no random IDs).

---

### User Story 2 — Eliminate WCAG-AA contrast failures on lime text (Priority: P1)

A user — including users with low-vision or in poorly-lit environments — opens an HTML output and reads it. Today, four selectors render lime brand-accent text on white or cream backgrounds, which is below the WCAG AA contrast floor (the text is roughly invisible at standard sizes). These selectors are exercised on most pages: section breakers' large architectural numbers, breaker tag-lines, current-state header navigation links, and quote-block author lines.

**Why this priority**: This is an accessibility defect, a brand-perception defect, and the one issue the user named directly ("text and background are not in contrast causing visual information loss"). It's also small in scope — four CSS token assignments. P1 because shipping inaccessible artifacts is not a downstream-of-Story-1 concern; it's independently necessary.

**Independent Test**: Generate a representative landing page (one with a breaker section, a sticky header showing a current page, and a quote section). Run an automated contrast check on every text node in the rendered `.html` and confirm 0 WCAG AA failures (≥ 4.5:1 contrast for body text, ≥ 3:1 for ≥ 24px text). Visually confirm the breaker number, breaker tag-line, current-page nav link, and quote author are all clearly readable on light backgrounds. Independent of Story 1: contrast only depends on stylesheet tokens, not on the JavaScript or component-set work.

**Acceptance Scenarios**:

1. **Given** the brand stylesheet is updated to retoken the four offending selectors, **When** an automated WCAG contrast scan runs over a fixture page using all four affected components, **Then** zero AA-level violations are reported.
2. **Given** the same fixture page is reviewed visually on a standard laptop screen, **When** a reader scans for the breaker number / tag-line / current-nav-link / quote-author, **Then** each is plainly readable without strain.
3. **Given** the existing brand validator runs against the updated stylesheet, **When** it checks the eleven brand-color rule and the no-shadow / no-gradient / no-3D rules, **Then** all rules continue to pass (the fix is token-level, not structural).

---

### User Story 3 — Add brand-safe motion so output feels modern (Priority: P2)

A user opens an HTML output. Today, every section appears statically; the page lacks a sense of orchestrated reveal that modern web outputs have. Within the emagine brand constraint that explicitly forbids gradients, glows, drop shadows, and 3D effects, there is one widely-recognised technique that fits: a single, well-orchestrated page-load with staggered fade-up reveals across sections, plus subtle hover states on cards and CTAs (a lime accent line slides in, an eyebrow underline appears). All motion is gated behind `prefers-reduced-motion` so users with motion sensitivity, vestibular disorders, or screen readers experience the static version.

**Why this priority**: P2 because it's the lever that addresses Phillip's broader "richness" complaint without breaking brand. P2 (not P1) because Story 1 + Story 2 alone are likely sufficient for him to say "this matches Claude-cowork output"; motion is the compounding enrichment.

**Independent Test**: Render a multi-section landing page in two browser modes — default and `prefers-reduced-motion: reduce`. In default mode, sections fade and translate in with a staggered delay (visible cascade as the page loads); cards reveal a lime accent on hover. In reduced-motion mode, every section is fully visible immediately; hover states do not animate. The brand validator continues to pass in both modes (motion is not a brand violation per the existing checklist's color/shadow/3D scope).

**Acceptance Scenarios**:

1. **Given** a user opens a generated landing page in a default browser, **When** the page loads, **Then** sections fade up with a visible stagger over the first ~600ms, and cards respond to hover with a subtle accent reveal.
2. **Given** the same user has set their OS / browser to `prefers-reduced-motion: reduce`, **When** they open the same page, **Then** all sections appear immediately with no animation and hover states do not animate.
3. **Given** the brand validator runs over a page with the new motion primitives, **When** it scans for non-brand colors, drop shadows, gradients and 3D transforms, **Then** zero violations are reported (motion uses opacity and translate only, not visual effects on the brand-checklist's scope).

---

### User Story 4 — More component variety for landing pages (Priority: P2)

A user (or the marketing head reviewing output) compares a generated landing page to current-generation marketing pages and notices a missing vocabulary: there is no testimonial carousel, no pricing table, no FAQ accordion, no logo cloud, no callout/info box, and no vertical-orientation process timeline. The planner can only pick from what the renderer has typed; missing components mean the page can only express what the existing 17 typed components allow, which forces visual repetition across pages.

**Why this priority**: P2 — directly addresses Phillip's "less rich" feedback and unlocks the planner's ability to compose pages that look like industry-standard landing pages. Independent of Stories 1-3 (those make existing output correct; this expands the palette).

**Independent Test**: Generate ten distinct landing pages from ten distinct briefs. Confirm at least six of the new component types appear across the corpus, and on average each page uses at least six distinct component types. The brand validator passes on all ten. Visually, no two adjacent sections share the same background colour.

**Acceptance Scenarios**:

1. **Given** the planner is asked to generate a SaaS-style landing page, **When** it outputs the plan, **Then** it can pick from at least 22 typed components (current 17 + 5 new) and a vertical-Timeline variant in addition to horizontal.
2. **Given** a generated page contains a testimonial-carousel component, **When** the user opens the page, **Then** three testimonial cards rotate with mouse and keyboard control, with an active-dot indicator in lime.
3. **Given** a generated page contains a FAQ-accordion component, **When** the user clicks a question, **Then** its answer expands and other open answers collapse (single-open mode); keyboard navigation cycles between questions.
4. **Given** the new components are evaluated against the brand validator, **When** the validator runs over a fixture page with one of each new component, **Then** zero brand violations are reported and zero contrast violations are reported.

---

### User Story 5 — Tighten planner aesthetic-direction so pages don't all look the same (Priority: P3)

A user generates several landing pages back-to-back. Today the planner's prompt does not explicitly guide it on page-architecture rhythm: it can produce two adjacent sections with the same background, skip dark-section punctuation, omit a closing CTA, or default to the same hero variant every time. Tightening the planner's prompt — in the actual prompt path used under renderer mode — to push variety, alternate background rhythm, single-ink-section rule, and hero-then-CTA bookends produces noticeably different-feeling pages from the same component set.

**Why this priority**: P3 — copy edit, no schema or rendering change. Compounding effect, not a blocker. Pulls more variety out of the existing component set even before Story 4's new components ship.

**Independent Test**: Generate ten landing pages with the updated planner prompt. Confirm: (a) no page has two adjacent sections with the same background colour, (b) every page has exactly one ink-background section that punctuates the rhythm, (c) every page opens with a hero variant and closes with a CTA banner. Independent of all other stories — purely a prompt/copy change.

**Acceptance Scenarios**:

1. **Given** the planner generates ten landing pages, **When** the resulting plans are inspected, **Then** none has adjacent sections with identical backgrounds, each has exactly one ink-background section, and each opens with a hero and closes with a CTA.

---

### Edge Cases

- **What happens when a user opens the rendered file outside any browser** (e.g. as raw text, in a code editor)? The file remains a single self-contained `.html` with all CSS and JavaScript inlined — no broken external references — so any tool can read it as text or display it as a webpage.
- **What happens when a user disables JavaScript entirely**? The slide content remains visible (slide bodies render via CSS); only the navigation chrome (dots, arrows, counter, PDF export) is non-functional. Static content is fully accessible.
- **What happens when a user opens the file in Microsoft Teams / SharePoint / a Confluence iframe**? The embed-detection script flips a CSS class so the layout switches from scroll-snap-fullscreen mode to a scrollable-page mode that fits the constrained container — same behaviour as the pre-flip skill.
- **What happens when the same plan is rendered twice**? Byte-identical `.html` files. Both the inlined CSS and the inlined JavaScript are static asset reads with no time-varying inputs.
- **What happens when a user has motion sensitivity (`prefers-reduced-motion: reduce`)**? All page-load animations and hover transitions are suppressed; the page renders as if static; no information is lost.
- **What happens if a future change accidentally drops the JavaScript bundle again or removes the navigation DOM**? A regression test asserts both are present in every rendered fixture; the build fails before merge.
- **What happens to existing rendered files (already shipped)**? They keep working as-is; this spec only changes the renderer, so artifacts produced after the change include the new chrome and animations. No retroactive change.
- **What happens when the planner picks one of the new components for a layout that traditionally used an existing one** (e.g. picks FAQ-accordion where today it would have used a Card-Grid)? Both are valid; the planner prompt encourages variety, so this is the desired outcome — but the brand validator continues to enforce that every component still respects the colour, font and shadow rules.
- **What happens to the PDF export if a user is offline when they click it**? The export library is loaded from a CDN at click-time; if offline, the click silently fails with a console message. The rendered `.html` file itself remains fully readable offline; only the PDF-export feature is gated on connectivity.

## Requirements *(mandatory)*

### Functional Requirements

#### Critical regression — interactive chrome restored

- **FR-001**: The HTML presentation renderer MUST inline the bundled brand JavaScript bundle into a `<script>` tag in every rendered file, the same way it currently inlines the brand stylesheet.
- **FR-002**: Every rendered HTML presentation file MUST include a navigation block with: a slide-dot indicator strip (one dot per slide, clickable), prev/next arrow buttons with accessible labels, a slide counter (current/total), and a PDF-export button.
- **FR-003**: Every rendered HTML presentation file MUST include keyboard navigation (Left/Right arrows advance and reverse, Home/End jump to first/last) and an `IntersectionObserver`-based scroll-position synchroniser that updates the active dot and counter as the user scrolls.
- **FR-004**: Every rendered HTML presentation file MUST include an embed-detection script that runs synchronously before first paint and adds an `is-embedded` class to the document element when the page is in an iframe (covering MS Teams, SharePoint, Confluence cross-origin embedding).
- **FR-005**: Every rendered HTML landing-pages file MUST inline the bundled brand JavaScript bundle into a `<script>` tag — without it, the Tabs component's keyboard navigation and the sticky-header behaviour do not function.
- **FR-006**: The PDF-export button on rendered HTML presentations MUST lazy-load the export library on click only (not on page load), so the rendered file's bytes are deterministic and offline use is not blocked by missing CDN assets.
- **FR-007**: A renderer-level configuration field MUST exist on the presentation plan to allow callers to opt out of the navigation chrome (for embedded slide use-cases that don't want chrome on top of the embed); the default MUST be opt-in, and producing a rendered file with no chrome MUST still pass all brand validation rules.

#### Contrast — WCAG AA compliance

- **FR-008**: The brand stylesheets MUST be updated so that no text colour token resolves to a contrast ratio below WCAG AA against its containing background — specifically, body text MUST have ≥ 4.5:1 contrast and large text (≥ 24px / ≥ 18px bold) MUST have ≥ 3:1 contrast.
- **FR-009**: The four currently-failing selectors (breaker number, breaker tag-line, current-state header navigation link, quote-block author) MUST be retoken to a brand colour that achieves WCAG AA compliance on white, cream and lime-tint backgrounds. Lime accent colouring MUST be preserved as borders, dividers, bullets or similar non-text decorations on the same elements where it added brand identity.
- **FR-010**: A repeatable contrast smoke test MUST exist in the brand-validator test suite that scans every text-colour-and-background pairing in every component template against WCAG AA thresholds and fails if any pairing is below threshold.

#### Motion — brand-safe enrichment

- **FR-011**: The brand stylesheets MUST include a page-load staggered-reveal animation primitive (sections fade up with `animation-delay` increasing per section) that uses only opacity and translate transforms — no shadows, gradients or 3D.
- **FR-012**: Cards, CTAs and similar interactive elements MUST have hover-state primitives that reveal a lime-accent decoration (e.g. a sliding accent line, an underline reveal) using transitions on transform, opacity and border-color only.
- **FR-013**: Every animation and transition added by this spec MUST be reset to none under `@media (prefers-reduced-motion: reduce)` so users with motion sensitivity get the static version.
- **FR-014**: The existing brand validator MUST continue to pass on all rendered fixtures with the new motion primitives — animation/hover states are not in the validator's scope (which covers colour palette, font families, shadows, gradients, 3D), but the validator must explicitly be confirmed not to regress.

#### Component coverage — landing pages

- **FR-015**: The landing-pages component library MUST be expanded by five typed components: testimonial carousel, pricing table, FAQ accordion, logo cloud, callout/info box. Each MUST be a strongly-typed plan model (no freeform-HTML escape hatches inside the typed shape) and have a corresponding brand-faithful rendering template.
- **FR-016**: A vertical-orientation variant of the existing horizontal Timeline / Process component MUST be available for narrow-viewport-friendly layouts.
- **FR-017**: Each new typed component MUST inherit the existing typography tokens, spacing tokens and the eleven brand colours — no new palette additions.
- **FR-018**: Each new typed component MUST have a unit test that validates its plan-shape constraints, a render test that validates it produces a brand-validator-clean output, and a contrast test that validates the WCAG AA threshold on every text-on-background pairing in its template.

#### Planner aesthetic direction

- **FR-019**: The actual prompt the planner LLM sees in renderer mode MUST include explicit guidance on page-architecture rhythm: alternate background colours across adjacent sections, exactly one ink-background section per page, open with a hero variant, close with a CTA banner.
- **FR-020**: The planner MUST be guided to vary hero variant choice (photo vs dark-panel) based on inferred page tone — not default to one variant every time.

#### Determinism, regression coverage, accessibility

- **FR-021**: A 100-trial byte-identical regression test MUST exist for the renderer covering a representative plan that exercises navigation chrome, every existing component type, and every new component type.
- **FR-022**: A regression test MUST assert that every rendered HTML presentation file contains the navigation DOM, an inlined `<script>` block, the PDF-export button, and the embed-detection script. The test MUST fail if any of these is missing.
- **FR-023**: A regression test MUST assert that every rendered HTML landing page contains the inlined brand JavaScript bundle and that any Tabs component renders with the keyboard-nav script reachable.
- **FR-024**: All animations and transitions added by this spec MUST be inside a media query that suppresses them when `prefers-reduced-motion: reduce` is set — verified by a golden HTML fixture that contains the expected `@media (prefers-reduced-motion: reduce)` block.
- **FR-025**: The contrast smoke test MUST be runnable locally (developer machine) and in CI, with a clear failure message naming the offending selector and the measured contrast ratio.

### Key Entities

- **Rendered HTML artifact**: a single self-contained `.html` file with brand stylesheet inlined into `<style>`, brand JavaScript inlined into `<script>`, navigation chrome (presentation only), section bodies, and (for landing pages) the chart and tab interactivity scripts.
- **Brand-safe motion primitive**: a CSS keyframe (e.g. `em-fade-up`) plus a per-section `animation-delay` strategy plus a `prefers-reduced-motion` reset, scoped within the brand stylesheet so adding motion does not change any other style token.
- **Typed component (existing or new)**: a Pydantic plan model + a Jinja template + a brand-stylesheet block + a unit test set; each typed component is the planner's atomic vocabulary unit.
- **Component plan**: the planner's structured output naming a sequence of typed components with their props, alternating background colours, and a single ink-section anchor.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 100% of rendered HTML presentations include functional navigation chrome (dots, prev/next, counter, PDF export, embed detection) — measured by an automated check on a 5-fixture golden set.
- **SC-002**: 100% of rendered HTML landing pages include the inlined brand JavaScript bundle, and 100% of Tabs components in those pages have functional keyboard navigation — measured by an automated check on a 5-fixture golden set including a Tabs-using page.
- **SC-003**: 0 WCAG-AA contrast violations across all 22 typed components on a representative fixture page — measured by an automated contrast scanner.
- **SC-004**: 100% of rendered HTML files include `prefers-reduced-motion` reset blocks for every animation and transition — measured by a static check on the inlined CSS.
- **SC-005**: 100% renderer determinism — 100 trials of identical (plan, template-library version) input produce byte-identical output — measured by a smoke test.
- **SC-006**: Brand validator passes 100% on a 10-page golden corpus that includes every typed component (existing + new) and every motion primitive — same threshold as today, no regression.
- **SC-007**: At least 6 distinct typed component types appear, on average, on each page in a 10-brief golden corpus generated by the planner — measured by counting unique components per generated plan.
- **SC-008**: Marketing-head ad-hoc UAT on at least 3 generated pages confirms "this matches what Claude cowork produces" — measured by explicit written approval.
- **SC-009**: html-presentation render p50 latency stays ≤ 50 s and p95 ≤ 90 s — measured against the existing latency dashboard, no regression vs current baseline.
- **SC-010**: html-landing-pages render p50 latency stays ≤ 50 s and p95 ≤ 90 s — measured against the existing latency dashboard, no regression vs current baseline.
- **SC-011**: 0 regression-test failures on the navigation-chrome / brand-JS-inlined / PDF-export-present checks across at least 90 days of post-deploy monitoring — measured by a CI gate that fails the build if any fixture is missing the expected DOM or script.
- **SC-012** *(deferred — not in scope for spec 026)*: 0 layout-overflow regressions on the existing slide-architect / page-architect golden suite — measured by visual-regression tooling on the same 10-page corpus. **Status**: deferred; no visual-regression tooling exists today and standing one up (e.g. headless screenshot + `imagehash` diff) would balloon scope. Tracked for a follow-up spec. The brand validator + contrast linter + 100-trial byte-identical determinism harness in this spec catch most overflow-adjacent regressions structurally; a true visual-regression gate is additive polish, not a 026 blocker.

## Assumptions

- The brand validator engine is unchanged in scope (colour palette, font families, shadow / gradient / 3D rules) — token-level changes to text colour and addition of opacity-and-translate motion primitives are not in its rule set, so it continues passing.
- The PDF-export library (`html2canvas` + `jsPDF`) loaded from a CDN at click-time is acceptable; the deterministic-render contract only requires that the on-disk `.html` bytes be stable, not that the runtime click handler be hermetic.
- Users who have set `prefers-reduced-motion: reduce` accept that they will see the static version; this is preferred over fighting their accessibility preference.
- Marketing-head sign-off on ad-hoc UAT against three pages will be the gating criterion for "ship to production"; no formal beta is required.
- The five new typed components are chosen for landing-pages (not presentation) because the presentation skill's component vocabulary is more closed by nature (decks have a smaller natural variety than pages); Phillip's specific feedback also placed the gap on landing pages.
- The brand stylesheet's existing eleven-color palette is sufficient for all enrichments — no new colour additions are needed.
- The existing skill-discovery, slash-routing, planner-LLM, brand-validator, render-dispatch and persistence contracts remain unchanged. Only the renderer-side artifact composition changes.
- powerpoint-deck output is already accepted by users; this spec does not touch it.
- Existing rendered files (already produced and shared) keep working as-is; the spec only changes the renderer for new artifacts.
- Cross-browser support targets stay aligned with the pre-flip skill: Chrome 108+, Safari 15.4+, Firefox 101+, Edge 108+.
- The existing planner-prompt path under renderer mode can be amended with additional copy / guidance without schema changes.
