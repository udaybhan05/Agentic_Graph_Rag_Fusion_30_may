# Research — HTML Skills Output Fidelity & Enrichment

## R1 — Why the renderer cutover dropped the JS bundle and nav chrome

**Decision**: The renderer (`src/thinky_actions/skills/html_presentation/renderer.py` and the landing-pages mirror) reads the brand stylesheet at render-time via `_read_brand_css()` and inlines it into a `<style>` block. There is no equivalent `_read_brand_js()`. The outer doc template emits `<head>` with `<style>{{ brand_css }}</style>`, the per-section bodies, and a closing `</body></html>` — nothing else. The pre-flip `templates/presentation.html` (~270 LOC, removed in commit `9de7679`) had the navigation DOM (`<div id="navDots">`, prev/next arrow buttons, slide counter, PDF-export button) hand-written into the body, plus an inline `<script>` block where `presentation.js` was inlined. None of that survived the flip.

**Rationale**: The flip PR (9de7679) focused on the deterministic component-template pipeline; the surrounding chrome and JavaScript bundle were authored as part of the LLM-output template, not as renderer-owned scaffolding, and slipped through the cracks during the cutover.

**Alternatives considered**:
1. **Re-author chrome + JS as a typed `NavigationProps` component the planner picks** — rejected. Nav chrome is universal scaffolding (every presentation needs it), not a content choice. Putting it in the planner's catalog would add LLM tokens for no upside, and the planner could legitimately omit it (regression resurfaces).
2. **External `<script src="presentation.js">` reference** — rejected. Breaks offline-readable contract; breaks single-file artifact contract; spec FR-006 + assumptions block this.
3. **Inline JS bundle into the outer doc template, owned by the renderer** — chosen. Mirrors the existing CSS path exactly (same `_read_brand_*()` pattern, same `Markup()` wrap, same outer template slot).

## R2 — PDF export determinism

**Decision**: Keep the existing pre-flip pattern: a `<button class="pdf-export-btn" onclick="exportPDF()">` in the body, an `exportPDF()` function defined inside the inlined `presentation.js`, and the export function lazy-loads `html2canvas` (~~30 KB minified) + `jsPDF` (~~80 KB) from a public CDN at click-time only.

**Rationale**: The rendered `.html` file's bytes are deterministic regardless of CDN state — the file contains a static `<script>` referencing the export function and a `<button>` triggering it; nothing in the file changes based on whether or when the user clicks. The CDN call is a runtime browser fetch the user triggers, not part of the renderer's output. Spec FR-006 explicitly endorses this pattern. The pre-flip skill shipped the same way without determinism complaints.

**Alternatives considered**:
1. **Bundle `html2canvas` + `jsPDF` inline in the artifact** — rejected. ~250 KB inflation per artifact for a feature the user clicks at most once; harms artifact size + GCS cost.
2. **Server-side PDF rendering** — rejected. Requires a renderer-side headless browser, which violates the "pure-Python deterministic renderer" contract from spec 024 and adds a fragile dependency.
3. **Drop PDF export entirely** — rejected. The pre-flip skill had it; users have it in muscle memory; spec FR-002 explicitly requires it.

**Test approach**: byte-identical determinism test renders the same plan twice and diffs the output; PDF export is exercised by a separate browser-driven snapshot test (Playwright optional) that asserts clicking the button triggers a download — not by the determinism harness. Mock CDN is unnecessary at unit test stage; the unit test asserts the button + function are present, not that the runtime click works.

## R3 — Brand-safe motion technique

**Decision**: Single page-load staggered fade-up reveal, plus targeted hover surprises on cards and CTAs. Every animation and transition gated behind `@media (prefers-reduced-motion: reduce) { animation: none; transition: none }`.

**Rationale**: Anthropic's official `frontend-design` skill (277K installs, ~Mar 2026) names *one well-orchestrated page-load with staggered reveals using `animation-delay`* as the highest-impact HTML aesthetic technique — explicitly preferred over scattered micro-interactions. The Claude Cookbook frontend-aesthetics page agrees. Both work within emagine brand: opacity + translate transforms are not gradients, glows, drop shadows or 3D effects (which the brand checklist forbids). Hover surprises are CSS-only on transform / opacity / border-color — same constraints.

**Implementation primitives**:

- New CSS variable `--em-stagger: 80ms` in both stylesheets.
- New keyframe:
  ```css
  @keyframes em-fade-up {
    from { opacity: 0; transform: translateY(16px); }
    to   { opacity: 1; transform: translateY(0); }
  }
  ```
- Each section: `animation: em-fade-up 600ms ease-out backwards; animation-delay: calc(var(--em-stagger) * var(--em-section-index, 0));` — the renderer injects `style="--em-section-index: N"` based on section order.
- Hover primitives:
  - `.em-card::before` lime accent line: `transform: scaleX(0)` resting; `transform: scaleX(1)` on hover; transition on `transform 240ms ease-out`.
  - `.em-btn` eyebrow underline: `border-bottom: 1px solid transparent` resting; `border-bottom-color: var(--em-lime)` on hover.
- Reduced-motion gate:
  ```css
  @media (prefers-reduced-motion: reduce) {
    .em-section, .em-card::before, .em-btn { animation: none; transition: none; }
  }
  ```
- Hover gate (touch devices):
  ```css
  @media (hover: hover) {
    /* hover transitions only fire on devices with a real hover capability */
  }
  ```

**Alternatives considered**:
1. **Scroll-triggered IntersectionObserver-driven reveals** — rejected. Adds JavaScript complexity; the page-load stagger gives a similar perception with zero JS for the animation primitive itself.
2. **Gradient meshes / noise textures / drop shadows** — rejected. Brand checklist explicitly forbids gradients, glows, shadows on static elements, 3D. Anthropic's frontend-design recipe acknowledges these as common AI clichés to avoid.
3. **Custom cursors / grain overlays** — rejected. Too far from emagine's clean / sharp aesthetic.

## R4 — Brand validator scope (does it overlap with the contrast linter?)

**Decision**: The brand validator and the new contrast linter are orthogonal. The validator scopes the colour palette (only the 11 brand colours), font families, shadows, gradients, and 3D effects. It does not measure WCAG contrast ratios on text-on-background pairings. The contrast linter is therefore additive, not duplicative.

**Rationale**: Inspected `skills/html-*/references/brand-checklist.md` — the brand rules are token-presence rules ("no off-palette hex", "no `box-shadow:` declarations on static elements"), not text-readability rules. WCAG contrast computation is missing. Adding it as a separate Python tool ensures (a) violations are caught even when both colours are on-palette (e.g. lime on cream — both on-palette but fails WCAG), (b) the failure message names the offending selector and measured ratio for fast remediation.

**Alternatives considered**:
1. **Extend the existing brand validator (JavaScript)** — rejected. The validator is a Node-based engine called from `tools.py` via subprocess; adding a Python-side linter is simpler, reuses the existing test harness, and doesn't muddle the validator's single concern.
2. **Skip the linter; rely on visual review** — rejected. We had four contrast failures unnoticed for months; without an automated gate, regressions are guaranteed.

## R5 — Vertical Timeline: extend or new component?

**Decision**: Extend the existing `TimelineProps` with `orientation: Literal["horizontal", "vertical"] = "horizontal"`, and conditionally render the same `timeline.html.j2` template with a `vertical` layout class.

**Rationale**:
- Pydantic v2 union ergonomics: a single model with one orientation field is cleaner than discriminated-union juggling for two near-identical models.
- Planner cognitive load: the planner already reasons about Timeline; one orientation field reads as a layout hint, not a new vocabulary unit. This avoids planner over-fixation on a "new" vertical-process component when horizontal would do.
- Backward compatibility: existing checkpointed plans without `orientation` resolve to `"horizontal"` (default), no behaviour change.
- Template economy: one Jinja template branches on the orientation; less duplication.

**Alternatives considered**:
1. **New `ProcessStepsVerticalProps` model + new template** — rejected. Doubles the planner's vocabulary for what's a pure layout choice; risks the planner picking horizontal when vertical fits better and vice versa, with no semantic difference between the two.
2. **`TimelineLayout` enum (`horizontal` | `vertical` | `tabbed` | …) for future variants** — overkill for two values today; revisit if a third orientation lands.

## R6 — Contrast remediation strategy for the four offenders

**Decision**: All four selectors retoken to `var(--em-ink)` for text colour. Lime accent identity is preserved on the same elements as a non-text decoration (border, `::before` accent line, divider, or, for the breaker number, a top accent line above the now-readable number).

| Selector | Current | New text colour | Lime preserved as |
|---|---|---|---|
| `.em-breaker__num` | `var(--em-lime)` on cream/white | `var(--em-ink)` | `border-top: 4px solid var(--em-lime)` accent line above |
| `.em-breaker__tag` | `var(--em-lime)` italic on cream/white | `var(--em-ink)` italic | unchanged on `.em-breaker--ink` (9.7:1 — still passes there) |
| `.em-header__nav a[aria-current="true"]` | `var(--em-lime)` on white | `var(--em-ink)` weight 500 | `border-bottom: 2px solid var(--em-lime)` |
| `.em-quote__author` | `var(--em-lime)` italic on cream | `var(--em-ink)` italic | quote-mark `::before { color: var(--em-lime); }` retains the brand pop |

**Rationale**: Lime works as a *text* colour only on `--em-ink` (#383D38 → 9.7:1 ratio); on white/cream/lime-tint it's ~1.6:1 (well below WCAG AA's 4.5:1 for body text and 3:1 for large text). On the affected elements, lime carries brand identity, so dropping it entirely would weaken the design — preserving it as an accent line / border / `::before` symbol keeps the brand voice intact while fixing readability. The brand checklist's "Lime appears as an accent on every slide" rule is honoured because the accent element is still lime, just not the text itself.

**Alternatives considered**:
1. **Darken lime to a passing shade (e.g. `#1F4400`)** — rejected. Off-palette hex; brand checklist forbids new colours.
2. **Dark background everywhere** — rejected. The brand checklist requires no two adjacent slides share the same background; an all-dark deck violates that rhythm and forecloses light-mode aesthetics.
3. **Lime text only on ink sections** — already the unbroken pattern (9.7:1 passes); no change needed there.

## R7 — Hover transitions on touch-only devices

**Decision**: Wrap all hover transitions in `@media (hover: hover) { … }` so they only fire on devices with a real hover capability.

**Rationale**: On touch devices, `:hover` styles latch on tap and stay until the next tap elsewhere — visually distracting and inconsistent with the brand's clean aesthetic. The `(hover: hover)` media feature is the canonical guard; supported in all four target browsers.

**Alternatives considered**:
1. **Drop hover entirely** — rejected. Desktop reviewers (incl. Phillip) are the primary audience; hover surprises add measurable polish.
2. **Pointer-fine media feature** — `(hover: hover)` is more direct and widely understood.

## R8 — `<details>` / `<summary>` browser quirks for FAQ accordion

**Decision**: Use native `<details>` + `<summary>` for the FAQ accordion. Style the summary with `cursor: pointer` and `list-style: none` (with a `-webkit-details-marker { display: none }` fallback for Safari). For single-open mode, wire a tiny script in `brand.js`: when one `<details>` opens, close its siblings.

**Rationale**: Native `<details>` gives full keyboard accessibility, screen-reader semantics, and Tab order for free. Safari historically had marker-rendering quirks (`::-webkit-details-marker`) that are well-documented; the `display: none` rule + the `list-style: none` rule on `<summary>` covers all four target browsers. Single-open mode is a small JS wrapper (~15 LOC), cleanly fits in `brand.js`.

**Alternatives considered**:
1. **Custom JS-driven accordion (not using `<details>`)** — rejected. Loses native a11y; we'd reimplement what the browser gives free; bigger surface for bugs.
2. **All-open accordion (no single-open mode)** — rejected. Spec FR-015 acceptance scenario explicitly says "click a question; its answer expands and other open answers collapse".

## R9 — Telemetry surface for renderer

**Decision**: Add three Phoenix span attributes on every renderer span:

- `renderer.html.has_nav_chrome: bool` — true when the rendered file contains the navigation DOM.
- `renderer.html.has_brand_js: bool` — true when the rendered file contains an inlined `<script>` block with brand-JS markers.
- `renderer.html.section_animation_count: int` — count of sections that received an `--em-section-index` style for staggered reveal.

**Rationale**: These three booleans/integer let us spot-check in production whether the regression has re-occurred (e.g. after a future renderer refactor). They're cheap to compute (string contains + count), have clear semantics, and integrate with the existing Phoenix span emission already used by `_render_section()` and the renderer entry point.

**Alternatives considered**:
1. **Add them as plan-level metadata** — rejected. They're properties of the rendered artifact, not the plan; observability layer is the right place.
2. **Skip telemetry** — rejected. Without them, the regression that caused this spec to exist could happen again silently.

## R10 — Test approach for `prefers-reduced-motion`

**Decision**: Snapshot/string assertion on the rendered CSS — every rendered HTML file MUST contain a `@media (prefers-reduced-motion: reduce)` block that resets `animation` and `transition` on the same selectors that introduce them. No headless-browser test; pure string-level coverage at unit-test stage.

**Rationale**: The motion gate is a CSS rule, not a runtime behaviour; verifying it requires only that the rule exists in the cascading order. Headless-browser tests are costly to maintain and slow; the integration / golden-page tests already exercise the cascade visually for human review.

**Alternatives considered**:
1. **Playwright/headless-browser test simulating `prefers-reduced-motion: reduce`** — rejected at unit-test stage; could be added later to integration if needed.
2. **No test, rely on review** — rejected. This is exactly the kind of subtle accessibility regression that slips through review.

## R11 — Planner aesthetic-directive prompt path under renderer mode

**Decision**: Verify (in implementation, before shipping Track C) that the planner prompt actually loads the `<aesthetic_directive>` block from `SKILL.md`. The pre-flip skill loaded the entire SKILL.md body as part of the LLM context; under renderer mode, the planner module reads SKILL.md frontmatter for `mode` and `slash_command`, but the body's threading status is less obvious.

**Rationale**: Track C's success depends on the planner LLM seeing the directive. If the planner only reads frontmatter, the directive is dead text on the file system. Worst case: amend `planner.py` to read SKILL.md body + concatenate it into the system prompt — a one-line change.

**Alternatives considered**:
1. **Bake the directive into Python source as a string constant** — rejected. SKILL.md is the canonical knob; baking into Python bypasses skill-author edits.
2. **New `aesthetic_directive` frontmatter field** — rejected. SKILL.md's body is the natural home; adding a structured field needlessly schema-fies a copy-edit knob.

## R12 — Determinism harness extension

**Decision**: Extend `tests/smoke/test_renderer_byte_identical.py` with one new representative plan that exercises:
- Every existing typed component (17 landing-page + 13 presentation).
- The 5 new components (TestimonialCarousel, PricingTable, FaqAccordion, LogoCloud, CalloutBox).
- The vertical-Timeline variant.
- The motion primitives (every section gets a `--em-section-index`).
- The nav chrome (presentation only).
- The brand-JS bundle (both skills).

100 trials of byte-identical render. Failure mode: any byte-diff fails the test with the diff offset.

**Rationale**: We cannot ship 5 new components without a determinism harness covering them — the cost of a non-deterministic component is high (shipped artifacts diff between turns; iteration breaks; user trust collapses). The 100-trial threshold matches the existing harness in spec 024 / Track A.

**Alternatives considered**:
1. **Lower trial count (e.g. 10)** — rejected; current threshold is established and reliable.
2. **Per-component determinism micro-tests** — kept in addition to the full-plan smoke; the full-plan smoke covers the integration of all primitives at once.

## R13 — Anthropic frontend-design skill — applicability check

**Decision**: Adopt 3 of 8 of the skill's recommendations; reject 5 as brand-incompatible.

| Recommendation | Applicable? | Reason |
|---|---|---|
| Distinctive typography (no Inter, Roboto, Arial) | ✓ already aligned | emagine brand uses Atyp Display + Atyp Text, exactly the "characterful, distinctive" anti-pattern Anthropic recommends. |
| Page-load staggered reveals via `animation-delay` | ✓ adopted | See R3. |
| Hover states that surprise | ✓ adopted | See R3 (lime border slide-in, eyebrow underline). |
| Gradient meshes / noise textures | ✗ rejected | Brand forbids gradients. |
| Dramatic shadows / depth via shadow layering | ✗ rejected | Brand forbids drop shadows on static elements. |
| Layered transparencies | partial | Already used minimally (e.g. `rgba(255,255,255,0.1)` borders on ink); no expansion. |
| Custom cursors / grain overlays | ✗ rejected | Too far from clean aesthetic. |
| Asymmetric / overlap layouts | ✓ already partial | Pre-flip template had `.split-layout--40-60`; existing component set covers basics. |

**Rationale**: Phillip's complaint is specifically that the output lacks the polish of Claude-cowork-style skills. The skill's recommendations are the source-of-truth for "Claude-cowork polish". Adopting the brand-compatible subset closes the perceived gap without violating brand identity.

## Sources

- Anthropic frontend-design skill: https://github.com/anthropics/skills/blob/main/skills/frontend-design/SKILL.md
- Claude Cookbook — Prompting for frontend aesthetics: https://platform.claude.com/cookbook/coding-prompting-for-frontend-aesthetics
- Introducing Claude Design — Anthropic Labs: https://www.anthropic.com/news/claude-design-anthropic-labs
- emagine brand checklist: `thinky-actions/skills/html-presentation/references/brand-checklist.md`
- WCAG 2.1 contrast standard: 4.5:1 body / 3:1 large text
- Pre-flip skill (commit `9de7679`): `templates/presentation.html` (~270 LOC) + `assets/presentation.js` (308 LOC) + `assets/brand.js` (142 LOC)
- Live cluster probe: AKB SQL endpoint health-checked (orthogonal to this spec; confirms cluster baseline)
