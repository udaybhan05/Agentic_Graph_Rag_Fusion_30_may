# Quickstart: Dev-Env Triage Fixes

**Branch**: `018-dev-triage-fixes`
**Date**: 2026-04-20
**Phase**: Phase 1 (Design & Contracts)

This document walks through what an operator does to validate each phase as it ships, and how to roll back if needed. Each phase is independent of the others and can be enabled, validated, or rolled back without touching the rest.

---

## Phase 0: Baseline Capture

**Purpose**: Establish "before" measurements so any post-rollout regression is detectable.

### Steps

1. **PDF failure rate**: query the last 7 days of LRA logs in the dev environment for `litellm.BadRequestError` with `media_type` in the message. Record the count and the per-day distribution.
2. **Eval skip noise**: query the last 24 h of LRA logs for `online_eval_item_skipped` with `Missing required fields: ['retrieved_contexts']`. Count occurrences per evaluator name.
3. **LiteLLM cosmetic noise**: query the last 24 h of LRA logs for `LoggingWorker._worker_loop`. Record the count.
4. **Golden suite baseline**: run `make golden-suite` from the LRA repo root on a clean checkout of the merge base. Capture pass rate and latency percentiles.
5. **Phoenix dashboard snapshot**: take a screenshot of the per-evaluator average scores on the dev project for the last 24 h.

### Outputs

- `tests/golden/results/<timestamp>/baseline_018.md` (manually authored from steps above)

---

## Phase 1: PDF Text Extraction (US-1, P1)

**Purpose**: Make PDF uploads produce useful answers instead of "no tools" apologies.

### Pre-flight

- `pypdf` dependency added via `uv add pypdf` and committed.
- `attachments.pdf_text_extraction_enabled: false` in `configs/infra.yaml` (canary default).
- New unit tests in `tests/unit/test_attachment_representer.py` and updated `tests/unit/test_document_messages.py` all pass.

### Enable

Set `attachments.pdf_text_extraction_enabled: true` in the dev environment. Restart the LRA dev pods.

### Validate

1. **Replay the failing trace.** Submit a request with the attachment named `emagine Group Board Minutes February 28th. 2025.pdf` and a question like "What were the action items from the February board meeting?". Expected outcome: a substantive answer that names at least one action item from the document. The response time should be under 10 seconds end-to-end.
2. **Check logs.** Confirm one `attachment_pdf_extracted` log line with `truncated=false`, no `litellm.BadRequestError`.
3. **Negative case - scanned PDF.** Submit a request with a known scanned-only PDF. Expected: a clear one-sentence rejection telling the user it is image-only, not the generic apology.
4. **Negative case - password-protected PDF.** Same but with an encrypted PDF. Expected: a clear one-sentence rejection.
5. **Image regression.** Submit a request with a PNG attachment. Expected: identical behavior to today (image_url block, model sees the image).
6. **Golden suite.** Run `make golden-suite`. Expected: pass rate equals or exceeds Phase 0 baseline.

### Rollback

Set `attachments.pdf_text_extraction_enabled: false` in the dev environment and restart pods. Behavior reverts to today's `image_url` representation for PDFs (and the `BadRequestError` returns). No code change required.

---

## Phase 2: Online Evaluator Gating (US-2, P2)

**Purpose**: Stop emitting `online_eval_item_skipped` warnings for not-applicable evaluator/response-type combinations, and make per-evaluator coverage visible in `online_eval_complete`.

### Pre-flight

- `evaluation.online.gate_by_required_fields: false` in `configs/infra.yaml` (canary default).
- New unit tests in `tests/unit/test_online_eval.py` covering the three feature-flag states all pass.
- Coverage stats are visible in local dev runs.

### Enable

Set `evaluation.online.gate_by_required_fields: true` in the dev environment. Restart the LRA dev pods.

### Validate

1. **Run a tool-using turn.** Submit any normal RAG question. Expected: `online_eval_complete` log line shows `eligible_count=5, scheduled_count=5, completed_count=5` (assuming default config). Zero `online_eval_item_skipped` from the missing-context cause.
2. **Run a no-tool turn.** Submit a pure greeting (e.g. "hi"). Expected: `online_eval_complete` shows `eligible_count=5, scheduled_count=1, completed_count=1`. Four `online_eval_evaluator_skipped_not_applicable` log lines at INFO with `reason="no_retrieved_contexts"`. Zero `online_eval_item_skipped` warnings.
3. **Phoenix scores.** Compare 24 h of per-evaluator averages against the Phase 0 baseline. Expected: `relevance`, `hallucination`, `qa`, `faithfulness` averages move only by their statistical noise (no systematic shift). `answer_relevancy` average is unchanged.
4. **Coverage observability.** Aggregate `online_eval_complete.scheduled_count` over a day and divide by `online_eval_complete.eligible_count`. Expected: per-evaluator coverage is computable and matches the expected response-type mix on the dataset.

### Rollback

Set `evaluation.online.gate_by_required_fields: false` and restart pods. Old "schedule everything" behavior returns; warnings come back. No code change required.

---

## Phase 3: LiteLLM Cosmetic Log Noise (US-3, P3)

**Purpose**: Drop the cosmetic "Task was destroyed but it is pending" ERROR line that appears once per copilot turn.

### Pre-flight

- `logging.suppress_litellm_shutdown_noise: false` in `configs/infra.yaml` (canary default).
- New unit tests in `tests/unit/test_litellm_noise_filter.py` covering the five contract cases all pass.

### Enable

Set `logging.suppress_litellm_shutdown_noise: true` in the dev environment. Restart the LRA dev pods.

### Validate

1. **Run 10 copilot turns.** Confirm zero log lines containing `LoggingWorker._worker_loop` over the same window.
2. **Force a real LiteLLM error.** Send a request that violates a parameter (e.g. unrecognized model name). Expected: the genuine error still appears at ERROR severity. Filter does not over-match.
3. **Force a real asyncio error in our code.** Add a temporary `asyncio.create_task(broken_coro())` in a test fixture, run, confirm the resulting "Task exception was never retrieved" line still appears. Then revert the test fixture.
4. **`grep ERROR` on a clean run.** Confirm the only ERROR lines remaining come from genuine application paths.

### Rollback

Set `logging.suppress_litellm_shutdown_noise: false` and restart pods. The cosmetic ERROR returns. No code change required.

---

## Promotion to Production

For each phase independently:

1. **Day 0**: merge to `main` with the flag default `false`. No behavioral change.
2. **Day 0 afternoon**: enable the flag in the dev environment overlay. Run validation steps above.
3. **Day 1 morning**: enable the flag for 5% of production traffic (where applicable; for dev-only fixes like log noise this step is skipped).
4. **Day 1 evening**: ramp to 25% if green.
5. **Day 2**: ramp to 100% if all signals green.
6. **Day 2-14**: monitor; rollback by flipping the flag if any regression appears.
7. **Day 15+**: flip the default to `true` in code. Flag remains in place for emergency rollback.
8. **Day 30+**: remove the flag entirely once confidence is high.

---

## Failure-Mode Drills (one-time)

Before promoting Phase 1 to production, run these drills in dev:

| Drill | Expected outcome |
|---|---|
| Submit an oversize PDF (~50 MB) | Rejection with clear reason; no LRA pod OOMKill |
| Submit a corrupted PDF (random bytes with `application/pdf` MIME) | Rejection with clear reason |
| Submit 10 PDF attachments in one turn | All processed; total response time stays under SC-002's 10 s budget |
| Submit a PDF and an image in the same turn | Both represented correctly; image goes to `image_url`, PDF goes to text block |

---

## Local Docker Validation Log (2026-04-20)

End-to-end exercise of the rebuilt `langgraph-retrieval-agents-retrieval-agent:latest` image against the seeded local stack (AKB, Weaviate, Neo4j, Postgres, Phoenix, document-extractor, inference-service all healthy via `docker compose ls`). Run via `scripts/_018_validate.py` copied into the container; full transcript captured in agent session.

### Setup

1. `docker compose build retrieval-agent` (16.8 s; image digest `sha256:0e37e7...`).
2. `docker compose up -d retrieval-agent` -> `status: healthy` after ~60 s; `/api/internal/health` reports `agent.status=running`, `knowledge_base.connected=true`, `postgres.connected=true`.
3. Code-presence check inside container: `/app/src/retrieval_agent/core/attachments.py` ships, `AttachmentRepresenter` imports, all three settings fields are reachable with the expected `False` defaults.

### Baseline run (all flags off)

- US-1: `_build_document_messages` for an `application/pdf` doc emits a `image_url` content part with `data:application/pdf;base64,...`. Reproduces the original Vertex `media_type` 400 input shape exactly.
- US-2: `_filter_eligible_evaluators(..., gate_enabled=False)` schedules every evaluator and emits stats with `scheduled=True` for all entries (pre-018 behaviour preserved).
- US-3: `_LiteLLMShutdownFilter` not installed: synthetic `LoggingWorker._worker_loop` `ERROR` on the `asyncio` logger and an unrelated `litellm` provider error both pass through (counts: noisy=1, unrelated=1).

### Flags-on run (`ATTACHMENTS__PDF_TEXT_EXTRACTION_ENABLED=true`, `LOGGING__SUPPRESS_LITELLM_SHUTDOWN_NOISE=true`)

- US-1: hand-crafted single-page PDF with extractable text `INTEGRATION_TEXT_TOKEN_018` (601 bytes). The representer emitted the structured log line `attachment_pdf_extracted extracted_chars=26 name=test.pdf size_bytes=601 truncated=False`, the resulting message had `kinds: ['text', 'text']` (metadata + extracted document body), no `image_url` block, and the token was present in the second text block. The same fixture also rejected an image-only `Architecture.pdf` (4.1 MB) cleanly with the polite "image-only or scanned" reason and zero traceback. Bug fixed end-to-end.
- US-2: `_filter_eligible_evaluators(..., gate_enabled=True)` against a `RAGSample` with empty `retrieved_contexts` scheduled only the `qa` (no-context) evaluator and produced a stats entry for `relevance` with `scheduled=False`, `not_applicable_reason='no_retrieved_contexts'`. With contexts present it scheduled both. `_response_category` returned `no_tool` and `tool_using` respectively.
- US-3: `_install_litellm_shutdown_filter()` then re-emitted the same two records. Counts: noisy=0 (suppressed), unrelated=1 (passed through). Filter is fail-open and idempotent across `litellm`, `LiteLLM`, and `asyncio` loggers.

### Notes for the deferred manual validations

- `EvalSettings` reads `configs/evaluation.yaml` and ignores env-only overrides for `online_eval.gate_by_required_fields`. Operators flipping the gate in deployed envs need to set the YAML key (or override via the same path Pydantic Settings exposes for that file). The validation harness above bypasses this by calling the filter directly; the unit suite `tests/unit/test_online_eval.py::TestRunOnlineEvaluationGating` covers the settings-driven path.
- Live-trace replay (T023/T024) and a full `online_eval_complete` capture against a real Vertex turn (T036) still want a real Phoenix project plus Vertex creds in dev, and so remain queued.

## Cross-Repo Notes

| Repo | Validation needed | Why |
|---|---|---|
| `glass-box-be` | None | No SSE contract change |
| `glass-box-fe` | Smoke test PDF upload after Phase 1 enable | Frontend PDF-attachment UI should keep working; the backend change is transparent |
| `retrieval-agent-ui` | Smoke test PDF upload after Phase 1 enable | Same as above |
| `thinky-proxy` | None | Header pass-through unaffected |
| `agentic-knowledge-base` | None | LRA is the consumer of AKB, not the other way around |
