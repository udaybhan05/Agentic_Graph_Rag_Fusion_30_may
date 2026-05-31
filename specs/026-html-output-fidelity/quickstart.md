# Quickstart — HTML Skills Output Fidelity & Enrichment

Developer workflow for picking up any of Tracks A-E. Assumes you're working in
`thinky-actions/` and have `uv` available.

---

## Prereqs

```bash
cd /Users/anmoljaiswal_m4pro/Documents/azure_repos/thinky-actions
uv sync                       # install Python deps
make test                     # baseline — should be green before you start
```

---

## Render a fixture locally

The renderers are pure Python and can be exercised without standing up the full skill-execution stack:

```bash
uv run python -c "
import asyncio, json
from pathlib import Path
from thinky_actions.skills.html_presentation.renderer import render

plan = json.loads(Path('tests/fixtures/golden_plans/presentation_full.json').read_text())
result = asyncio.run(render(
    plan,
    output_dir=Path('/tmp/render_out'),
    skill_dir=Path('skills/html-presentation'),
))
print(result['primary_path'])
"
open /tmp/render_out/*.html
```

For landing pages: replace `html_presentation` with `html_landing_pages` and pick a fixture under `tests/fixtures/golden_plans/landing_*.json`.

---

## Inspect output for chrome / motion / contrast

After opening the rendered file in a browser, the regression you're verifying lands in three layers:

### 1. Navigation chrome (presentation only)

- Slide dot indicators on the right edge — clickable, navigate to the corresponding slide.
- Prev / next arrow buttons at the bottom-right.
- Slide counter (e.g. "3 / 7") at bottom-left.
- "Export PDF" button top-right; click → multi-page PDF download.
- Try Left / Right arrow keys → advance / reverse.
- Resize the window to laptop width → no layout breakage.
- Open the file in MS Teams or any iframe → script flips an `is-embedded` class for layout adjustment.

### 2. Motion (both skills, after Track D)

- On page-load, sections fade-up with a staggered delay (~80ms per section).
- Hover a card → lime accent line slides in along the top.
- Hover a CTA button → eyebrow underline appears.
- Set OS / browser to "reduce motion" → all of the above are static.

### 3. Contrast (both skills, after Track B)

```bash
uv run python tools/lint_brand_contrast.py
# or
make lint-contrast
```

Expected post-Track-B: exit code 0, "0 failures, 0 warnings". Pre-Track-B: 4 failures
(`em-breaker__num`, `em-breaker__tag`, `em-header__nav a[aria-current]`, `em-quote__author`).

Drill into a single CSS file:

```bash
uv run python tools/lint_brand_contrast.py --css skills/html-presentation/assets/presentation.css --report /tmp/contrast.json
jq '.failures' /tmp/contrast.json
```

---

## Run the brand validator

The Node-based brand validator stays unchanged:

```bash
make brand-validate FIXTURE=/tmp/render_out/*.html
```

Expected: exit code 0, all rules pass. If it fails on any change made in this spec, that's a regression — investigate before merging.

---

## Test a new typed component (Track E)

After adding a new component (e.g. `TestimonialCarouselProps`):

```bash
# Plan-shape unit tests
uv run pytest tests/unit/test_html_landing_pages_components.py::TestTestimonialCarousel -v

# Render-level unit test (uses an inline plan, snapshots the rendered HTML)
uv run pytest tests/unit/test_html_landing_pages_renderer.py::test_renders_testimonial_carousel -v

# Contrast lint
make lint-contrast

# Brand validator on a generated fixture
make brand-validate FIXTURE=tests/fixtures/golden_html/testimonial_carousel_demo.html
```

Then add the component to the comprehensive determinism plan:

```bash
# tests/fixtures/golden_plans/landing_full.json — add a section using the new type
uv run pytest tests/smoke/test_renderer_byte_identical.py -v
```

100-trial byte-identical run; failure prints the first byte offset of divergence.

---

## Verify the planner directive (Track C)

```bash
# Generate 10 landing pages from the canned brief corpus; assert directive invariants.
uv run pytest tests/unit/test_planner_aesthetic_directive.py -v
```

Edit `skills/html-landing-pages/SKILL.md` to tune the directive copy; re-run. The
test stubs the LLM call with a deterministic cassette; if you've changed the
prompt path in `planner.py`, regenerate the cassette:

```bash
uv run python scripts/regenerate_planner_cassette.py --pages 10 --skill html-landing-pages
```

Cassette regeneration requires a real LLM call; do it once per directive change,
review the output for variety, then commit.

---

## Common gotchas

- **`StrictUndefined` template error**: a Jinja template referenced a prop that's
  missing from the Pydantic model. Fix: add the field to the prop model or remove
  the template reference. Don't add a defensive `default('')` filter — the model
  is the contract.
- **Brand validator failure on hover**: hover `:hover` styles use `transform`,
  `opacity`, or `border-color` only. Anything else (e.g. `box-shadow`) violates
  the static-elements rule.
- **Determinism failure on a new component**: most common cause is a Python
  `set()` iteration leaking into rendered output. Use `sorted()` everywhere.
- **`prefers-reduced-motion` test failure**: the rendered file is missing the
  `@media (prefers-reduced-motion: reduce)` block. Check the brand stylesheet —
  the reset block must list every selector that introduces an animation or
  transition; missing one is a regression.

---

## Suggested PR sequencing

| Step | Command | Pass condition |
|---|---|---|
| 1. Implement Track A + B (PR-1) | `git checkout -b feat/html-output-fidelity-pr1` | code change |
| 2. Render a fixture, eyeball | `make render-fixture` | nav chrome present, contrast passes |
| 3. Run unit tests | `make test` | 100% pass |
| 4. Run contrast linter | `make lint-contrast` | 0 failures |
| 5. Run brand validator | `make brand-validate` | 0 failures |
| 6. Run determinism smoke | `make test-smoke` | 100/100 byte-identical |
| 7. Open PR-1 | `gh pr create` | `feat(html-skills): restore nav chrome + JS bundle + contrast retoken (specs 026 Tracks A+B)` |

Repeat for PR-2 (Track C), PR-3 (Track D), PR-4 (Track E), each gated on the
prior PR landing. Mark each PR with `Closes #US<n>` for the matching user story.

---

## Where to read more

- `spec.md` — what we're building and why.
- `plan.md` — high-level approach and structure.
- `research.md` — design decisions log (motion, PDF export, contrast strategy, …).
- `data-model.md` — Pydantic plan models for the 5 new components.
- `contracts/renderer-output.md` — every rendered file's invariants (regression-test source).
- `contracts/brand-contrast.md` — the linter's behaviour spec.
- `contracts/planner-aesthetic-directive.md` — the SKILL.md directive contract.
- `tasks.md` — concrete task-by-task implementation plan (after `/speckit.tasks` runs).
