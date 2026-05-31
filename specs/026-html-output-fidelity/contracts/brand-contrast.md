# Contract — Brand Contrast Linter

**Tool**: `thinky-actions/tools/lint_brand_contrast.py` (new)

**Consumers**: pre-merge CI gate, local developer workflow (`make lint-contrast`), `tests/unit/test_brand_contrast_linter.py`.

---

## L1 — Inputs

The linter MUST accept paths to one or more `.css` files. Default invocation scans both:

```
skills/html-presentation/assets/presentation.css
skills/html-landing-pages/assets/brand.css
```

CLI signature:

```
$ python tools/lint_brand_contrast.py [--css PATH]... [--strict] [--report PATH]
```

- `--css` repeatable; defaults to both stylesheets when omitted.
- `--strict` treats large-text borderline cases (≥ 3.0:1 but < 4.5:1) as failures.
- `--report` writes a JSON report to the given path; without it, output goes to stdout.

---

## L2 — Background-context resolution

For each rule of the form `.em-section--<name> { background-color: <hex>; }`, register a *background context* under the class. Recognised contexts:

| Class | Computed background |
|---|---|
| `.em-section--white` | `#FFFFFF` |
| `.em-section--cream` | `#F3F3F1` |
| `.em-section--ink` | `#383D38` |
| `.em-section--wash` | `#E4FF99` (or whatever the stylesheet declares for `--em-lime-tint-50`) |
| `.em-breaker` (non-modifier) | inherits from parent `.em-section--*`; check both `white` and `cream` cases |
| `.em-breaker--wash` | `--em-lime-tint` |
| `.em-card` (when nested in `.em-section--white`) | `--em-cream` (per brand checklist) |
| `.em-card` (when nested in `.em-section--cream`) | `--em-white` |
| `.em-section--ink .em-card` | a darker mix (the brand stylesheet uses `#2C302C` for ink-cards); resolve by reading the rule. |

Any selector inside a rule that has both a parent `.em-section--*` ancestor and a `color:` declaration is checked against the resolved parent background.

---

## L3 — Foreground-context resolution

For every selector with a `color: <value>` declaration, resolve `<value>` to an sRGB hex:

- Direct hex (`#383D38`) → use as-is.
- `var(--em-*)` → look up the token's value in the same stylesheet's `:root { … }` block.
- `rgba(255, 255, 255, 0.7)` → composite over the resolved background (αRGB alpha-blend) before measuring contrast.
- `inherit` → walk up the rule's specificity chain to the nearest concrete `color`.
- Any unresolved value → emit a `warning` (not a failure) with the unresolved selector + value.

---

## L4 — WCAG contrast computation

For each (foreground, background) pair, compute the WCAG 2.1 contrast ratio:

```
L1 = relative_luminance(lighter)
L2 = relative_luminance(darker)
ratio = (L1 + 0.05) / (L2 + 0.05)
```

`relative_luminance(rgb)` per WCAG: linearise each channel via the gamma curve, weighted sum (0.2126 R + 0.7152 G + 0.0722 B).

---

## L5 — Pass/fail thresholds

For each pair, classify the text size:

| Text size signal | Threshold |
|---|---|
| `font-size ≥ 24px` or `font-size: clamp(... , ... , ≥ 18.66px)` with `font-weight ≥ 700` | 3.0:1 (large text) |
| Otherwise | 4.5:1 (body text) |

A pair below threshold is a **failure**. The linter exits with code 1 and prints:

```
FAIL  .em-breaker__num   color=#D4FF52  bg=#FFFFFF  ratio=1.61  needed=3.00 (large text)
FAIL  .em-quote__author  color=#D4FF52  bg=#F3F3F1  ratio=1.55  needed=4.50 (body text)
```

---

## L6 — Allowlist

Some pairs are intentionally low-contrast for decorative purposes (e.g. an `::after` 1-px border accent). The linter MAY accept an allowlist file `tools/contrast_allowlist.toml`:

```toml
[[allow]]
selector = ".some-decorative-element"
reason = "Pure decoration, no text content."
```

Allowlist entries MUST cite a reason. The CI gate prints all allowlisted entries as a warning so they're visible in PR review.

This spec ships an empty allowlist. Future allowlist additions require a design-review approval per the team's brand-fidelity policy.

---

## L7 — Output formats

**Stdout** (default):
- Human-readable table; one row per pair; pass / fail / warn classifier.
- Summary line: `N pairs scanned, M failures, K warnings`.

**JSON report** (`--report PATH`):
```json
{
  "scanned": 184,
  "failures": [
    {
      "selector": ".em-breaker__num",
      "color": "#D4FF52",
      "background": "#FFFFFF",
      "ratio": 1.61,
      "needed": 3.0,
      "size_class": "large",
      "stylesheet": "skills/html-landing-pages/assets/brand.css",
      "line": 517
    }
  ],
  "warnings": [],
  "allowlisted": []
}
```

---

## L8 — Performance

The linter MUST complete in < 5 seconds wall-clock on the two stylesheets in this spec (~2000 LOC total). Implementation: pure Python; one CSS parser pass per file; in-memory contrast computation. No subprocess.

---

## L9 — Determinism

Output MUST be deterministic for a given input set. Sort failures by (stylesheet path, line number) before emitting. JSON keys in stable order. Same exit code for same input.

---

## L10 — Initial pass condition

After Track B retokens (the four offenders) the linter MUST exit code 0 with zero failures on both stylesheets. This is the gating condition for PR-1 to merge.
