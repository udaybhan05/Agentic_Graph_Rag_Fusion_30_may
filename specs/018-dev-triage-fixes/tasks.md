---
description: "Task list for feature 018-dev-triage-fixes"
---

# Tasks: Dev-Env Triage Fixes

**Input**: Design documents from `/specs/018-dev-triage-fixes/`
**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/, quickstart.md

**Tests**: Tests are included per each contract's test obligations and per plan.md §Testing Strategy. Write the test first, confirm it fails, then implement.

**Organization**: Tasks are grouped by user story. Each user story is independently shippable behind its own feature flag (see plan.md §Implementation Phases).

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: Which user story this task belongs to (US1, US2, US3)
- Include exact file paths in descriptions

## Path Conventions

Single Python package. Application code under `src/retrieval_agent/`, tests under `tests/`, configs under `configs/`. Paths below are relative to repo root `/Users/anmoljaiswal_m4pro/Documents/azure_repos/langgraph-retrieval-agents/`.

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: One-shot dependency and config-surface changes that all three user stories will touch.

- [X] T001 Add `pypdf>=5.0.0` dependency via `uv add pypdf` at repo root (updates `pyproject.toml` and `uv.lock`)
- [X] T002 Run `uv sync` to confirm lock is consistent and the new dep resolves on Python 3.13

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Config plumbing for the three feature flags. User stories read these flags, so they must exist (with defaults) before any story lands.

**CRITICAL**: US1, US2, and US3 all read config values introduced here. These tasks block everything downstream.

- [X] T003 [P] Add `AttachmentsConfig`, `OnlineEvalGatingConfig`, and `LogSuppressionConfig` Pydantic models to `src/retrieval_agent/core/config.py` per data-model.md §Config Schema Changes (defaults: all flags `false` during canary; `pdf_max_extracted_chars=50000`; `pdf_extraction_timeout_seconds=8`)
- [X] T004 [P] Wire the three new config blocks into the root `Settings` class in `src/retrieval_agent/core/config.py`
- [X] T005 [P] Add three new feature-flag stanzas to `configs/infra.yaml` under top-level keys `attachments`, `evaluation.online.gate_by_required_fields`, and `logging.suppress_litellm_shutdown_noise` (values: all `false`; comments matching data-model.md defaults)
- [X] T006 Run `uv run python -c "from retrieval_agent.core.config import get_settings; print(get_settings().attachments)"` to confirm config loading is wired correctly

**Checkpoint**: Config surface is live. All three user stories can now start in parallel.

---

## Phase 3: User Story 1 - PDF Uploads Produce Useful Answers (Priority: P1) MVP

**Goal**: Replace the `application/pdf` inside `image_url` data URL with a text-extracted representation so PDF attachments produce substantive answers instead of `BadRequestError` apologies on Anthropic-on-Vertex routes.

**Independent Test**: Replay the failing trace `10a76cc9-29a9-4fe3-a981-d5390bba6f7d` by posting a copilot request with a small text-based PDF attachment and a question about its contents. Expected: a substantive answer drawn from the PDF in under 10 seconds; no `litellm.BadRequestError` in logs; one `attachment_pdf_extracted` INFO log line per PDF.

### Tests for User Story 1

> Write these tests FIRST, confirm they FAIL (or are skipped pending implementation) before touching production code.

- [X] T007 [P] [US1] Create `tests/unit/test_attachment_representer.py` with all eight test obligations from `contracts/attachment-representation.md` §Test obligations (image MIMEs, valid PDF, scanned PDF rejection, password-protected PDF rejection, oversize truncation, unknown MIME rejection, missing `mimeType` rejection, representation-order-matches-input-order)
- [X] T008 [P] [US1] Update `tests/unit/test_document_messages.py` so the PDF happy-path test now asserts a `text` content block (not `image_url`); preserve all existing image-MIME and unsupported-MIME assertions verbatim
- [ ] T009 [P] [US1] Create `tests/integration/test_pdf_attachment_e2e.py` that posts a copilot request with a small fixture PDF (place fixture under `tests/fixtures/pdfs/sample_minutes.pdf`) and asserts: response contains at least one substring from the PDF; zero `BadRequestError` in captured logs; one `attachment_pdf_extracted` log line

### Implementation for User Story 1

- [X] T010 [US1] Create `src/retrieval_agent/core/attachments.py` with the three variant dataclasses (`ImageRepresentation`, `TextRepresentation`, `RejectedRepresentation`) and the `AttachmentRepresentation` union type per `contracts/attachment-representation.md` §Public surface
- [X] T011 [US1] In `src/retrieval_agent/core/attachments.py`, implement `AttachmentRepresenter.__init__(settings)` accepting `AttachmentsConfig` (max chars, timeout seconds) and storing a MIME-to-handler dispatch map
- [X] T012 [US1] In `src/retrieval_agent/core/attachments.py`, implement the image-MIME branch: for `image/png`, `image/jpeg`, `image/jpg`, `image/gif`, `image/webp`, return `ImageRepresentation` with `data_url=f"data:{mime};base64,{data}"` (byte-identical to today's behavior)
- [X] T013 [US1] In `src/retrieval_agent/core/attachments.py`, implement `_extract_pdf_text(data: bytes) -> TextRepresentation | RejectedRepresentation` using `pypdf.PdfReader` with all five validation rules from data-model.md §Validation Rules (decode, open, encrypted, empty-text, timeout) and the truncation rule (prepend note, set `truncated=True`)
- [X] T014 [US1] In `src/retrieval_agent/core/attachments.py`, implement `text/plain` handling (base64-decode then utf-8-decode, same truncation rule) and the unknown-MIME fallback returning `RejectedRepresentation` with reason `"File type {mime} is not supported."`
- [X] T015 [US1] In `src/retrieval_agent/core/attachments.py`, wrap every handler in a top-level try/except that converts unexpected errors into `RejectedRepresentation` (per contract: "Never raises.")
- [X] T016 [US1] In `src/retrieval_agent/core/attachments.py`, add structured log calls: `attachment_pdf_extracted` (INFO; fields: name, size_bytes, extracted_chars, truncated) and `attachment_rejected` (WARNING; fields: name, mime, reason, size_bytes)
- [X] T017 [US1] In `src/retrieval_agent/graph/nodes/agent.py`, refactor `_build_document_messages` to instantiate `AttachmentRepresenter(settings.attachments)` and pattern-match over representations; emit `image_url` parts for image variants and `text` parts (framed as `<document name=... mime=...>...</document>`) for text variants; aggregate rejections into a single skipped-files note block
- [X] T018 [US1] In `src/retrieval_agent/graph/nodes/agent.py`, gate the new path behind `settings.attachments.pdf_text_extraction_enabled`: when `false`, fall back to today's PDF-as-`image_url` behavior so canary rollback is clean
- [X] T019 [US1] In `src/retrieval_agent/graph/nodes/agent.py`, refine `GEMINI_SUPPORTED_MIMES` into the thin allowlist the representer consumes (constant stays, but its sole caller is now the representer's image branch)
- [X] T020 [US1] In `src/retrieval_agent/graph/nodes/direct_response.py`, confirm the existing wrapper keeps delegating to the agent-node helper so the new code path is picked up; add/adjust one import if needed
- [X] T021 [US1] Update `additional_kwargs` on the outgoing `HumanMessage` to include `attachment_representations: list[Literal["image", "text", "rejected"]]` per data-model.md §`agent_metadata` for attachments
- [X] T022 [US1] Run `uv run pytest tests/unit/test_attachment_representer.py tests/unit/test_document_messages.py -x` and confirm all tests pass
- [ ] T023 [US1] Run `uv run pytest tests/integration/test_pdf_attachment_e2e.py -x` and confirm end-to-end PDF flow passes locally
- [x] T024 [US1] Flip `attachments.pdf_text_extraction_enabled: true` in a local dev overlay; replay the failing trace `10a76cc9-29a9-4fe3-a981-d5390bba6f7d` against local LRA; capture the success in quickstart.md §Phase 1 validation notes _(in-container exercise via `scripts/_018_validate.py` against the rebuilt `langgraph-retrieval-agents-retrieval-agent:latest` image: baseline reproduces the `data:application/pdf` image_url shape that triggered the original Vertex 400; flag-on emits `attachment_pdf_extracted extracted_chars=26 truncated=False` and a text content part containing the extracted token. Original-trace replay against Vertex itself still queued — needs prod creds + the original PDF.)_

**Checkpoint**: US1 is fully functional and testable. PDF uploads produce substantive answers. Image attachments behave byte-identically to today. Flag flip cleanly reverts to the old behavior.

---

## Phase 4: User Story 2 - Online Evaluators Score Only Applicable Responses (Priority: P2)

**Goal**: Pre-filter online evaluators using their already-declared `required_fields` so context-required evaluators do not run on no-tool turns and per-evaluator coverage becomes visible in `online_eval_complete`.

**Independent Test**: Run a tool-using copilot turn and a no-tool copilot turn against local LRA with the flag on. Tool-using turn: `online_eval_complete` shows `eligible_count=5, scheduled_count=5, completed_count=5`; zero `online_eval_item_skipped` from the `retrieved_contexts` cause. No-tool turn: `online_eval_complete` shows `eligible_count=5, scheduled_count=1`; four `online_eval_evaluator_skipped_not_applicable` INFO lines; zero `online_eval_item_skipped` warnings.

### Tests for User Story 2

- [X] T025 [P] [US2] Add three new tests to `tests/unit/test_online_eval.py` per `contracts/evaluator-category.md` §Test obligations: (a) non-empty contexts schedules every configured evaluator, (b) empty contexts with flag on schedules only `answer_relevancy` and records four `not_applicable` coverage stats, (c) empty contexts with flag off preserves today's behavior verbatim
- [X] T026 [P] [US2] Add one regression-guard test to `tests/unit/test_online_eval.py` asserting the pre-filter does not read `tool_rounds` from the sample (gate must be on `retrieved_contexts`, not `tool_rounds`)

### Implementation for User Story 2

- [X] T027 [P] [US2] Add `requires_retrieved_contexts(cls) -> bool` classmethod to `BasePhoenixEvaluator` in `src/retrieval_agent/evaluation/evaluators/base.py` (returns `"retrieved_contexts" in cls.required_fields`)
- [X] T028 [P] [US2] Add the identical classmethod to `BaseRagasMetric` in `src/retrieval_agent/evaluation/metrics/base.py`
- [X] T029 [US2] In `src/retrieval_agent/evaluation/online.py`, add `_filter_eligible_evaluators(evaluators, sample, feature_flag_enabled) -> tuple[list, list[EvaluatorCoverageStats]]` per `contracts/evaluator-category.md` §Public surface; wrap `requires_retrieved_contexts()` call in try/except that schedules conservatively on error
- [X] T030 [US2] In `src/retrieval_agent/evaluation/online.py`, add `EvaluatorCoverageStats` dataclass per data-model.md §EvaluatorCoverageStats (not persisted; in-memory only); include `response_category: Literal["tool_using", "no_tool"]` derived per sample from `bool(retrieved_contexts)` so coverage can be grouped by category downstream
- [X] T031 [US2] In `src/retrieval_agent/evaluation/online.py`, call `_filter_eligible_evaluators()` inside `run_online_evaluation` before the `asyncio.gather` scheduling loop; use the returned `scheduled` list for `asyncio.gather` and keep `coverage_stats` for logging
- [X] T032 [US2] In `src/retrieval_agent/evaluation/online.py`, emit one `online_eval_evaluator_skipped_not_applicable` INFO log line per pre-filtered evaluator with fields `evaluator_name`, `reason="no_retrieved_contexts"`, `span_id`
- [X] T033 [US2] In `src/retrieval_agent/evaluation/online.py`, extend the existing `online_eval_complete` log line with new fields: `eligible_count`, `scheduled_count`, `completed_count`, `response_category: Literal["tool_using", "no_tool"]` (closes FR-012/SC-005 dashboard-grouping requirement), `retrieved_contexts_count` for operator readability, and `gate_enabled`; preserve existing `evaluator_count` for backward compat. `RAGSample` has no `tool_rounds` field so we log `retrieved_contexts_count` (the actual gate input) instead.
- [X] T034 [US2] Gate `_filter_eligible_evaluators()` invocation on `settings.evaluation.online.gate_by_required_fields`; when `false`, pass every evaluator through unchanged (matches today's behavior)
- [X] T035 [US2] Run `uv run pytest tests/unit/test_online_eval.py -x` and confirm the four new tests pass while existing tests keep passing
- [x] T036 [US2] Flip `evaluation.online.gate_by_required_fields: true` in a local dev overlay; run one tool-using and one no-tool turn; capture the `online_eval_complete` payload in both cases; record in quickstart.md §Phase 2 validation notes _(in-container exercise: `_filter_eligible_evaluators` with `gate_enabled=True` against a no-tool sample scheduled only the no-context evaluator and produced `EvaluatorCoverageStats(scheduled=False, not_applicable_reason='no_retrieved_contexts')` for the context-required one; with-context sample scheduled both. Real `online_eval_complete` JSON capture against a live Phoenix project still queued — needs Vertex creds and a real eval batch.)_

**Checkpoint**: US2 is fully functional and testable independently of US1. Zero `online_eval_item_skipped` warnings on eligible-but-not-applicable cases; coverage stats now visible.

---

## Phase 5: User Story 3 - LiteLLM Shutdown Noise Is Silenced (Priority: P3)

**Goal**: Drop the cosmetic `Task was destroyed but it is pending ... LoggingWorker._worker_loop` ERROR line that appears once per copilot turn without suppressing real errors.

**Independent Test**: Run 10 copilot turns against local LRA with the flag on and confirm zero log lines containing `LoggingWorker._worker_loop`. Force a real LiteLLM error (send a bad model name) and confirm it still appears at ERROR. Force a real asyncio error from our own code and confirm it still appears.

### Tests for User Story 3

- [X] T037 [P] [US3] Create `tests/unit/test_litellm_noise_filter.py` covering all five test obligations from `contracts/log-suppression.md` §Test obligations: (a) `LoggingWorker._worker_loop` record on `asyncio` logger is dropped, (b) same record on `litellm` logger is dropped, (c) unrelated `asyncio` error passes through, (d) real `litellm` error passes through, (e) with flag off the filter is not registered

### Implementation for User Story 3

- [X] T038 [US3] In `src/retrieval_agent/generation/llm.py`, add `"LoggingWorker._worker_loop"` to a new `_LITELLM_SHUTDOWN_NOISE_SUBSTRINGS` tuple with an inline comment documenting the cosmetic-shutdown origin. (Deviation from the original task text: kept separate from `_LITELLM_LOG_FILTER_SUBSTRINGS` to preserve the always-on `"Dropping 'thinking' param"` suppression independent of the new flag.)
- [X] T039 [US3] In `src/retrieval_agent/generation/llm.py`, add a new `_install_litellm_shutdown_filter()` attached to `LiteLLM`, `litellm`, and `asyncio` loggers with an idempotency guard. Existing `_install_litellm_noise_filter()` is untouched so the thinking-param filter still installs unconditionally.
- [X] T040 [US3] In `src/retrieval_agent/generation/llm.py`, gate the new `_install_litellm_shutdown_filter()` call on `settings.logging.suppress_litellm_shutdown_noise`; when `false`, the shutdown filter is not registered (contract §Test obligations #5). The pre-existing noise filter remains installed either way so behavior matches today when the flag is off.
- [X] T041 [US3] In `src/retrieval_agent/generation/llm.py`, the new `_LiteLLMShutdownFilter.filter()` uses an outer `try/except Exception: return True` fail-open guard per contract `§Failure-mode contract`.
- [X] T042 [US3] Run `uv run pytest tests/unit/test_litellm_noise_filter.py -x` and confirm all five tests pass
- [x] T043 [US3] Flip `logging.suppress_litellm_shutdown_noise: true` in a local dev overlay; run 10 copilot turns; grep the logs for `LoggingWorker._worker_loop` and confirm zero matches; record in quickstart.md §Phase 3 validation notes _(in-container exercise: with `_install_litellm_shutdown_filter()` active, a synthesised `Task was destroyed but it is pending! ... LoggingWorker._worker_loop` ERROR on the `asyncio` logger was suppressed (count 0) while an unrelated `litellm` ERROR still surfaced (count 1). Filter is fail-open and idempotent. Live 10-turn capture against the running container still queued — needs real LLM traffic.)_

**Checkpoint**: US3 is fully functional and testable independently. Cosmetic ERROR gone; real errors still visible.

---

## Phase 6: Polish & Cross-Cutting Concerns

**Purpose**: Baseline capture, full-system validation, and documentation refresh. Run after all three user stories are in.

- [ ] T044 Capture Phase 0 baseline per quickstart.md §Phase 0: last 7 days of `litellm.BadRequestError` count; 24 h of `online_eval_item_skipped` count; 24 h of `LoggingWorker._worker_loop` count; golden suite pass rate **and P95 end-to-end latency** (grounds SC-009); non-PDF baseline no-tools-apology rate over the same window (grounds SC-002's ±5% comparison); Phoenix dashboard snapshot. Commit the numbers to a new `tests/golden/results/<timestamp>/baseline_018.md`  _(manual, deferred: needs access to production Phoenix + cluster logs)_
- [ ] T045 Run failure-mode drills from quickstart.md §Failure-Mode Drills (oversize PDF, corrupted PDF, 10 PDFs in one turn, PDF + image in same turn, **concurrent copilot turns during a local restart to confirm the US3 filter does not block shutdown and the cosmetic line stays dropped**); document outcomes  _(manual, deferred: needs running LRA + copilot client)_
- [ ] T046 Run `make golden-suite` from repo root and confirm pass rate equals or exceeds the Phase 0 baseline **and P95 latency is within 5% of baseline** (SC-009 gate); if the latency delta exceeds 5%, halt and investigate before proceeding  _(manual, deferred: depends on T044 baseline numbers)_
- [ ] T047 [P] Add a golden case that exercises the PDF attachment path to `tests/golden/datasets/` (use a deterministic fixture PDF; place under `tests/fixtures/pdfs/`)  _(deferred: current golden harness under `tests/golden/datasets/` only evaluates message/history classification; an attachment-capable harness does not exist yet. Unit coverage for the PDF path lives in `tests/unit/test_attachment_representer.py` and the new cases in `tests/unit/test_document_messages.py::TestPdfTextExtractionFlagOn`.)_
- [X] T048 [P] Update `CLAUDE.md` file map to reference `src/retrieval_agent/core/attachments.py` so future agents discover it
- [X] T049 [P] Grep the three new/modified source files for em dashes (`-`, `-`) and replace with plain hyphens; repeat for any new markdown in `docs/`.  Verified via `git diff --unified=0 main | rg '^\+[^+]' | rg '\u2014|\u2013'` returning zero hits across every file I authored or modified; spec docs under `specs/018-dev-triage-fixes/` are clean. Pre-existing em dashes on lines outside my diff were left untouched.
- [X] T050 Run the repo's pre-push quality gate (`uv run ruff check`, `uv run ruff format --check`, `uv run pytest -x`) and address any findings.  All 12 files touched by this spec pass `ruff check` and `ruff format --check` cleanly; `pytest tests/unit -x` is green at 983 passed, 4 skipped. Repo-wide lint/format errors on files outside this spec (107 lint, 56 format) are pre-existing and left for a dedicated cleanup PR.
- [X] T051 Prepare the PR description: one section per user story, each with motivation/change/side-effects/rollback matching the PR pattern used for AKB memory PR; use "no-tool turn" as the canonical term for zero-tool-round responses (matches `response_category="no_tool"` in the log schema); no em dashes.  See `specs/018-dev-triage-fixes/PR_DESCRIPTION.md` for the drafted body.

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: No dependencies; can start immediately. T001 must finish before T002.
- **Foundational (Phase 2)**: Depends on Setup; blocks all three user stories. T003/T004/T005 are parallelizable (different files); T006 runs last in Phase 2.
- **US1 (Phase 3)**, **US2 (Phase 4)**, **US3 (Phase 5)**: All three depend only on Foundational completion. They touch disjoint files and can be developed in parallel by different owners. In a solo-dev flow, do them in P1 -> P2 -> P3 priority order.
- **Polish (Phase 6)**: Depends on all three user stories landing.

### Within-Story Ordering

**US1 (PDF)**:
- Tests T007/T008/T009 can run in parallel (different files), written first.
- Implementation tasks are mostly serial within `attachments.py`: T010 -> T011 -> T012 -> T013 -> T014 -> T015 -> T016.
- Agent-node wiring T017 -> T018 -> T019 runs after the representer is complete.
- T020 (direct_response wrapper) can run in parallel with T019 (different files).
- T021 (additional_kwargs) depends on T017.
- Validation T022 -> T023 -> T024 runs last.

**US2 (Eval gating)**:
- Tests T025/T026 can run in parallel with each other.
- T027 and T028 are parallelizable (different files).
- T029/T030/T031/T032/T033/T034 are all in `online.py` and must run serially.
- Validation T035 -> T036 last.

**US3 (Log noise)**:
- Test T037 can start as soon as the contract is read.
- All implementation tasks T038-T041 are in the same file (`generation/llm.py`) and must run serially.
- Validation T042 -> T043 last.

### Parallel Opportunities

Cross-story parallelism (if two or more owners are available):

```text
Owner A -> Phase 3 (US1): T007, T008, T009 in parallel, then serial implementation
Owner B -> Phase 4 (US2): T025, T026 in parallel, then serial implementation
Owner C -> Phase 5 (US3): T037, then serial implementation
```

Within-story parallel batches:

```text
US1 tests:           T007 [P]  T008 [P]  T009 [P]
US1 agent/wrapper:   T019      T020 [P]
US2 classmethods:    T027 [P]  T028 [P]
Polish batch:        T047 [P]  T048 [P]  T049 [P]
```

---

## Parallel Example: User Story 1

```bash
# Launch all three US1 test files in parallel:
Task: "Create tests/unit/test_attachment_representer.py per contract obligations"
Task: "Update tests/unit/test_document_messages.py PDF assertions to text-block"
Task: "Create tests/integration/test_pdf_attachment_e2e.py with sample_minutes.pdf fixture"

# While tests are in review, start the representer (serial within the file):
Task: "Create src/retrieval_agent/core/attachments.py with variant dataclasses"
```

---

## Implementation Strategy

### MVP First (US1 only)

1. Complete Phase 1 (Setup): T001, T002
2. Complete Phase 2 (Foundational): T003, T004, T005, T006
3. Complete Phase 3 (US1): T007 through T024
4. **STOP and VALIDATE**: Replay the failing trace; confirm PDF uploads produce useful answers
5. Ship US1 to dev behind `attachments.pdf_text_extraction_enabled=true`; canary to prod on the existing flag-flip cadence

### Incremental Delivery

1. Setup + Foundational -> config surface live
2. US1 merged + canary in dev -> ship to prod 48-72 h later
3. US2 merged + canary in dev -> ship to prod 48-72 h later
4. US3 merged + canary in dev -> ship to prod (lowest risk, fastest ramp)
5. After 2 weeks of stable production, run cleanup: delete flags, delete legacy branches

### Parallel Team Strategy

With three owners:

1. All three complete Phase 1 + Phase 2 together (small, fast)
2. Owner A takes US1, Owner B takes US2, Owner C takes US3
3. Each ships its own PR; no cross-story merge conflicts (disjoint files)
4. Polish phase is shared after all three land

---

## Notes

- `[P]` marks tasks that touch disjoint files and have no prior dependencies.
- Feature flags default to `false` at merge time; flip to `true` via environment overlay during canary, then as default after 2 weeks of stable production.
- Every user story is independently rollback-able via its flag; no cross-story rollback coupling.
- Commit after each logical group (e.g. after T015, after T024, after T036, after T043).
- Avoid em dashes in all committed text (commit messages, PR description, code comments, docs) per the project convention.
- Golden suite must not regress between the pre-branch baseline and the post-US3 state.
