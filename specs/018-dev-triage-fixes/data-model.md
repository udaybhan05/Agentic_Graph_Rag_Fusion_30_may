# Data Model: Dev-Env Triage Fixes

**Branch**: `018-dev-triage-fixes`
**Date**: 2026-04-20
**Phase**: Phase 1 (Design & Contracts)

This document captures the entity, state, and config changes introduced by each user story. All three changes are additive (no field removals, no breaking schema migrations).

---

## Entities

### `AttachmentRepresentation` (new, internal)

Result type returned by the per-MIME representer. Discriminated union, three variants.

| Variant | Fields | When emitted |
|---|---|---|
| `ImageRepresentation` | `mime: str`, `data_url: str`, `original_name: str`, `size_bytes: int` | Native image MIMEs (`image/png`, `image/jpeg`, `image/gif`, `image/webp`) |
| `TextRepresentation` | `extracted_text: str`, `original_name: str`, `original_mime: str`, `size_bytes: int`, `extracted_chars: int`, `truncated: bool` | PDFs (and any future text-extracted formats) |
| `RejectedRepresentation` | `original_name: str`, `original_mime: str`, `size_bytes: int`, `reason: str` | Unsupported MIME, encrypted/empty PDF, oversize, extraction error |

Variants are constructed via factory methods on a single `AttachmentRepresenter` registry; consumers pattern-match on the variant.

### `OnlineEvaluator` (existing, extended)

The evaluator base classes (`BasePhoenixEvaluator`, `BaseRagasMetric`) already declare `name: str` and `required_fields: set[str]` as class attributes. We add **one** derived classmethod (no new field):

```python
@classmethod
def requires_retrieved_contexts(cls) -> bool:
    return "retrieved_contexts" in cls.required_fields
```

This keeps the evaluator-category split single-source-of-truth: derived from `required_fields`, not duplicated. Future evaluators inherit the behavior automatically.

### `EvaluatorCoverageStats` (new, internal)

Per-evaluator aggregate counters captured per online-eval batch and folded into the existing `online_eval_complete` log line.

| Field | Type | Notes |
|---|---|---|
| `evaluator_name` | str | e.g. `relevance`, `answer_relevancy` |
| `eligible` | bool | Always true for the configured evaluator set |
| `scheduled` | bool | False if pre-filter dropped it |
| `completed` | bool | True if `Success`; false if `Failure` or `Exception` |
| `not_applicable_reason` | str | Empty unless dropped by pre-filter |
| `response_category` | `Literal["tool_using", "no_tool"]` | Derived per sample from `bool(retrieved_contexts)`; carried on every stat so downstream aggregation can group by category without re-deriving it |

Not persisted. Emitted as part of the `online_eval_complete` structured log line.

---

## State Deltas

### `RetrievalState` (no changes)

`RetrievalState` is **not modified** by this feature. The PDF representation change happens earlier in the request lifecycle (inside the agent node's `_build_document_messages` helper) and produces different `HumanMessage.content` blocks but does not alter the state schema.

The eval gating change happens in `evaluation/online.py`, which reads from but does not write to `RetrievalState`.

The log suppression change touches only the logging configuration.

### `agent_metadata` for attachments

A new `additional_kwargs` field on the user-facing `HumanMessage` carrying attachments:

| Key | Value | Why |
|---|---|---|
| `attachments` | `list[dict]` (existing - already present) | unchanged |
| `attachment_representations` | `list[Literal["image", "text", "rejected"]]` (new) | Lets downstream observability count per-representation outcomes per turn without re-parsing content blocks |

Existing consumers of `additional_kwargs.attachments` are unaffected.

---

## Config Schema Changes

### `configs/infra.yaml`

Three new feature-flag blocks. Defaults are conservative (off in v1, on after canary), final shipping value is `true`.

```yaml
attachments:
  pdf_text_extraction_enabled: true   # When true, PDFs are extracted to text and inserted as a text content block. When false, the legacy image_url path is used (matches today's behavior).
  pdf_max_extracted_chars: 50000      # Truncate extracted PDF text beyond this length, with a note appended.
  pdf_extraction_timeout_seconds: 8   # Soft timeout per PDF extraction. Exceeding produces a clear rejection.

evaluation:
  online:
    gate_by_required_fields: true     # When true, online eval pre-filters out evaluators whose required_fields cannot be satisfied. When false, behavior matches today (schedule everything, log skip warnings).

logging:
  suppress_litellm_shutdown_noise: true   # When true, the cosmetic "Task was destroyed but it is pending" + "Event loop is closed" pattern is filtered at the logging layer. When false, behavior matches today.
```

### `configs/evaluation.yaml` (no changes)

The configured evaluator set (`metrics.phoenix` and `metrics.ragas`) is unchanged. The category split is derived at runtime from each evaluator's `required_fields`, not from config.

### `pyproject.toml`

One new direct dependency:

```toml
"pypdf>=5.0.0",  # Pure-Python PDF text extraction; used only by attachment representer
```

The version pin is finalized at task time using `uv add pypdf` (CLAUDE.md rule: never edit `pyproject.toml` by hand).

---

## Validation Rules

### PDF Attachment

Validation checks applied in `AttachmentRepresenter.represent_pdf()`:

| Rule | Action on failure |
|---|---|
| `data` decodes as base64 | Reject with `reason="PDF binary could not be decoded."` |
| `pypdf.PdfReader` opens without exception | Reject with `reason="PDF could not be opened. The file may be corrupt."` |
| Reader is not encrypted | Reject with `reason="PDF is password-protected. Please remove the password and try again."` |
| Extracted text contains at least one non-whitespace character | Reject with `reason="PDF appears to be image-only or scanned. Text extraction is not available; please upload a text-based PDF or paste the relevant content directly."` |
| Extraction completes within `pdf_extraction_timeout_seconds` | Reject with `reason="PDF extraction took longer than allowed. Please try a smaller file."` |
| `len(extracted_text) <= pdf_max_extracted_chars` | Truncate, set `truncated=true`, prepend a "[Note: this document was truncated to N characters of M total]" line |

### Image Attachment (no change)

Existing behavior: MIME in `{image/png, image/jpeg, image/gif, image/webp}` passes through as `image_url` data URL. Other MIMEs are skipped with a text-only note (matches today).

### Online Evaluator Eligibility

For each configured evaluator, at scheduling time:

| Condition | Action |
|---|---|
| `evaluator.requires_retrieved_contexts()` is `False` | Always schedule. |
| `evaluator.requires_retrieved_contexts()` is `True` AND sample's `retrieved_contexts` is non-empty | Schedule. |
| `evaluator.requires_retrieved_contexts()` is `True` AND sample's `retrieved_contexts` is empty | Skip. Record `EvaluatorCoverageStats(scheduled=False, not_applicable_reason="no_retrieved_contexts")`. Do not emit `online_eval_item_skipped`. |

---

## Observability Schema

### New structured log lines

| Event | Severity | Fields |
|---|---|---|
| `attachment_pdf_extracted` | INFO | `name`, `size_bytes`, `extracted_chars`, `truncated` |
| `attachment_rejected` | WARNING | `name`, `mime`, `reason`, `size_bytes` |
| `online_eval_evaluator_skipped_not_applicable` | INFO | `evaluator_name`, `reason`, `response_category`, `span_id` |

### Extended structured log lines

The existing `online_eval_complete` log line gains five fields:

| Field | Type | Description |
|---|---|---|
| `eligible_count` | int | Configured evaluators applicable to the sample's response category |
| `scheduled_count` | int | Evaluators that passed the pre-filter |
| `completed_count` | int | Evaluators that returned `Success` |
| `response_category` | `Literal["tool_using", "no_tool"]` | Turn-level category derived from `bool(retrieved_contexts)`. Required for dashboard grouping per SC-005. |
| `retrieved_contexts_count` | int | `len(sample.retrieved_contexts)`; kept alongside `response_category` so operators can see how many contexts were available without re-deriving it. The gate reads the boolean, this field is purely for log readability. |

`evaluator_count` (existing) remains synonymous with `completed_count` for backward compatibility, then is deprecated in a follow-up.

### Phoenix span attributes (no schema change)

The existing `phoenix_evaluator` and `ragas_metric` OTEL spans continue to be created only for scheduled evaluators. Pre-filtered evaluators do not produce a span (matches the current "validation failure does not create span" behavior).

---

## Migration & Backward Compatibility

| Concern | Resolution |
|---|---|
| Existing PDFs already in conversation history (checkpointer) | Read-only safe. The change affects new attachments only; historical messages already in state are unchanged. |
| Existing `online_eval_complete` log consumers | Adding fields is backward-compatible. `evaluator_count` is preserved with the same meaning. |
| Downstream dashboards reading evaluator skip counts | The drop in `online_eval_item_skipped` count is the intended fix. Coverage counters provide a more precise replacement. |
| Frontend changes | None. The user-visible reject message goes through the existing direct-response path; no new event type, no new SSE field. |
| Cross-repo (`glass-box-be`, `glass-box-fe`, `retrieval-agent-ui`, `thinky-proxy`, `agentic-knowledge-base`) | Zero. No contract surface modified. |
