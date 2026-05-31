# Feature Specification: Dev-Env Triage Fixes (PDF Upload, Online Eval Gating, Log Noise)

**Feature Branch**: `018-dev-triage-fixes`
**Created**: 2026-04-20
**Status**: Draft
**Input**: User description: "Three findings surfaced while triaging an unrelated AKB outage on the `ignition-internal-dev-fd2f` cluster. (1) HIGH UX bug: PDF uploads always return a no-tools apology because the agent puts PDF bytes in a multimodal image block that Vertex's Anthropic shim rejects. (2) MEDIUM eval data quality: online evaluators that require `retrieved_contexts` are silently skipped on zero-tool-round paths, biasing dashboard scores and producing warning spam. (3) LOW log noise: LiteLLM's LoggingWorker logs an `event loop is closed` ERROR after every copilot turn, drowning real errors. Fix Issue 1 first since it has a real user impact."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - PDF Document Uploads Produce a Useful Answer (Priority: P1)

A user attaches a PDF document (for example, a board-meeting minutes file) to a chat turn and asks a question about its contents. Today the request fails inside the agent before any tool round runs and the user receives a no-tools apology that mentions nothing about the document. After this change, the user receives a substantive answer that draws on the contents of the attached PDF.

**Why this priority**: This is the only finding in the bundle that a real user has hit. It is 100% reproducible (every PDF attachment produces the apology) and it makes the document-Q&A capability functionally unusable. Trace evidence: correlation id `10a76cc9-29a9-4fe3-a981-d5390bba6f7d` at 2026-04-19T19:50:00Z, attachment `emagine Group Board Minutes February 28th. 2025.pdf`, finalize node recorded `tool_rounds=0`, `judge_skip_reason=no_tool_rounds`.

**Independent Test**: Upload a small native (text-based) PDF through the chat UI, ask a content-specific question about it, and confirm the response (a) does not contain a no-tools apology, (b) cites at least one fact that is verifiable from the PDF text, and (c) completes without an upstream model rejection of the request payload.

**Acceptance Scenarios**:

1. **Given** a user attaches a native PDF whose text content is extractable, **When** the user asks a content-specific question, **Then** the response references the PDF content and the conversation does not produce an upstream model rejection of the request payload.
2. **Given** a user attaches a PDF and an image in the same turn, **When** the user submits the turn, **Then** the image is still rendered to the model in its multimodal channel and the PDF content is made available to the model through a separate, supported representation.
3. **Given** a user attaches an unsupported document type (for example, an encrypted PDF or one that yields no extractable text), **When** the user submits the turn, **Then** the user receives a clear, actionable message explaining what was wrong with the file rather than a generic no-tools apology.
4. **Given** the operations team is reviewing failure rates, **When** they query the trace store for upstream model rejections caused by unsupported attachment MIME types over a 24-hour window, **Then** the count for PDF attachments is zero.

---

### User Story 2 - Online Evaluation Scores Reflect All Response Paths Accurately (Priority: P2)

When operators review the online evaluation dashboard, they need scores that fairly represent how the agent is doing across all response types: tool-using turns and direct-response (no-tool) turns alike. Today, every direct-response turn produces four `online_eval_item_skipped` warnings (because evaluators that require retrieved contexts cannot run when no tools were called), which biases the visible dashboard scores toward the two evaluators that do not need contexts and clutters logs with noise that is indistinguishable from real evaluation failures.

**Why this priority**: This affects the trustworthiness of the metric the team uses to judge agent quality. It is silent, ongoing, and the longer it runs the more biased the historical dashboard becomes. It does not block any user, hence P2.

**Independent Test**: Run a balanced batch of queries that includes both tool-using and direct-response turns. Confirm (a) zero `online_eval_item_skipped` warnings are emitted for evaluators that fundamentally do not require retrieved contexts (regardless of which response path ran), (b) each evaluator's coverage rate, broken down by response category, is computable from the recorded eval events, and (c) the dashboard distinguishes "evaluator did not run because it does not apply to this response type" from "evaluator was scheduled and failed".

**Acceptance Scenarios**:

1. **Given** a turn that produces a direct response with zero tool rounds, **When** online evaluation runs for that turn, **Then** evaluators that fundamentally require retrieved contexts are not scheduled and no skip warning is emitted.
2. **Given** a turn that produces a tool-using response with at least one retrieved context, **When** online evaluation runs for that turn, **Then** all configured evaluators are scheduled, including the context-dependent ones.
3. **Given** an operator views the evaluation dashboard, **When** they inspect any individual evaluator's score, **Then** they can also see what fraction of eligible turns that evaluator actually ran on, so a low-coverage evaluator does not silently dominate the average.
4. **Given** an operator is grepping logs for real evaluation errors, **When** they filter for `online_eval_item_skipped` warnings caused by missing-but-not-applicable fields, **Then** the count is zero.

---

### User Story 3 - Operational Logs Are Clean Enough to Spot Real Errors (Priority: P3)

When the on-call engineer is investigating a live incident, the log stream needs to surface real errors rather than known-cosmetic noise. Today, every copilot turn ends with a `Task was destroyed but it is pending! ... RuntimeError: Event loop is closed` line emitted at ERROR level by an internal logging worker in a third-party HTTP client wrapper. The stack is a known cleanup-order issue with no functional consequence, but it appears at the same severity as real errors and makes incident triage harder.

**Why this priority**: Pure operational hygiene. No user impact, no data quality impact. It is included here because it costs nothing to fix once the higher-priority items are scoped, and because the next person to grep `ERROR` in production logs will benefit immediately.

**Independent Test**: Run a short suite of representative copilot turns end-to-end (including request lifecycle teardown). Confirm that a grep for the known cosmetic-shutdown signature returns zero matches, and that any real error from the same third-party client is still emitted at ERROR severity.

**Acceptance Scenarios**:

1. **Given** the service has finished serving a copilot turn and the request lifecycle is tearing down, **When** the third-party logging worker is shutting down, **Then** no ERROR-severity line about a pending task or a closed event loop is emitted.
2. **Given** the third-party client encounters a genuine error (for example, an HTTP 5xx from the model provider), **When** the error is logged, **Then** it still appears at ERROR severity so that real incident signal is not suppressed.

---

### Edge Cases

- **Scanned (image-only) PDFs**: PDFs that contain no extractable text. The system MUST distinguish this from "extraction failed" and tell the user the file is not supported in its current form rather than silently producing a degraded answer.
- **Encrypted or password-protected PDFs**: The system MUST surface a clear, actionable error rather than crashing or returning the generic apology.
- **Very large PDFs**: PDFs whose extracted content exceeds the model context window. The system MUST gracefully truncate, summarize, or reject with a clear message rather than producing an opaque upstream model error.
- **Mixed attachment turns (PDF + image + plain text together)**: The image and text channels MUST continue to work as they do today; only the PDF representation changes.
- **Turns where some tools failed and some succeeded**: For online evaluation, the gating decision MUST consider whether at least one usable retrieved context exists, not just whether any tool was attempted.
- **Real LiteLLM errors versus the cosmetic shutdown line**: Suppression MUST be narrowly targeted at the known cosmetic signature; genuine model-call failures from the same library MUST still surface.
- **Concurrent shutdown under load**: When multiple in-flight requests are torn down at the same time (for example, during a rolling deploy), the cosmetic-noise fix MUST not introduce a new race or block shutdown.

## Requirements *(mandatory)*

### Functional Requirements

#### PDF Upload (User Story 1)

- **FR-001**: System MUST accept user-attached PDF documents in the same chat turn as a question about their contents and produce a substantive response that draws on the PDF content.
- **FR-002**: System MUST NOT pass PDF binary content to the upstream model in a representation channel that the model rejects.
- **FR-003**: System MUST continue to accept and correctly handle attached image files (JPEG, PNG, GIF, WebP) without regression.
- **FR-004**: System MUST handle multi-attachment turns (for example, a PDF together with an image) so that each attachment type is delivered to the model in a representation it accepts.
- **FR-005**: When a PDF cannot be made usable for the model (for example, it is encrypted, or it contains no extractable text and visual rendering is unavailable), System MUST return a user-visible message that names the specific reason the file could not be used.
- **FR-006**: System MUST emit observability signals (trace attribute or log field) that make it possible to count, per response, whether the request contained a PDF and whether that PDF was successfully made available to the model.

#### Online Evaluation Gating (User Story 2)

- **FR-007**: System MUST classify each configured online evaluator as either "context-required" or "answer-only" so that scheduling decisions are explicit rather than implicit.
- **FR-008**: System MUST NOT schedule context-required evaluators for turns that produced no retrieved contexts.
- **FR-009**: System MUST schedule answer-only evaluators for every completed turn regardless of whether tools were called.
- **FR-010**: System MUST NOT emit a skip warning for an evaluator that was correctly not scheduled because it does not apply to the response type.
- **FR-011**: System MUST emit a skip warning at WARNING severity (not ERROR) only when an evaluator that *was* scheduled cannot complete (for example, missing data that should have been present, evaluator timeout, evaluator exception).
- **FR-012**: System MUST record evaluation coverage signals that allow operators to see, per evaluator, the count of turns it ran on versus the count of turns it was eligible for, broken down by response category (tool-using vs direct-response).

#### Log Noise (User Story 3)

- **FR-013**: System MUST NOT emit an ERROR-severity log line containing the known cosmetic shutdown signature ("Task was destroyed but it is pending" combined with "Event loop is closed") originating from the third-party HTTP/logging client during normal request lifecycle teardown.
- **FR-014**: System MUST continue to emit genuine errors from the same third-party client (for example, HTTP 4xx/5xx from the model provider, deserialization failures, timeout exceptions) at ERROR severity.

### Key Entities *(include if feature involves data)*

- **Chat Turn Attachment**: A single file the user attached to a chat turn. Has a MIME type, a size, and a content stream. May or may not be representable to the upstream model in its native form.
- **Online Evaluator**: A scoring function that runs asynchronously after a chat turn completes. Has a stable name, a category (context-required vs answer-only), and a set of input fields it consumes from the turn's record.
- **Turn Eval Record**: The post-turn record evaluators consume. Always contains the user question and the agent's final answer; contains retrieved contexts only when at least one tool round produced them.
- **Evaluator Coverage**: Per-evaluator, per-response-category counters of (eligible turns, scheduled turns, completed turns, skipped turns with reason).

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001 (US1)**: 100% of chat turns that include exactly one native (text-extractable) PDF attachment and a content question complete without an upstream model rejection caused by an unsupported attachment representation, measured over a 24-hour window after rollout.
- **SC-002 (US1)**: For chat turns that include a PDF attachment, the rate of "no-tools apology" responses (final answers produced without any tool round) drops to within ±5% of the baseline rate observed for equivalent non-PDF turns over the same period.
- **SC-003 (US1)**: For chat turns where the PDF is not usable (encrypted, no extractable text, etc.), 100% receive a user-visible message that names the specific reason within the first response, and zero such turns produce a generic apology.
- **SC-004 (US2)**: 0% of `online_eval_item_skipped` warnings emitted in production logs are attributable to "context-required evaluator scheduled on a no-context turn".
- **SC-005 (US2)**: Operators can read, from a single dashboard view, each evaluator's coverage percentage broken down by response category (tool-using vs direct-response), with no manual log mining.
- **SC-006 (US2)**: For every evaluator declared "answer-only", coverage on completed turns is at least 99% across both response categories over a representative 24-hour window.
- **SC-007 (US3)**: The count of ERROR-severity log lines matching the known cosmetic shutdown signature drops by at least 99% across a representative load test of equivalent traffic shape.
- **SC-008 (US3)**: A grep for `ERROR` in production logs over a representative window returns at least 95% fewer total lines than before this change, with no reduction in the count of genuine model-call failures (recall on a labelled error set is at least 99% of the pre-change baseline).
- **SC-009 (cross-cutting)**: No regression in golden-suite pass rate (currently 16/16) and no regression in P95 end-to-end response latency exceeding 5%.

## Assumptions

- The PDF-bearing trace cited above (`10a76cc9-29a9-4fe3-a981-d5390bba6f7d`) is representative of the broader PDF-upload failure pattern. The fix is scoped to address that pattern, not just that single trace.
- A document-extraction capability that can produce text from native PDFs is available to the agent. This is treated as an existing platform capability for the purposes of this spec; the specific source (an internal microservice, an in-process library, or a hybrid) is a planning-stage decision.
- The choice between rendering a PDF as page images for the multimodal channel and supplying the PDF as extracted text in a context block is a planning-stage decision. Both options satisfy this spec's user-visible requirements; the safer first cut is text extraction because it has fewer moving parts, but plan.md may revisit this for fidelity reasons (charts, diagrams, scanned content).
- The set of currently configured online evaluators is the one observed in production logs as of the trace date (2026-04-19). New evaluators added later will be expected to declare their category (context-required vs answer-only) at registration time.
- The third-party logging-worker shutdown noise in User Story 3 is the cosmetic pattern documented in the underlying library's issue tracker, with no functional consequence to request handling. This spec does not undertake to fix the upstream library.
- Existing observability infrastructure (correlation ids, trace store, log aggregation) is sufficient for measuring all success criteria above; no new logging backend is in scope.
- This feature is independent of the AKB OOMKill investigation referenced in the input. The two efforts share no code paths.

## Out of Scope

- Changes to the document-ingestion pipeline used for the long-term knowledge base. This spec only covers per-turn user attachments.
- Improvements to OCR fidelity for scanned PDFs (where no extractable text exists). The user receives a clear "not supported" message; OCR is a future feature.
- Replacement or upgrade of the multimodal model itself.
- Changes to which evaluators run, beyond gating decisions. The set of configured evaluators is unchanged by this spec.
- Any cross-cutting refactor of the third-party HTTP/logging client. Only the targeted shutdown noise is addressed.
- The infrastructure and observability changes being handled in the parallel AKB and common-infrastructure tickets.
