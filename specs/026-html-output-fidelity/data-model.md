# Data Model — HTML Skills Output Fidelity & Enrichment

All models live in `thinky_actions.skills.html_landing_pages.plan` and `thinky_actions.skills.html_presentation.plan`. Pydantic v2; `model_config = ConfigDict(extra="forbid")` everywhere; `StrictUndefined`-friendly field constraints (every field has either a default or a Field constraint). All character / count caps are enforced at validation time so a planner LLM can't slip a malformed plan past the schema.

---

## 1. PresentationPlan extension

**Module**: `src.thinky_actions.skills.html_presentation.plan`

**Existing class**: `PresentationPlan` (unchanged: `deck_title`, `skill_id`, `sections`, etc.)

**New field**:

```python
enable_nav: bool = Field(
    default=True,
    description=(
        "Render the navigation chrome (slide dots, prev/next, slide counter, "
        "PDF export, embed-detection). Default True restores the pre-flip "
        "behaviour. Set False only for embedded slide use-cases that don't "
        "want chrome on top of the embed."
    ),
)
```

**Backward compat**: existing checkpointed plans without `enable_nav` resolve to `True` (default). Renders identically to a fresh plan with chrome — which is the desired outcome since pre-flip behaviour had chrome and this spec restores it.

---

## 2. TimelineProps extension (landing pages)

**Module**: `src.thinky_actions.skills.html_landing_pages.plan`

**Existing class**: `TimelineProps` (unchanged: `eyebrow`, `headline`, `phases: list[TimelinePhase]`, etc.)

**New field**:

```python
orientation: Literal["horizontal", "vertical"] = Field(
    default="horizontal",
    description=(
        "Layout orientation. ``horizontal`` is a left-to-right step strip "
        "(default). ``vertical`` stacks steps top-to-bottom — better for "
        "narrow viewports or detail-heavy steps."
    ),
)
```

**Renderer impact**: `timeline.html.j2` template adds a single `{% if p.orientation == "vertical" %}em-timeline--vertical{% endif %}` modifier class on the outer `<div>`. CSS adds the `.em-timeline--vertical` rule (~30 LOC). No new ComponentType enum entry; no template duplication.

---

## 3. ComponentType enum extension (landing pages)

**Module**: `src.thinky_actions.skills.html_landing_pages.plan.ComponentType`

**Existing values**: `STICKY_HEADER`, `HERO_PHOTO`, `HERO_DARK`, `SECTION_HEADER`, `CARD_GRID`, `KPI_STRIP`, `BREAKER`, `TIMELINE`, `STATEMENT`, `TABS`, `DATA_TABLE`, `CHART_BLOCK`, `CTA_BANNER`, `FOOTER`, `ICON_TILE_GRID`, `FEATURE_LIST`, `RAW_HTML` (17 total).

**New values**:

```python
class ComponentType(str, Enum):
    # ... existing 17 values ...
    TESTIMONIAL_CAROUSEL = "testimonial_carousel"
    PRICING_TABLE = "pricing_table"
    FAQ_ACCORDION = "faq_accordion"
    LOGO_CLOUD = "logo_cloud"
    CALLOUT_BOX = "callout_box"
```

22 total component types after this spec.

---

## 4. New typed-component plan models (landing pages)

### 4.1 TestimonialCarouselProps

```python
class TestimonialQuote(BaseModel):
    """One testimonial card in the carousel."""
    model_config = ConfigDict(extra="forbid")

    body: str = Field(..., min_length=20, max_length=320, description="The quote text. 20-320 chars.")
    author: str = Field(..., min_length=1, max_length=80, description="Speaker's name.")
    role: str = Field(..., min_length=1, max_length=80, description="Speaker's role/title.")
    org: str | None = Field(default=None, max_length=80, description="Speaker's organisation. Optional.")


class TestimonialCarouselProps(BaseModel):
    """3-card auto-rotating testimonial strip with prev/next dots."""
    model_config = ConfigDict(extra="forbid")
    type: Literal[ComponentType.TESTIMONIAL_CAROUSEL] = ComponentType.TESTIMONIAL_CAROUSEL

    eyebrow: str | None = Field(default=None, max_length=40, description="Section eyebrow label.")
    headline: str | None = Field(default=None, max_length=120, description="Section headline.")
    quotes: list[TestimonialQuote] = Field(..., min_length=1, max_length=5)
    auto_rotate_ms: int = Field(default=6000, ge=4000, le=12000, description="Auto-rotation interval in ms. Set 0 to disable.")
```

**Auto-rotation**: CSS-only (`@keyframes em-carousel-rotate` with `animation-iteration-count: infinite`); paused by `prefers-reduced-motion: reduce`. Active-dot indicator in lime; inactive in `--em-mute`. Manual prev/next buttons override auto-rotation via `:focus-within` on the dot strip.

### 4.2 PricingTableProps

```python
class PricingTier(BaseModel):
    """One pricing column."""
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=40, description="Tier name (e.g. 'Starter').")
    price_label: str = Field(..., min_length=1, max_length=40, description="Price display ('€49 / mo' or 'Custom').")
    cadence: str | None = Field(default=None, max_length=24, description="Billing cadence ('per user / month').")
    features: list[str] = Field(..., min_length=3, max_length=7, description="3-7 feature lines.")
    cta_label: str = Field(..., min_length=1, max_length=24, description="CTA button text.")
    is_featured: bool = Field(default=False, description="Featured tier gets the lime top-accent.")


class PricingTableProps(BaseModel):
    """2-4 column pricing table with brand-faithful styling."""
    model_config = ConfigDict(extra="forbid")
    type: Literal[ComponentType.PRICING_TABLE] = ComponentType.PRICING_TABLE

    eyebrow: str | None = Field(default=None, max_length=40)
    headline: str = Field(..., min_length=1, max_length=120)
    lede: str | None = Field(default=None, max_length=280)
    tiers: list[PricingTier] = Field(..., min_length=2, max_length=4)
```

**Validator**: at most one tier may have `is_featured=True`; multiple featured tiers fails `model_validator(mode="after")`.

### 4.3 FaqAccordionProps

```python
class FaqItem(BaseModel):
    """One question/answer pair."""
    model_config = ConfigDict(extra="forbid")

    question: str = Field(..., min_length=5, max_length=200)
    answer: str = Field(..., min_length=10, max_length=800)


class FaqAccordionProps(BaseModel):
    """Accessible accordion using native <details>/<summary>; single-open mode wired by brand.js."""
    model_config = ConfigDict(extra="forbid")
    type: Literal[ComponentType.FAQ_ACCORDION] = ComponentType.FAQ_ACCORDION

    eyebrow: str | None = Field(default=None, max_length=40)
    headline: str = Field(..., min_length=1, max_length=120)
    items: list[FaqItem] = Field(..., min_length=3, max_length=12)
    single_open: bool = Field(default=True, description="If True, opening one collapses siblings.")
```

**Single-open implementation**: ~15 LOC added to `brand.js` — `document.querySelectorAll('details[data-faq-group]')` listening for `toggle` events, closing siblings when one opens. No state persisted across reloads.

### 4.4 LogoCloudProps

```python
class LogoEntry(BaseModel):
    """One logo in the cloud."""
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=80, description="Brand/sponsor name.")
    image_url: str | None = Field(default=None, description="Hosted logo URL. Either this or image_path required.")
    image_path: str | None = Field(default=None, description="Bundled-asset path. Either this or image_url required.")
    alt_text: str = Field(..., min_length=1, max_length=80, description="Required for screen readers.")

    @model_validator(mode="after")
    def _exactly_one_source(self) -> "LogoEntry":
        if bool(self.image_url) == bool(self.image_path):
            raise ValueError("Exactly one of image_url / image_path is required.")
        return self


class LogoCloudProps(BaseModel):
    """Sponsor / partner logo strip. 4-12 logos in a responsive grid."""
    model_config = ConfigDict(extra="forbid")
    type: Literal[ComponentType.LOGO_CLOUD] = ComponentType.LOGO_CLOUD

    eyebrow: str | None = Field(default=None, max_length=40)
    headline: str | None = Field(default=None, max_length=120)
    logos: list[LogoEntry] = Field(..., min_length=4, max_length=12)
    monochrome: bool = Field(default=True, description="Apply grayscale filter at rest; full-colour on hover.")
```

**Brand-safe hover**: monochrome is `filter: grayscale(1)`; on hover (in `(hover: hover)` mode), `filter: grayscale(0)`. No drop shadow, no scale, no gradient — brand-compatible.

### 4.5 CalloutBoxProps

```python
class CalloutBoxProps(BaseModel):
    """Info / caution / disclaimer card with brand-safe accent."""
    model_config = ConfigDict(extra="forbid")
    type: Literal[ComponentType.CALLOUT_BOX] = ComponentType.CALLOUT_BOX

    kind: Literal["info", "caution", "disclaimer"] = Field(..., description="Visual variant.")
    headline: str = Field(..., min_length=1, max_length=120)
    body: str = Field(..., min_length=10, max_length=600)
```

**Accent rules**:
- `info` → `border-left: 4px solid var(--em-lime)` (the lime accent says "noteworthy / positive")
- `caution` → `border-left: 4px solid var(--em-coral)` (coral is in the brand palette; signals caution)
- `disclaimer` → `border-left: 4px solid var(--em-mute)` (muted grey; signals legal / fine print)

All three keep sharp corners, flat fills, and use the existing eyebrow / body typography tokens.

---

## 5. ComponentProps discriminated union extension

**Module**: `src.thinky_actions.skills.html_landing_pages.plan`

**Existing**: `ComponentProps` is a discriminated union over `type` covering the 17 existing models.

**Extension**:

```python
ComponentProps = Annotated[
    Union[
        # ... existing 17 types ...
        TestimonialCarouselProps,
        PricingTableProps,
        FaqAccordionProps,
        LogoCloudProps,
        CalloutBoxProps,
    ],
    Field(discriminator="type"),
]
```

22 union members. Pydantic v2 picks the matching model at parse time by `type` enum value.

---

## 6. Validation rules summary

| Rule | Source | Enforced where |
|---|---|---|
| Component prop fields all have caps / lengths / counts | This data model | Pydantic Field constraints (model parse time) |
| At most one featured pricing tier | This data model | `PricingTableProps.model_validator(mode="after")` |
| Logo entries have exactly one of `image_url` / `image_path` | This data model | `LogoEntry.model_validator(mode="after")` |
| FAQ accordion has 3-12 items | This data model | `Field(min_length=3, max_length=12)` |
| TestimonialCarousel auto-rotate is in [4000, 12000] ms | This data model | `Field(ge=4000, le=12000)` |
| 11-color brand palette | Brand validator | Validator parses output `.css` for off-palette hex |
| WCAG-AA contrast | New contrast linter | `tools/lint_brand_contrast.py` over all stylesheets |
| Renderer determinism | 100-trial smoke | `tests/smoke/test_renderer_byte_identical.py` |
| Schema additivity / backward compat | Plan-level check | Manual review in PR template; no automated gate (single repo, single deployer) |

---

## 7. State transitions

This feature has no state machine. Plan models are immutable once validated; rendering is a pure function `(plan, template_library_version) -> bytes`. The motion primitives are stateless CSS animations triggered by browser at page-load. The carousel auto-rotation is CSS-only with `:focus-within` overrides for manual control.

---

## 8. Storage impact

No storage schema change. Plans serialise as JSON via Pydantic; new fields appear as additional keys; missing fields take their model defaults. GCS sidecar payloads grow by ~1-3 KB per plan that uses the new components (typical). Hot LangGraph store unchanged.

---

## 9. Telemetry impact

Three new Phoenix span attributes on every renderer span:

```
renderer.html.has_nav_chrome:        bool
renderer.html.has_brand_js:          bool
renderer.html.section_animation_count: int
```

Computed at the end of `render()` from the rendered string before write. Cost: ~3 substring searches + 1 count, sub-millisecond.
