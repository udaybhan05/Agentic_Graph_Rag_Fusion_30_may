# Contract — Renderer Output Invariants

**Owner**: `thinky_actions.skills.html_presentation.renderer.render` and `thinky_actions.skills.html_landing_pages.renderer.render`.

**Consumers**: end-user browser, brand validator (Node engine), `tools/lint_brand_contrast.py`, integration tests.

This contract enumerates everything every rendered `.html` artifact MUST contain. A unit test (`test_html_*_renderer.py`) and an integration test (`test_html_skills_render_end_to_end.py`) enforce each invariant. A CI gate fails the build if any rendered fixture violates a contract item.

---

## C1 — Document shell

Every rendered file MUST be a single self-contained HTML5 document:

| Element | Required content |
|---|---|
| `<!DOCTYPE html>` | First non-whitespace line |
| `<html lang="en">` | language attribute set |
| `<head>` | UTF-8 charset, viewport meta, `<title>` derived from plan title |
| `<style>` (in head) | Brand CSS inlined verbatim from `assets/*.css` |
| `<script>` (post body) | Brand JS inlined verbatim from `assets/*.js` |
| `<body>` | Section content + (presentation only) navigation chrome |

No external `<link rel="stylesheet">` or `<script src="…">` references except the lazy-loaded PDF-export libraries (loaded at click-time inside the inlined script).

---

## C2 — Inlined CSS

Every rendered file MUST contain a `<style>` block in `<head>` whose contents are the bundled brand stylesheet (`presentation.css` for presentations, `brand.css` for landing pages) read at render time. The stylesheet MUST contain:

- All 11 brand colour tokens.
- The full type scale (`--em-fs-*`).
- All spacing tokens (`--em-pad-*`, `--em-space-*`, `--em-gap-*`).
- The `--em-stagger` token for staggered reveals.
- The `@keyframes em-fade-up` definition.
- An `@media (prefers-reduced-motion: reduce)` block resetting `animation` and `transition` for `.em-section`, `.em-card::before`, `.em-btn`.
- An `@media (hover: hover)` block scoping all hover transitions.

If the stylesheet is missing or malformed, `_read_brand_css()` raises `RenderError` at render time (existing contract from spec 024); this is a hard failure, not a silent degrade.

---

## C3 — Inlined JS

Every rendered file MUST contain a `<script>` block (inside `<body>`, after the section content) whose contents are the bundled brand JavaScript bundle (`presentation.js` for presentations, `brand.js` for landing pages) read at render time.

**Markers** the regression test checks for in the rendered file:

For presentations (`presentation.js`):
- `function detectEmbed()` — iframe / Teams detection wrapper.
- `IntersectionObserver` — scroll-position synchroniser.
- `'pres-slide'` — the class the script queries from the body.
- `function exportPDF()` — the PDF-export function.
- `'html2canvas'` and `'jspdf'` strings (the lazy-loaded CDN library names).

For landing pages (`brand.js`):
- `'em-tab'` — the Tabs class the keyboard-nav code targets.
- `'em-header'` — the sticky header class.

If any marker is missing, the regression test fails with a clear message naming the missing marker.

---

## C4 — Navigation chrome (presentations only)

When `PresentationPlan.enable_nav` is `True` (default), the rendered file MUST contain inside `<body>` (after the section content):

| Element | Required attributes / content |
|---|---|
| `<div id="navDots">` | empty container; populated at runtime by `presentation.js` |
| `<div class="nav-arrows">` | wraps two `<button>` elements |
| `<button id="prevBtn" class="arrow-btn">` | `aria-label="Previous slide"` + `<svg>` chevron |
| `<button id="nextBtn" class="arrow-btn">` | `aria-label="Next slide"` + `<svg>` chevron |
| `<div id="slideCounter">` | empty span; populated at runtime |
| `<button class="pdf-export-btn" id="pdfExportBtn">` | `onclick="exportPDF()"`, `aria-label="Export presentation as PDF"`, `<svg>` download icon, `<span>Export PDF</span>` |

When `enable_nav` is `False`, the chrome is omitted entirely. Brand validator MUST still pass on a no-chrome render (the chrome block has its own brand-safe styles already validated; absence is brand-neutral).

---

## C5 — Section bodies

Each `<section>` element rendered from a plan section MUST:

- Have `class="em-section em-section--<bg>"` where `<bg>` is the plan's section background.
- Have `id="slide-<index>"` on presentation, where index is 1-based.
- Carry an inline `style="--em-section-index: <index>"` for staggered reveal (where index is 0-based for the CSS calc).
- Wrap the per-component body verbatim (component templates own their internal markup).
- For landing pages: header (sticky) and footer wrap with `<header>` / `<footer>` instead of `<section>`.

---

## C6 — Determinism

Identical input MUST produce identical output:

```
render(plan_json, template_library_version="1.x.y") == render(plan_json, template_library_version="1.x.y")
```

byte-for-byte. The renderer MUST NOT use:

- `time.time()`, `time.monotonic()` for content (only for span attributes / logging).
- `random` / `uuid` for content.
- Subprocess calls whose stdout becomes part of the artifact.
- File timestamps (`os.path.getmtime`, etc.) in the artifact.

Tested by `tests/smoke/test_renderer_byte_identical.py` — 100 trials per representative plan, byte-for-byte diff.

---

## C7 — Telemetry

Every renderer span MUST emit:

| Attribute | Type | Computation |
|---|---|---|
| `renderer.html.has_nav_chrome` | bool | `'<div id="navDots">' in rendered_html` (presentations only; always False for landing-pages spans) |
| `renderer.html.has_brand_js` | bool | `'</script>' appears within ~200 bytes of `</body>` AND a brand-JS marker is present |
| `renderer.html.section_animation_count` | int | count of `--em-section-index:` substrings in rendered_html |

Span emission via existing `add_node_attributes()` helper, same path as `_render_section`.

---

## C8 — Brand validator pass

Every rendered file MUST pass the existing brand validator (Node-based engine called from `tools.py`). Rules:

- Only the 11 brand colours appear in `color:`, `background:`, `border:`, `fill:`, `stroke:` properties.
- No off-palette hex.
- No `linear-gradient(`, `radial-gradient(`, `conic-gradient(` declarations.
- No `box-shadow:` declarations on static elements (hover shadows are allowed — but not used in this spec).
- No `transform: rotate3d(`, `perspective(`, `translate3d(`, `rotateY(`, `rotateX(` (3D effects).
- Heading weight 400 only.
- Atyp Display + Atyp Text font stack (no Inter, Roboto, Arial, Montserrat, Poppins, system-ui).

The validator runs against the *inlined* stylesheet inside the rendered file; new motion primitives (opacity + translateY only) and hover transitions (transform: scaleX, border-color, opacity) do NOT match any forbidden pattern, so the validator continues passing.

---

## C9 — WCAG-AA contrast

Every rendered file MUST pass `tools/lint_brand_contrast.py`:

- Body text (declared `font-size` < 24px and not `font-weight: 700+`) on its containing `--em-section--<bg>` background: ≥ 4.5:1 contrast ratio.
- Large text (declared `font-size` ≥ 24px OR `font-weight: 700+`): ≥ 3:1 contrast ratio.

The linter walks every `.em-section--*` class as a "background context" and every nested selector with a `color:` declaration as a "text context", computing the WCAG2 contrast ratio from sRGB hex pairs.

Violations fail the test with `selector X has ratio Y.YY on background Z (need ≥ 4.5)`.

---

## C10 — Backward compatibility

A plan checkpointed before this spec landed (no `enable_nav`, no `orientation`, no new component types) MUST render to a valid file with:

- `enable_nav = True` (default; navigation chrome added — *desired* outcome since this is a regression fix).
- `orientation = "horizontal"` (default; existing Timeline behaviour).
- No new component types referenced (existing 17 still resolve).

Renderer entry point MUST NOT raise on missing optional fields; Pydantic defaults handle them transparently.

---

## C11 — Browser target

The rendered file MUST work in:

- Chrome 108+
- Safari 15.4+
- Firefox 101+
- Edge 108+

This sets the floor for: `100dvh`, `IntersectionObserver`, `:focus-within`, `<details>`/`<summary>` styling, `prefers-reduced-motion`, `(hover: hover)`, CSS custom properties.

`presentation.js` already uses these features. Older browsers are out of scope.

---

## C12 — File naming

The rendered filename MUST be a sanitised version of the plan title, capped at 60 characters, with non-`[A-Za-z0-9_-]` characters replaced by `_` and stripped trailing underscores. Empty result falls back to `presentation.html` or `landing-page.html`.

This contract is unchanged from the existing `_safe_filename()` helper in both renderers.
