# Spec 018: Dev-Triage Fixes (PDF uploads, eval gating, log noise)

Three unrelated findings from a triage of `ignition-internal-dev-fd2f`, each shipped behind its own feature flag that defaults to `false`. Merging this branch is a no-op until the flags are flipped in an environment overlay.

Spec artifacts: `specs/018-dev-triage-fixes/` (spec.md, plan.md, tasks.md, research.md, data-model.md, contracts/, quickstart.md).

---

## US1: PDF uploads produce useful answers (P1, HIGH)

**Motivation.** Every PDF attached through CopilotKit returns a no-tool apology because the agent ships the PDF bytes as an `image_url` content block and Vertex AI Anthropic rejects it at the transport layer with `Input should be 'image/jpeg', 'image/png', 'image/gif' or 'image/webp'`. Trace `10a76cc9-29a9-4fe3-a981-d5390bba6f7d` at 2026-04-19T19:50:00Z (`emagine Group Board Minutes February 28th. 2025.pdf`) is the canonical repro: the request fails in ~300 ms before any tool round runs, and finalize records `tool_rounds=0`, `judge_skip_reason=no_tool_rounds`. 100% reproducible.

**Change.**
- New `src/retrieval_agent/core/attachments.py` with `AttachmentRepresenter`. It converts each document to one of three variants:
  - `ImageRepresentation` (image MIMEs passed through unchanged as `image_url` blocks).
  - `TextRepresentation` (PDFs via `pypdf`; `text/plain` via decode; both with a char limit and a per-document timeout).
  - `RejectedRepresentation` (unknown/unsupported MIME, corrupt/encrypted/image-only PDFs, extraction errors, timeouts, zero-content documents). `filter()` never raises; every unhappy path produces a structured rejection.
- `src/retrieval_agent/graph/nodes/agent.py::_build_document_messages` is now a dispatcher. When `settings.attachments.pdf_text_extraction_enabled` is true, it calls a new `_build_document_messages_v2` that wraps PDF text in `<document>` blocks and emits images as `image_url`. When false, it calls the untouched legacy path. The new path also populates `additional_kwargs.attachment_representations` for downstream observability.
- Dependency added: `pypdf>=5.0.0` (locked at `6.10.2`).
- Config surface: `attachments.pdf_text_extraction_enabled`, `attachments.pdf_max_extracted_chars`, `attachments.pdf_extraction_timeout_seconds` in `core/config.py` + `configs/infra.yaml`.

**Side effects (flag on).**
- PDF turns stop generating `image_url` blocks to Vertex, eliminating the `BadRequestError` at the transport layer. Correct answers now flow through the normal tool-policy path.
- Scanned/image-only PDFs, corrupt PDFs, and documents beyond the char limit surface as a polite `RejectedRepresentation` note in the user-facing message instead of an opaque apology.
- Token footprint per PDF turn rises by the size of the extracted text (capped by `pdf_max_extracted_chars`, default 50 000 chars ~= 12.5 k tokens). Expect modest cost uplift on document-heavy sessions; quantified in the quickstart §Phase 1 validation.

**Side effects (flag off).**
- Zero runtime deltas. Legacy `_build_document_messages` path is used verbatim, including every existing test assertion.

**Rollback.** Set `attachments.pdf_text_extraction_enabled=false` and restart the LRA pods. No code change required.

**Tests.**
- `tests/unit/test_attachment_representer.py` (new, 15 cases): image passthrough, PDF extraction success, scanned/corrupt/encrypted PDFs, truncation, timeout, `text/plain` handling, unknown MIME rejection, order preservation, error resilience.
- `tests/unit/test_document_messages.py` extended with `TestPdfTextExtractionFlagOn` (4 new cases) while preserving all 27 legacy tests through a per-call `_LEGACY_CONFIG`/`_EXTRACTION_CONFIG` helper.

---

## US2: online evaluators gated by required_fields on no-tool turns (P2, MEDIUM)

**Motivation.** Every no-tool turn currently emits four `online_eval_item_skipped reason="Missing required fields: ['retrieved_contexts']"` warnings (one each for `relevance`, `hallucination`, `faithfulness`, and a fourth duplicate). Two consequences: (1) the dashboard gets systematically biased toward the two evaluators that do not need contexts (`qa`, `answer_relevancy`) because the other four produce `Failure` results that never become Phoenix annotations, and (2) the log spam makes real eval errors hard to grep.

**Change.**
- New `requires_retrieved_contexts()` classmethod on `BasePhoenixEvaluator` and `BaseRagasMetric`, derived from `required_fields` so no evaluator-specific metadata duplication is needed.
- New `EvaluatorCoverageStats` dataclass in `src/retrieval_agent/evaluation/online.py` capturing `evaluator_name`, `eligible`, `scheduled`, `completed`, `not_applicable_reason`, and `response_category: Literal["tool_using", "no_tool"]` (the turn's category is derived once from `bool(sample.retrieved_contexts)` and carried on every stat so dashboards can group by category).
- New `_filter_eligible_evaluators(evaluators, sample, gate_enabled=...)` helper. When the gate is on, context-required evaluators are dropped from the schedule on no-tool turns and logged once at INFO as `online_eval_evaluator_skipped_not_applicable`. When the gate is off, every evaluator is still scheduled (today's behavior is preserved bit-for-bit).
- `run_online_evaluation` now pre-filters Phoenix evaluators and RAGAS metrics separately, logs a `online_eval_evaluator_skipped_not_applicable` INFO per filtered item, and extends the `online_eval_complete` line with `eligible_count`, `scheduled_count`, `completed_count`, `response_category`, `retrieved_contexts_count`, and `gate_enabled`. Existing `evaluator_count` and `scores` fields are preserved for backward compatibility.
- Config surface: `evaluation.online.gate_by_required_fields` in `evaluation/config.py` + `configs/evaluation.yaml`.

**Terminology.** "no-tool turn" is the canonical term for a response with `retrieved_contexts == []` and lines up with the `response_category="no_tool"` value in the log schema. "tool-using turn" is the counterpart.

**Side effects (flag on).**
- Zero context-required evaluators are scheduled on no-tool turns, so the `online_eval_item_skipped` warning spam disappears for that root cause.
- Dashboard aggregation changes: the context-required evaluators simply do not contribute to no-tool turn scores. Downstream aggregators must group by `response_category` to avoid comparing across categories. The data-model doc captures the new fields, and the `online_eval_complete` log line carries them on every line.

**Side effects (flag off).**
- None. Every configured evaluator is scheduled as before; `EvaluatorCoverageStats.scheduled=True` for every item; the `online_eval_complete` payload gains the new fields but all existing fields are unchanged.

**Rollback.** Set `evaluation.online.gate_by_required_fields=false`; the pre-filter is bypassed and behavior matches today's verbatim.

**Tests.**
- `tests/unit/test_online_eval.py` gains `TestFilterEligibleEvaluators` (4 cases: tool-using passes through, no-tool with gate on drops context-required, no-tool with gate off preserves pre-018 behavior, and a regression guard asserting the gate never reads `tool_rounds`) and `TestRunOnlineEvaluationGating` (2 end-to-end cases on the real async path with mocked factories).

---

## US3: LiteLLM LoggingWorker shutdown noise is silenced (P3, LOW)

**Motivation.** After every copilot turn, `asyncio` logs a cosmetic ERROR matching `Task was destroyed but it is pending! task: <Task pending ... coro=<LoggingWorker._worker_loop() running at .../litellm/.../logging_worker.py:N> wait_for=<Future cancelled>> RuntimeError: Event loop is closed`. It is emitted by LiteLLM's internal logging worker after the FastAPI loop closes and carries no signal. It makes real ERROR lines harder to grep.

**Change.**
- New `_LITELLM_SHUTDOWN_NOISE_SUBSTRINGS = ("LoggingWorker._worker_loop",)` in `src/retrieval_agent/generation/llm.py`, kept separate from the pre-existing `_LITELLM_LOG_FILTER_SUBSTRINGS` so the always-on `"Dropping 'thinking' param"` suppression is not coupled to this new flag.
- New `_LiteLLMShutdownFilter` with a double `try/except` so `filter()` can never raise (fail-open).
- New `_install_litellm_shutdown_filter()` attaches the filter to the `LiteLLM`, `litellm`, and `asyncio` loggers with an idempotency guard (`asyncio` is the real origin of the `Task was destroyed` record; the LiteLLM-named loggers are belt and braces).
- Installation is gated on `settings.logging.suppress_litellm_shutdown_noise` inside `LLMGenerator._ensure_initialized()`. The pre-existing `_install_litellm_noise_filter()` call is untouched and still runs unconditionally, so the thinking-param suppression remains always-on.
- Config surface: `logging.suppress_litellm_shutdown_noise` in `core/config.py` + `configs/infra.yaml`.

**Deliberate deviation from the original T040 task text.** The task said to gate `_install_litellm_noise_filter()` wholesale. Doing that would have regressed the existing thinking-param suppression whenever the flag defaulted to `false`, so the two filters are split instead. Contract test obligation #5 (filter not registered when the flag is false) is preserved via the new, separate filter.

**Side effects (flag on).**
- The cosmetic ERROR line disappears from logs.
- Real errors from both `asyncio` and `litellm` still propagate unchanged (covered by unit tests).

**Side effects (flag off).**
- Zero deltas. Today's verbose behavior is preserved exactly.

**Rollback.** Set `logging.suppress_litellm_shutdown_noise=false` and restart the LRA pods; the cosmetic line returns. No code change required.

**Tests.**
- `tests/unit/test_litellm_noise_filter.py` (new, 9 cases across `TestLiteLLMShutdownFilter` and `TestInstallGating`): the shutdown record is dropped on both `litellm` and `asyncio` loggers, an unrelated asyncio error passes through, a real litellm error passes through, a broken record fails open, install attaches to all three loggers, install is idempotent, flag=false does not install, flag=true does install.

---

## Validation

- `uv run ruff check` on all 12 touched files: clean.
- `uv run ruff format --check` on all 12 touched files: clean.
- `uv run pytest tests/unit -x`: 983 passed, 4 skipped.

Three manual steps that need a running deployment are tracked in `specs/018-dev-triage-fixes/tasks.md` as `T023/T024` (US1 live trace replay), `T036` (US2 flag-on before/after capture), `T043` (US3 10-turn log grep), and the Phase 6 baseline/golden/drill tasks `T044/T045/T046`. They are not code-merge blockers; each is a post-merge canary step.

## Flags introduced (all default to `false`)

| Flag | Location | Effect when true |
|---|---|---|
| `attachments.pdf_text_extraction_enabled` | `configs/infra.yaml` | Route PDFs through `AttachmentRepresenter`; images unchanged |
| `attachments.pdf_max_extracted_chars` | `configs/infra.yaml` | Cap per-PDF text extraction (default 50 000) |
| `attachments.pdf_extraction_timeout_seconds` | `configs/infra.yaml` | Per-PDF extraction timeout (default 8 s) |
| `evaluation.online.gate_by_required_fields` | `configs/evaluation.yaml` | Pre-filter context-required evaluators on no-tool turns |
| `logging.suppress_litellm_shutdown_noise` | `configs/infra.yaml` | Drop the cosmetic `LoggingWorker._worker_loop` ERROR line |

## Follow-ups not in this PR

- Attachment-aware golden harness (T047 deferred).
- Phase 0 baseline capture + golden-suite latency gate (T044/T046 deferred; depend on production Phoenix access).
- Repo-wide pre-existing lint/format drift (107 ruff errors, 56 format hits) outside the files this spec touches; recommend a dedicated cleanup PR.
