# Research: Dev-Env Triage Fixes

**Branch**: `018-dev-triage-fixes`
**Date**: 2026-04-20
**Phase**: Phase 0 (Outline & Research)

This document captures the planning-time decisions for each of the three findings in [spec.md](spec.md). Each finding has its own decision block with rationale and rejected alternatives. All decisions are scoped to be independently shippable in the order listed.

---

## R1: PDF Attachment Representation

### Context

Today, every user-attached document is converted into a LangChain `image_url` content block whose URL is a `data:{mime};base64,{data}` URI, regardless of MIME type. The MIME allowlist lives in a single constant:

```643:660:src/retrieval_agent/graph/nodes/agent.py
GEMINI_SUPPORTED_MIMES: set[str] = {
    # Documents
    "application/pdf",
    # Images
    "image/png",
    ...
}
```

The constant is a misnomer. It was originally chosen for Gemini, which accepts `application/pdf` in its native multimodal channel. The same code path now also serves **Anthropic-on-Vertex** (Claude Sonnet 4.6), whose shim restricts the `image` block's `media_type` to `image/jpeg`, `image/png`, `image/gif`, or `image/webp`. Every PDF upload routed through Anthropic produces:

```text
litellm.BadRequestError: Vertex_aiException BadRequestError -
  messages.0.content.1.image.source.base64.media_type:
  Input should be 'image/jpeg', 'image/png', 'image/gif' or 'image/webp'
```

The request fails before any tool round runs (correlation id `10a76cc9-29a9-4fe3-a981-d5390bba6f7d`, finalize records `tool_rounds=0`, `judge_skip_reason=no_tool_rounds`).

### Decision

**Always represent PDFs to the model as extracted text in a dedicated text content block, not as binary in the multimodal channel.** Image attachments (JPEG, PNG, GIF, WebP) keep their current `image_url` representation. Other supported MIMEs continue to be skipped with a user-visible note.

The unit of decision is a small **`AttachmentRepresenter`** registry: per MIME type, return either an `image_url` block, a `text` block carrying the extracted content, or a "not supported" rejection with a user-visible reason. PDFs map to the text-block path. The registry has room to grow a provider-aware fork later (Issue 1 deliberately ships the simpler shape first).

PDF text extraction uses **`pypdf`** (pure-Python, MIT-licensed, ~200 KB installed). For a failing PDF (encrypted, password-protected, no extractable text, oversize), the representer raises a typed `AttachmentRejection` whose `reason` is included verbatim in the user-visible response.

### Rationale

1. **Safer first cut**, as the user requested in the original triage notes. Text extraction works on all current routes (Anthropic-on-Vertex, Gemini, OpenAI), removes the provider-shape coupling entirely, and keeps the change isolated to the LRA process with no new service dependency.
2. **Native multimodal PDF support is not free elsewhere either.** Even on Gemini, sending PDFs as `application/pdf` data URLs has shown rate-limit and token-accounting quirks. The text-extraction path produces predictable token usage and predictable latency.
3. **The registry shape is the real win.** Today the bug is "PDF in image block". Tomorrow the same code will need to handle DOCX, XLSX, MD, etc. A small per-MIME registry pays for itself the second time we add a type, and gives us a single place to add provider-aware behavior later without code surgery on the agent node.
4. **No new infrastructure.** The existing in-cluster `pdf-converter` service is a viable fidelity upgrade later (renders PDFs to page images that survive Anthropic's media-type check), but introducing it now would couple this fix to a service we have not yet integrated, and the service is also AKB-adjacent which we have agreed to leave alone in this round.
5. **Scanned PDFs become a clean rejection rather than silent degradation.** When `pypdf` produces empty text, the user gets a one-sentence message naming the reason instead of the generic "I can't help" apology. This is a usability win in its own right.

### Alternatives Considered

| Alternative | Why rejected |
|---|---|
| **Provider-aware routing in-place**: detect Claude vs Gemini at request time, send PDF to Gemini natively, extract text for Anthropic. | Tighter coupling to the model-router; changes break the moment we add a new provider. The lookup is also non-trivial because the route can be set per-call by `litellm.completion()`. Doable but heavier than the chosen approach. |
| **Render PDF to page images via `pdf-converter` service**: each page becomes a `image/png` data URL. | Highest fidelity (preserves charts, diagrams, scanned content) but takes a network dependency on a service we have not integrated, adds 300-800 ms of latency per page, and inflates token cost. Better as a follow-up upgrade once the basic flow is unblocked. |
| **Add OCR (Tesseract or cloud OCR) to the in-process path**. | Out of scope per spec; the rejection path for scanned PDFs is acceptable for v1. |
| **Bump LiteLLM and hope the shim accepts PDFs**. | The rejection comes from the upstream Vertex Anthropic API, not LiteLLM. No library bump fixes it. |
| **Drop the PDF entirely, just send a filename hint to the model**. | Pretends to handle the file but quietly omits its content. The trace evidence shows the user expects an answer that uses the attached content. |

### Open Items for Tasks Phase

- Pin a specific `pypdf` version (latest stable at task time).
- Decide where to surface the AttachmentRejection text (we will route it through the existing direct-response path, but the exact prompt block is an implementation detail for tasks).
- Decide on a maximum extracted-text size (likely a fraction of the model context window). Default proposal: 50,000 characters per attachment, with a note appended if truncated.

---

## R2: Online Evaluation Gating

### Context

`run_online_evaluation` schedules **all** Phoenix and RAGAS evaluators concurrently for every completed turn:

```189:197:src/retrieval_agent/evaluation/online.py
        for r in raw_results:
            if isinstance(r, Exception):
                logger.warning("online_eval_item_failed", error=str(r))
            elif isinstance(r, Failure):
                logger.warning("online_eval_item_skipped", reason=r.error)
            elif isinstance(r, Success):
                results.append(r.value)
```

Each evaluator's `validate_sample()` checks its `required_fields` and returns `Failure("Missing required fields: [...]")` if anything is empty:

```126:134:src/retrieval_agent/evaluation/evaluators/base.py
    async def evaluate(self, sample: RAGSample) -> Result[EvaluationResult, str]:
        missing = self.validate_sample(sample)
        if missing:
            return Failure(f"Missing required fields: {missing}")
```

Each evaluator already declares its required fields as a class attribute:

| Evaluator | `required_fields` | Category |
|---|---|---|
| `relevance` | `{"question", "retrieved_contexts"}` | context-required |
| `hallucination` | `{"question", "answer", "retrieved_contexts"}` | context-required |
| `qa` | `{"question", "answer", "retrieved_contexts"}` | context-required |
| `faithfulness` | `{"answer", "retrieved_contexts"}` | context-required (RAGAS) |
| `answer_relevancy` | `{"question", "answer"}` | answer-only (RAGAS) |

So the scheduling-vs-validation split is not a new concept - it is already half-done. The orchestrator just does not consult `required_fields` at scheduling time.

### Decision

**Pre-filter evaluators at scheduling time using their declared `required_fields`.** Specifically: derive a `requires_contexts: bool` per evaluator from `("retrieved_contexts" in required_fields)`. When the sample's `retrieved_contexts` is empty, do not schedule context-required evaluators; emit no skip warning for them.

Add a per-evaluator-per-response-category coverage counter so operators can see, in one place, how often each evaluator ran against turns it was eligible for.

### Rationale

1. **Zero new metadata to maintain.** The category is derived from existing `required_fields` declarations. Future evaluators get the right behavior automatically.
2. **Removes warning spam without losing real signals.** A scheduled-but-failed evaluator (timeout, evaluator-side exception, partial data) still logs at WARNING. Only the "did not apply to this response type" case becomes silent.
3. **Fixes the dashboard bias root cause.** Today the dashboard average for `relevance`/`hallucination`/`qa`/`faithfulness` is computed only over turns where they ran (i.e. tool-using turns). The new coverage counter makes that visible per evaluator and per response category, so operators stop reading the average as if it were a global rate.
4. **No new dependencies, no new evaluators, no API changes.** Pure refactor of the scheduling loop and one small observability addition.

### Alternatives Considered

| Alternative | Why rejected |
|---|---|
| **Add an explicit `category` field to every evaluator class.** | Duplicates information already encoded in `required_fields`. Future-evaluator footgun (forget to set `category` and it silently runs everywhere). |
| **Schedule everything but downgrade the not-applicable skips to DEBUG.** | Still wastes scheduling work, still pollutes per-evaluator coverage numbers, just hides the symptom. |
| **Gate on `tool_rounds == 0` instead of `retrieved_contexts is empty`.** | Wrong condition: a turn could call a tool that returns no usable context (e.g. SQL no-rows). The right condition is "do we have a non-empty context set?". |
| **Move the context-required vs answer-only split into config (`evaluation.yaml`).** | Operators would have to keep config in sync with evaluator code. Class-attribute derivation eliminates the sync risk. |

### Open Items for Tasks Phase

- Decide whether `tool_rounds` becomes a secondary eligibility signal (recommended: log it for context but gate purely on `retrieved_contexts`).
- Coverage counter shape: log line vs Phoenix span attribute vs both. Default proposal: structured log line `online_eval_evaluator_skipped_not_applicable` at INFO with `evaluator_name` and `reason="no_retrieved_contexts"`, plus aggregate coverage stats in `online_eval_complete` (e.g. `eligible_count`, `scheduled_count`).

---

## R3: LiteLLM Cosmetic Shutdown Noise

### Context

After every copilot turn, logs contain:

```text
ERROR  Task was destroyed but it is pending!
       task: <Task pending name='Task-2113' coro=<LoggingWorker._worker_loop()
       running at /app/.venv/lib/python3.13/site-packages/litellm/litellm_core_utils/logging_worker.py:121>
       wait_for=<Future cancelled>>
RuntimeError: Event loop is closed
```

This comes from LiteLLM's internal async logging worker being garbage-collected after the event loop has already closed. Pinned version: `litellm==1.83.8`.

LRA already has two relevant pieces of infrastructure:

1. A targeted log-substring filter for LiteLLM noise:

```47:91:src/retrieval_agent/generation/llm.py
_LITELLM_LOG_FILTER_SUBSTRINGS: tuple[str, ...] = (
    ...
    "Dropping 'thinking' param",
)

class _LiteLLMNoiseFilter(__import__("logging").Filter):
    def filter(self, record: Any) -> bool:
        ...
        return not any(s in msg for s in _LITELLM_LOG_FILTER_SUBSTRINGS)
```

2. An orphan-task cancellation step in the lifespan that names LiteLLM logging explicitly:

```404:431:src/retrieval_agent/server.py
async def _cancel_orphan_tasks(*, timeout: float = 5.0) -> None:
    """Cancel and await any non-current asyncio tasks still alive.

    Called as the very last step of the lifespan shutdown to drain
    third-party background workers (LiteLLM logging, Phoenix exporter)
    that don't expose explicit shutdown hooks.
    """
```

Despite this, the cosmetic ERROR still surfaces because the cancel-and-wait races with the worker's own teardown.

### Decision

**Two-part fix.** First, add a targeted entry to `_LITELLM_LOG_FILTER_SUBSTRINGS` matching the cosmetic shutdown signature so the line is dropped without changing severity globally. Second, attach the same filter to the root `asyncio` logger (where the "Task was destroyed but it is pending" line actually originates) in addition to the LiteLLM logger names.

Library version bump is **not** taken at this time. Hold the option for later if the upstream maintainer ships a clean shutdown API in a 1.84+ release; revisit then.

### Rationale

1. **Surgical and reversible.** Two new lines: one substring entry, one logger registration. Trivially revertable. Matches the existing `_LiteLLMNoiseFilter` pattern verbatim.
2. **Does not suppress real errors.** The substring is precise (`Task was destroyed but it is pending` AND `Event loop is closed` AND a path containing `litellm`), narrow enough that a genuine LiteLLM error from any other code path remains at ERROR severity.
3. **Avoids version-bump risk.** A library bump from 1.83.8 to a newer LiteLLM may carry unrelated regressions (parameter handling, cost tracking, streaming). Not worth taking that risk for a cosmetic fix when a one-line filter solves the problem.
4. **Composable with future cleanup.** If LiteLLM later ships `litellm.shutdown_async_logging()` or similar, we add it to the lifespan and the filter becomes redundant (and can be removed in a follow-up). Until then the filter is the lower-risk path.

### Alternatives Considered

| Alternative | Why rejected |
|---|---|
| **Bump LiteLLM to latest** | Adds risk surface (parameter handling, cost tracking, streaming) for what is a cosmetic problem. No upstream changelog has been verified yet to confirm the fix exists. |
| **Add an explicit `await litellm.shutdown_async_logging()` in lifespan teardown** | The function does not exist in LiteLLM 1.83.8 (no symbol of that name in the installed package). |
| **Set `litellm.suppress_debug_info = True` or set the LiteLLM logger to CRITICAL** | Both are nuclear options that suppress real errors too. |
| **Wrap the LiteLLM client in an async context manager with explicit teardown** | Touches every LLM call site; far larger blast radius than a one-line filter. |
| **Catch the RuntimeError in the lifespan** | The exception is raised in a different task context (the GC'd worker), not in our lifespan, so a try/except in `_cancel_orphan_tasks` does not catch it. |

### Open Items for Tasks Phase

- Pick the exact substring (must match the line shape across `litellm` versions and across event loops). Proposed marker: `LoggingWorker._worker_loop`, which is stable across both 1.83.x and most likely 1.84+.
- Also attach the filter to the `asyncio` logger (`logging.getLogger("asyncio")`) so the "Task was destroyed but it is pending" line is dropped at its real origin. Validate that genuine asyncio errors from our own code are not affected.

---

## Cross-Cutting Decisions

### Feature Flags

Each user story ships behind an independent config flag so any phase can be rolled back without touching the others:

| Flag | Default after rollout | Default during canary | Reverts to |
|---|---|---|---|
| `attachments.pdf_text_extraction_enabled` | `true` | `false` | Old `image_url` representation for PDFs |
| `evaluation.online.gate_by_required_fields` | `true` | `false` | Old "schedule everything" behavior |
| `logging.suppress_litellm_shutdown_noise` | `true` | `false` | Old verbose ERROR lines |

Flags become deletable once the corresponding phase has been stable in production for two weeks.

### Test Strategy

| Layer | Coverage |
|---|---|
| **Unit** | `AttachmentRepresenter` per-MIME behavior including rejections; evaluator category derivation; log filter substring match |
| **Integration** | Copilot endpoint with PDF attachment; online eval pipeline with empty-context turn |
| **Golden** | Add one PDF-attachment scenario to the golden suite (existing 16 must continue to pass) |
| **Manual** | Replay the failing trace `10a76cc9-29a9-4fe3-a981-d5390bba6f7d` against the deployed fix to confirm SC-001 |

### Observability

New structured log lines / counters introduced:

- `attachment_pdf_extracted` (info) - name, size_bytes, extracted_chars, truncated
- `attachment_rejected` (warning) - name, mime, reason
- `online_eval_evaluator_skipped_not_applicable` (info) - evaluator_name, reason, response_category
- `online_eval_evaluator_coverage` aggregated into existing `online_eval_complete` (eligible_count, scheduled_count, completed_count broken down by response category)

---

## References

- [spec.md](spec.md) - User stories, FRs, success criteria
- [contracts/attachment-representation.md](contracts/attachment-representation.md) - Per-MIME representer contract
- [contracts/evaluator-category.md](contracts/evaluator-category.md) - Required-fields-derived category contract
- [contracts/log-suppression.md](contracts/log-suppression.md) - Substring filter contract
- [data-model.md](data-model.md) - State and entity changes
- [quickstart.md](quickstart.md) - Per-phase validation and rollback
