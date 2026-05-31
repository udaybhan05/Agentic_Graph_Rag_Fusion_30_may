# Implementation Plan: Dev-Env Triage Fixes

**Branch**: `018-dev-triage-fixes` | **Date**: 2026-04-20 | **Spec**: [spec.md](spec.md)
**Input**: Feature specification from `/specs/018-dev-triage-fixes/spec.md`

## Summary

Three small, independently shippable fixes surfaced during a dev-env triage of the `ignition-internal-dev-fd2f` cluster. They all live in `langgraph-retrieval-agents` and they touch separate code paths.

1. **PDF uploads always fail** because the agent sends `application/pdf` inside an `image_url` data URL, which Anthropic-on-Vertex rejects with a `media_type` BadRequest. Fix: introduce a small per-MIME `AttachmentRepresenter` that returns text-extracted content for PDFs and keeps the existing `image_url` path for images.
2. **Online evaluators are silently skipped** on no-tool turns because the orchestrator schedules every evaluator and lets each one fail field validation. Fix: pre-filter at scheduling time using the `required_fields` already declared on each evaluator class, and add per-evaluator coverage stats to the existing `online_eval_complete` log line.
3. **LiteLLM emits a cosmetic shutdown ERROR** once per copilot turn (`Task was destroyed but it is pending`). Fix: add one substring entry to the existing `_LiteLLMNoiseFilter` and attach the filter to the `asyncio` logger as well.

Each fix ships behind its own config flag for instant rollback.

## Technical Context

**Language/Version**: Python 3.13+
**Primary Dependencies**: LangGraph 1.0+, LangChain Core, LiteLLM 1.83.8 (pinned; not bumped by this work), Anthropic Claude Sonnet 4.6 / Haiku 4.5 via Vertex, Pydantic v2, structlog
**New Dependency**: `pypdf>=5.0.0` (pure-Python PDF text extraction; ~200 KB; MIT)
**Storage**: N/A (no schema migrations; checkpointer state shape unchanged)
**Testing**: pytest (unit + integration), LangGraph golden suite, Phoenix online eval pipeline
**Target Platform**: Linux container (GKE), macOS (dev)
**Project Type**: Single Python package (LangGraph agent) with downstream consumers (`glass-box-be`, `glass-box-fe`, `retrieval-agent-ui`)
**Performance Goals**: PDF turn end-to-end < 10 s for typical (< 5 MB) PDFs (SC-002); no regression on tool-using or no-tool latency
**Constraints**: No SSE contract changes, no downstream code changes, each phase independently rollback-able via config flag, no library bumps
**Scale/Scope**: 1 new module (`core/attachments.py`), 5 modified files, 1 new dep, ~3 new test files, ~3 new config flags. Zero changes in any other repo.

## Constitution Check

No project constitution has been ratified (`.specify/memory/constitution.md` is the unfilled template). Proceeding under the existing engineering conventions documented in `CLAUDE.md`, prior spec patterns (notably specs `017-lean-agent-architecture` and `008-observability-eval-platform`), and the workspace `pre-push-quality-gate` rule.

Implicit gates that the design satisfies:

| Convention | Compliance |
|---|---|
| Vertical Slice Architecture | New `AttachmentRepresenter` lives in `src/retrieval_agent/core/attachments.py` next to other shared core abstractions. Eval gating change stays inside the existing `evaluation/` slice. Log filter change stays inside the existing `generation/` slice. |
| No silent failures | Every reject path produces a user-visible reason; every dropped log line is bounded by an explicit substring; every skipped evaluator is logged at INFO with a structured reason. |
| Feature flags for risky changes | Each user story has its own `bool` flag (defaults to `false` during canary, flipped to `true` after validation). |
| No new infrastructure | All changes are in-process. The existing `pdf-converter` cluster service is intentionally not integrated yet (kept as a planning option for later fidelity work). |
| No em dashes in committed text | Followed throughout this spec, plan, contracts, research, quickstart, and the eventual commit messages. |

## Project Structure

### Documentation (this feature)

```text
specs/018-dev-triage-fixes/
├── plan.md                       # This file
├── spec.md                       # Feature specification (already authored)
├── research.md                   # Phase 0: R1-R3 decisions with rationale
├── data-model.md                 # Phase 1: entities, state deltas, validation, observability
├── quickstart.md                 # Phase 1: per-phase validation and rollback runbook
├── contracts/
│   ├── attachment-representation.md
│   ├── evaluator-category.md
│   └── log-suppression.md
├── checklists/
│   └── requirements.md           # (already authored by /speckit.specify)
└── tasks.md                      # Phase 2 output (NOT created by /speckit.plan)
```

### Source Code (this repo)

```text
src/retrieval_agent/
├── core/
│   ├── attachments.py                          # NEW: AttachmentRepresenter + variant types (US-1)
│   ├── config.py                               # MODIFIED: add Attachments / EvalGating / LogSuppression config blocks
│   └── messages.py                             # UNCHANGED (the user's triage note pointed here, but research showed it builds AI-side text only, not user-side multimodal blocks)
├── graph/nodes/
│   ├── agent.py                                # MODIFIED: _build_document_messages now delegates to AttachmentRepresenter; GEMINI_SUPPORTED_MIMES becomes a thin allowlist used by the representer
│   └── direct_response.py                      # MODIFIED: same delegation (the wrapper already re-exports the agent helper)
├── evaluation/
│   ├── evaluators/base.py                      # MODIFIED: add classmethod requires_retrieved_contexts() (US-2)
│   ├── metrics/base.py                         # MODIFIED: same classmethod (US-2)
│   └── online.py                               # MODIFIED: add _filter_eligible_evaluators(); extend online_eval_complete log line
├── generation/llm.py                           # MODIFIED: add LoggingWorker._worker_loop substring; attach filter to asyncio logger (US-3)

configs/
└── infra.yaml                                  # MODIFIED: add three feature-flag blocks (attachments, evaluation.online.gate_by_required_fields, logging.suppress_litellm_shutdown_noise)

tests/
├── unit/
│   ├── test_attachment_representer.py          # NEW: per-MIME representation, rejections, truncation (US-1)
│   ├── test_document_messages.py               # MODIFIED: PDF assertions updated for text-block representation; image assertions unchanged
│   ├── test_online_eval.py                     # MODIFIED: add three new tests for the gating contract (US-2)
│   └── test_litellm_noise_filter.py            # NEW: filter substring + asyncio attachment + fail-open (US-3)
└── integration/
    └── test_pdf_attachment_e2e.py              # NEW: copilot endpoint with PDF attachment, end-to-end (US-1)

pyproject.toml                                  # MODIFIED via `uv add pypdf`
uv.lock                                         # REGENERATED by uv

docs/
└── (no changes; CLAUDE.md gets a one-line file-map nudge if any path changes)
```

### Downstream Repos (zero changes)

```text
glass-box-be/                                   # UNCHANGED - SSE contract preserved
glass-box-fe/                                   # UNCHANGED - frontend PDF-attachment UI is unaffected
retrieval-agent-ui/                             # UNCHANGED - SSE contract preserved
thinky-proxy/                                   # UNCHANGED - header pass-through
agentic-knowledge-base/                         # UNCHANGED - LRA is its consumer; AKB-side fixes are tracked separately
common-infrastructure/                          # UNCHANGED - no K8s manifest changes in this PR
```

**Structure Decision**: All changes confined to `src/retrieval_agent/` plus one new dependency. Zero K8s, image, or downstream changes. The user-visible behavior change (PDF uploads now produce useful answers) is shipped behind a flag so the new code path can be enabled progressively.

## Implementation Phases

### Phase 0: Baseline Capture

**Purpose**: Establish "before" measurements so any regression after rollout is detectable.

- Capture last 7 days of PDF `BadRequestError` count from dev logs.
- Capture last 24 h of `online_eval_item_skipped` count broken down by evaluator name.
- Capture last 24 h of `LoggingWorker._worker_loop` ERROR count.
- Run `make golden-suite`; record pass rate and latency percentiles.
- Snapshot Phoenix per-evaluator average scores on the dev project.

No code changes. Detailed steps in [quickstart.md](quickstart.md) §Phase 0.

### Phase 1: PDF Text Extraction (US-1, P1)

**Goal**: Make PDF uploads produce useful answers instead of `BadRequestError` apologies.

**Changes**:

1. Add `pypdf` via `uv add pypdf`.
2. Create `src/retrieval_agent/core/attachments.py` per [contracts/attachment-representation.md](contracts/attachment-representation.md).
3. Refactor `_build_document_messages` in `agent.py` (and the thin wrapper in `direct_response.py`) to delegate to `AttachmentRepresenter`.
4. Add `attachments` config block to `core/config.py` and `configs/infra.yaml` (flag `pdf_text_extraction_enabled`, max-chars, timeout).
5. Add unit tests in `test_attachment_representer.py` per the contract's eight test obligations.
6. Update `test_document_messages.py` so the PDF case asserts the new text-block representation; keep image assertions unchanged.
7. Add `test_pdf_attachment_e2e.py` integration test that posts a copilot request with a small PDF and asserts the response contains content from the PDF.

**Validation** (full procedure in [quickstart.md](quickstart.md) §Phase 1):

- Replay the failing trace `10a76cc9-29a9-4fe3-a981-d5390bba6f7d`; expect a substantive answer in under 10 s.
- Negative cases (scanned PDF, password-protected PDF) produce clear one-sentence rejections.
- Image attachments behave byte-identically to today.
- Golden suite pass rate ≥ baseline.

**Rollback**: Flip `attachments.pdf_text_extraction_enabled=false`. Behavior reverts to today's `image_url` representation for PDFs (and the `BadRequestError` returns).

### Phase 2: Online Evaluator Gating (US-2, P2)

**Goal**: Stop the per-turn `online_eval_item_skipped` spam and add per-evaluator coverage observability.

**Changes**:

1. Add `requires_retrieved_contexts()` classmethod to `BasePhoenixEvaluator` and `BaseRagasMetric`.
2. Add `_filter_eligible_evaluators()` in `online.py` per [contracts/evaluator-category.md](contracts/evaluator-category.md).
3. Extend `online_eval_complete` log line with `eligible_count`, `scheduled_count`, `completed_count`. Preserve existing `evaluator_count` field for backward compatibility.
4. Add `online_eval_evaluator_skipped_not_applicable` INFO log line for pre-filtered evaluators.
5. Add `evaluation.online.gate_by_required_fields` flag to `core/config.py` and `configs/infra.yaml`.
6. Add three unit tests in `test_online_eval.py` per the contract's six test obligations.

**Validation** (full procedure in [quickstart.md](quickstart.md) §Phase 2):

- Tool-using turn: zero `online_eval_item_skipped` from missing-context cause; coverage shows all eligible evaluators scheduled.
- No-tool turn: zero `online_eval_item_skipped`; coverage shows the four context-required evaluators marked `not_applicable`; `answer_relevancy` runs.
- Phoenix dashboard scores move only by statistical noise vs Phase 0 baseline.

**Rollback**: Flip `evaluation.online.gate_by_required_fields=false`. Old "schedule everything" behavior returns; warning spam returns.

### Phase 3: LiteLLM Cosmetic Log Noise (US-3, P3)

**Goal**: Drop the cosmetic `Task was destroyed but it is pending` ERROR per copilot turn without suppressing real errors.

**Changes**:

1. Add `"LoggingWorker._worker_loop"` to `_LITELLM_LOG_FILTER_SUBSTRINGS` in `generation/llm.py`.
2. Extend `_install_litellm_noise_filter()` to also attach the filter to `logging.getLogger("asyncio")`.
3. Add `logging.suppress_litellm_shutdown_noise` flag to `core/config.py` and `configs/infra.yaml`. The filter installation is gated on this flag.
4. Add unit tests in new `test_litellm_noise_filter.py` per the contract's five test obligations.

**Validation** (full procedure in [quickstart.md](quickstart.md) §Phase 3):

- 10 copilot turns produce zero `LoggingWorker._worker_loop` lines.
- A genuine LiteLLM error (forced via bad model name) still appears at ERROR.
- A genuine asyncio error from our own code still appears.

**Rollback**: Flip `logging.suppress_litellm_shutdown_noise=false`. The cosmetic ERROR returns.

### Phase 4: Cleanup (after 2 weeks of production stability)

**Purpose**: Retire the feature flags once each phase is proven safe.

- Remove `attachments.pdf_text_extraction_enabled` flag (always on).
- Remove `evaluation.online.gate_by_required_fields` flag (always on).
- Remove `logging.suppress_litellm_shutdown_noise` flag (always on).
- Remove the legacy code paths (the old PDF-as-image branch in `_build_document_messages`; the unconditional schedule-all in `online.py`).
- Update `CLAUDE.md` file map if `core/attachments.py` warrants a mention.

## Files Changed Summary

### New (5 files)

| File | Purpose | ~Lines |
|---|---|---|
| `src/retrieval_agent/core/attachments.py` | `AttachmentRepresenter` + variants | ~180 |
| `tests/unit/test_attachment_representer.py` | Per-MIME representation, rejections, truncation | ~220 |
| `tests/integration/test_pdf_attachment_e2e.py` | Copilot endpoint with a real PDF | ~120 |
| `tests/unit/test_litellm_noise_filter.py` | Substring + asyncio + fail-open | ~80 |
| `specs/018-dev-triage-fixes/research.md` etc. | Planning artifacts (this PR) | n/a |

### Modified (~8 files)

| File | Change | ~Lines |
|---|---|---|
| `src/retrieval_agent/graph/nodes/agent.py` | Delegate `_build_document_messages` to representer; thin allowlist | ~80 |
| `src/retrieval_agent/graph/nodes/direct_response.py` | Same delegation through the existing wrapper | ~5 |
| `src/retrieval_agent/evaluation/evaluators/base.py` | Add `requires_retrieved_contexts()` classmethod | ~5 |
| `src/retrieval_agent/evaluation/metrics/base.py` | Same | ~5 |
| `src/retrieval_agent/evaluation/online.py` | `_filter_eligible_evaluators()` + extended `online_eval_complete` | ~70 |
| `src/retrieval_agent/generation/llm.py` | New substring; asyncio logger attachment | ~10 |
| `src/retrieval_agent/core/config.py` | Three new config blocks | ~40 |
| `configs/infra.yaml` | Three new feature-flag stanzas | ~20 |
| `tests/unit/test_document_messages.py` | PDF case asserts text-block representation | ~30 |
| `tests/unit/test_online_eval.py` | Three new gating tests | ~80 |

### Generated

| File | Purpose |
|---|---|
| `pyproject.toml` | Adds `pypdf>=5.0.0` (via `uv add`) |
| `uv.lock` | Regenerated |

## Cross-Repo Impact

| Repo | Impact | Action Required |
|---|---|---|
| `glass-box-be` | None | None - SSE event contract unchanged |
| `glass-box-fe` | None | None - AG-UI event types preserved; PDF-upload UI is unaffected |
| `retrieval-agent-ui` | None | None - SSE contract preserved |
| `thinky-proxy` | None | None - proxy is header pass-through |
| `personal-mini-rag` | None | None - separate system, not an LRA consumer |
| `agentic-knowledge-base` | None | None - LRA consumes AKB; AKB-side fixes are tracked in a separate PR |
| `document-extractor` | None | None - orthogonal service; the in-process `pypdf` path does not invoke it |
| `inference-service` | None | None |
| `common-infrastructure` | None | None - no K8s manifest, image, or env changes |

## Risks and Mitigations

| Risk | Impact | Likelihood | Mitigation |
|---|---|---|---|
| `pypdf` extracts garbage on a real-world PDF (e.g. unusual font subsetting) | User gets an answer based on garbled text | Medium | Integration test uses a representative PDF; rejection path with a clear reason for empty extraction; user can retry by pasting content directly |
| Scanned-only PDFs become a worse experience (silent today, rejected tomorrow) | Some users see a rejection where today they saw an apology | Low | The new rejection text explicitly tells them why and what to do; net usability win because the apology was indistinguishable from a model failure |
| Pre-filter accidentally drops an evaluator that should have run | Phoenix scores look anomalously high or low | Low | Unit test asserts that with non-empty contexts, every evaluator is scheduled; failure-mode guard schedules conservatively when `requires_retrieved_contexts()` raises |
| Substring filter swallows a real LiteLLM error that happens to contain "LoggingWorker" | A real error gets hidden | Very Low | Substring is precise (`LoggingWorker._worker_loop`, the worker's internal method name); unit test forces a real LiteLLM error and asserts it survives |
| `pypdf` version regresses extraction quality on a future bump | Future maintainers see flaky tests | Low | Version pinned via `uv add`; integration test uses a deterministic fixture PDF |
| Truncation cuts mid-sentence on long PDFs | Model answer is incomplete | Medium | Truncation note prepended; default 50,000 chars covers most board minutes; flag-tunable per environment |
| Flag-default flip lands at the same time as a Phoenix evaluator change elsewhere | Confounded observability | Low | Phase 0 baseline capture lets us isolate; canary flag rollout is sequenced (Phase 1 → 2 → 3, not parallel) |

## Migration Strategy

### Sequence

1. **Phase 0** (Day 1): Baseline capture. No code changes.
2. **Phase 1** (Days 2-4): PDF representer. Ship behind flag. Canary in dev for 24 h. Validate with the failing trace replay. Promote to 100% in dev. Hold one week before production.
3. **Phase 2** (Days 5-7): Eval gating. Ship behind flag. Canary in dev for 24 h. Compare dashboard against Phase 0 snapshot. Promote.
4. **Phase 3** (Day 8): Log noise. Ship behind flag. Canary in dev for 1 h (low risk). Promote.
5. **Phases 1-3 production rollout** (Week 2): Sequential, one phase per day, each at 5% → 25% → 100%.
6. **Phase 4 cleanup** (Week 4+): Remove flags after 2 weeks of stable production.

### Rollback

- Each phase has an independent config flag; flipping restores prior behavior without redeployment.
- No data migrations; rollback is purely behavioral.
- Detailed per-phase rollback steps in [quickstart.md](quickstart.md).

## Observability & Metrics

New structured log lines:

| Event | Severity | Phase introduced |
|---|---|---|
| `attachment_pdf_extracted` | INFO | 1 |
| `attachment_rejected` | WARNING | 1 |
| `online_eval_evaluator_skipped_not_applicable` | INFO | 2 |

Extended fields on existing `online_eval_complete` log line: `eligible_count`, `scheduled_count`, `completed_count`. Existing `evaluator_count` preserved.

No new Phoenix span attributes. No new metrics endpoints.

Dashboard guidance for operators:

- After Phase 1: a steady-state count of `litellm.BadRequestError` with `media_type` should drop to zero.
- After Phase 2: per-evaluator coverage should be meaningfully greater than zero for `answer_relevancy` on no-tool turns; the four context-required evaluators should still hit ~100% coverage on tool-using turns.
- After Phase 3: ERROR-severity log volume should drop by approximately one line per copilot turn.

## Testing Strategy

### Unit

- `test_attachment_representer.py` per the contract's eight obligations.
- `test_online_eval.py` extended with three new tests for the gating contract.
- `test_litellm_noise_filter.py` per the contract's five obligations.

### Integration

- `test_pdf_attachment_e2e.py`: end-to-end copilot turn with a small fixture PDF; asserts the response contains content from the PDF and that no `BadRequestError` was raised.

### Golden

- Existing 16 golden cases must continue to pass.
- One new golden case added that exercises the PDF attachment path against a recorded trace.

### Manual

- Replay the failing trace `10a76cc9-29a9-4fe3-a981-d5390bba6f7d` against the deployed fix.
- Walk through the four failure-mode drills in [quickstart.md](quickstart.md) §Failure-Mode Drills.

## Complexity Tracking

No constitution violations (no constitution exists). The work is net negative complexity: it adds one small module and three small classmethods, replaces a brittle "one constant for all MIMEs" pattern with a per-MIME registry, and removes the silent-failure pattern in online eval. It does not add any new infrastructure, services, or library dependencies beyond the one ~200 KB pure-Python `pypdf`.

## Open Questions

None - all clarifications resolved during research (see [research.md](research.md) §Open Items per decision; the open items are task-time implementation details, not design questions).
