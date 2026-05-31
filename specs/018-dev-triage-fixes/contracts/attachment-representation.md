# Contract: Attachment Representation

**Branch**: `018-dev-triage-fixes` | **User Story**: US-1 (PDF uploads)
**Status**: Phase 1 design contract; binding once tasks land.

This contract defines the boundary between the agent node and the per-MIME representer. Anything inside the representer is implementation detail; anything in this document is binding for callers.

---

## Public surface

```python
# src/retrieval_agent/core/attachments.py  (new module)

from typing import Literal

class ImageRepresentation:
    mime: str
    data_url: str
    original_name: str
    size_bytes: int

class TextRepresentation:
    extracted_text: str
    original_name: str
    original_mime: str
    size_bytes: int
    extracted_chars: int
    truncated: bool

class RejectedRepresentation:
    original_name: str
    original_mime: str
    size_bytes: int
    reason: str   # User-visible, full sentence, ends with period.

AttachmentRepresentation = ImageRepresentation | TextRepresentation | RejectedRepresentation


class AttachmentRepresenter:
    def represent(self, document: dict) -> AttachmentRepresentation:
        """Convert one raw document dict into a representation.

        Input shape (matches existing state["documents"][i]):
            { id, name, mimeType, data, sizeBytes }

        Always returns a representation; never raises. Errors are encoded
        as RejectedRepresentation with a user-visible reason.
        """
```

## Behavioral contract

| Input MIME | Returns |
|---|---|
| `image/png`, `image/jpeg`, `image/jpg`, `image/gif`, `image/webp` | `ImageRepresentation` with `data_url=f"data:{mime};base64,{data}"` (matches today's behavior) |
| `application/pdf` | `TextRepresentation` if extraction succeeds; otherwise `RejectedRepresentation` with the validation rule's reason (see [data-model.md](../data-model.md) §Validation Rules → PDF Attachment) |
| `text/plain` | `TextRepresentation` with `extracted_text=base64.decode(data).decode("utf-8")`, `truncated=False` unless oversize |
| Anything else | `RejectedRepresentation` with `reason="File type {mime} is not supported."` |

## Idempotency and ordering

- Calling `represent()` multiple times on the same input must return semantically equivalent representations. The text extraction step may differ in micro-formatting between `pypdf` versions, but the overall variant choice (image vs text vs reject) is deterministic per `(mime, data)` pair.
- The order of attachments in the output content blocks must match the order in the input list.

## Error handling

- **Never raises.** All exceptions during extraction are caught inside the representer and translated into `RejectedRepresentation`. The agent node must not need a try/except around `represent()`.
- A logged error inside the representer (e.g. unexpected `pypdf` exception class) does not change the public-contract behavior - the caller still sees a `RejectedRepresentation`.

## Caller usage (agent node)

```python
representations = [representer.represent(doc) for doc in state["documents"]]
content_parts: list[dict] = []
notes: list[str] = []
for rep in representations:
    match rep:
        case ImageRepresentation():
            content_parts.append({"type": "image_url", "image_url": {"url": rep.data_url}})
        case TextRepresentation():
            content_parts.append({"type": "text", "text": _format_text_block(rep)})
        case RejectedRepresentation():
            notes.append(f"- {rep.original_name}: {rep.reason}")
```

`_format_text_block` is responsible for the `<document name=... mime=...>...</document>` framing and the truncation note. It is not part of this contract.

## Test obligations

Unit tests must cover:

1. Each supported image MIME returns `ImageRepresentation` with the expected `data_url`.
2. A valid text-PDF returns `TextRepresentation` whose `extracted_text` contains the source text.
3. A scanned (empty-text) PDF returns `RejectedRepresentation` with the documented reason.
4. A password-protected PDF returns `RejectedRepresentation` with the documented reason.
5. An oversize PDF returns `TextRepresentation` with `truncated=True` and a leading note in `extracted_text`.
6. An unknown MIME returns `RejectedRepresentation` with the documented reason.
7. A document with `mimeType` missing (defaults to `application/octet-stream`) returns `RejectedRepresentation`.
8. The order of representations matches the order of inputs.

## Backward compatibility

- The new module is additive. `_build_document_messages` in `agent.py` and `direct_response.py` will be refactored to call into the representer, but the resulting `HumanMessage.content` shape for image-only inputs is byte-identical to today.
- The existing PDF-attachment unit test (`tests/unit/test_document_messages.py`) needs updating to assert the new text-block representation. The image-only assertions remain unchanged.
