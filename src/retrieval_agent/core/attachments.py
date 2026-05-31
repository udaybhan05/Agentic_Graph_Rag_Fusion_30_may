"""Per-MIME attachment representation for multimodal user messages.

Converts each frontend attachment into a typed representation (image data
URL, extracted text, or a structured rejection) so the agent node can emit
content blocks every supported provider accepts. Vertex AI Anthropic, for
example, rejects ``application/pdf`` inside an image_url block; routing PDFs
to a text block instead avoids that failure mode.

Design notes:
    * Never raises. Internal errors surface as ``RejectedRepresentation`` so
      a single bad attachment cannot break a whole turn.
    * The caller chooses whether to invoke this module at all (via
      ``settings.attachments.pdf_text_extraction_enabled``); the legacy
      image_url path remains untouched so rollback is a config flip.
    * PDF extraction runs synchronously inside a daemon thread under a soft
      wall-clock timeout. pypdf is fast on typical text PDFs but a crafted
      file could stall pure-Python parsing; the timeout caps blast radius
      without requiring a process-wide signal handler.
"""

from __future__ import annotations

import base64
import binascii
import io
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

import structlog

from .config import AttachmentsConfig

logger = structlog.get_logger()

IMAGE_MIMES: frozenset[str] = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/jpg",
        "image/gif",
        "image/webp",
    }
)

_TRUNCATION_NOTE_TEMPLATE = (
    "[Note: this document was truncated to {kept} characters of {total} total]\n\n"
)


@dataclass(frozen=True)
class ImageRepresentation:
    """Native image attachment; passes through as a data-URL image block."""

    original_name: str
    mime: str
    data_url: str
    size_bytes: int | None


@dataclass(frozen=True)
class TextRepresentation:
    """Text extracted from a document (PDF, plain text, etc.)."""

    original_name: str
    original_mime: str
    extracted_text: str
    extracted_chars: int
    truncated: bool
    size_bytes: int | None


@dataclass(frozen=True)
class RejectedRepresentation:
    """Attachment that could not be represented; shown to the model as a note."""

    original_name: str
    original_mime: str
    reason: str
    size_bytes: int | None


AttachmentRepresentation = ImageRepresentation | TextRepresentation | RejectedRepresentation

VariantTag = Literal["image", "text", "rejected"]


def variant_tag(rep: AttachmentRepresentation) -> VariantTag:
    """Return the short tag used in ``additional_kwargs.attachment_representations``."""
    if isinstance(rep, ImageRepresentation):
        return "image"
    if isinstance(rep, TextRepresentation):
        return "text"
    return "rejected"


class AttachmentRepresenter:
    """Converts frontend attachment dicts into typed representations."""

    def __init__(self, config: AttachmentsConfig) -> None:
        self._config = config

    def represent_all(self, documents: Iterable[dict[str, Any]]) -> list[AttachmentRepresentation]:
        """Represent every document, preserving input order.

        Documents missing both ``data`` and a reason to skip are dropped so
        the caller (``_build_document_messages``) can still short-circuit
        on an all-empty input.
        """
        results: list[AttachmentRepresentation] = []
        for doc in documents:
            rep = self._represent_one(doc)
            if rep is None:
                continue
            results.append(rep)
        return results

    def _represent_one(self, doc: dict[str, Any]) -> AttachmentRepresentation | None:
        name = str(doc.get("name") or "document")
        mime = str(doc.get("mimeType") or "application/octet-stream")
        data = doc.get("data") or ""
        size_bytes = _coerce_size(doc.get("sizeBytes"))

        if not data:
            return None

        try:
            if mime in IMAGE_MIMES:
                return ImageRepresentation(
                    original_name=name,
                    mime=mime,
                    data_url=f"data:{mime};base64,{data}",
                    size_bytes=size_bytes,
                )

            if mime == "application/pdf":
                return self._represent_pdf(name=name, mime=mime, data=data, size_bytes=size_bytes)

            if mime == "text/plain":
                return self._represent_text(name=name, mime=mime, data=data, size_bytes=size_bytes)

            return RejectedRepresentation(
                original_name=name,
                original_mime=mime,
                reason=f"File type {mime} is not supported.",
                size_bytes=size_bytes,
            )
        except Exception as exc:
            logger.exception(
                "attachment_representation_unexpected_error",
                name=name,
                mime=mime,
                error=str(exc),
            )
            return RejectedRepresentation(
                original_name=name,
                original_mime=mime,
                reason="Attachment could not be processed due to an internal error.",
                size_bytes=size_bytes,
            )

    def _represent_pdf(
        self,
        *,
        name: str,
        mime: str,
        data: str,
        size_bytes: int | None,
    ) -> AttachmentRepresentation:
        raw = _b64decode(data)
        if raw is None:
            reason = "PDF binary could not be decoded."
            self._log_rejected(name=name, mime=mime, reason=reason, size_bytes=size_bytes)
            return RejectedRepresentation(
                original_name=name,
                original_mime=mime,
                reason=reason,
                size_bytes=size_bytes,
            )

        extracted_or_reason = _run_with_timeout(
            _extract_pdf_text_sync,
            args=(raw,),
            timeout_seconds=self._config.pdf_extraction_timeout_seconds,
        )
        if isinstance(extracted_or_reason, _ExtractionError):
            self._log_rejected(
                name=name, mime=mime, reason=extracted_or_reason.reason, size_bytes=size_bytes
            )
            return RejectedRepresentation(
                original_name=name,
                original_mime=mime,
                reason=extracted_or_reason.reason,
                size_bytes=size_bytes,
            )

        text = extracted_or_reason
        total_chars = len(text)
        max_chars = int(self._config.pdf_max_extracted_chars)
        truncated = total_chars > max_chars
        if truncated:
            kept = max_chars
            text = _TRUNCATION_NOTE_TEMPLATE.format(kept=kept, total=total_chars) + text[:kept]

        logger.info(
            "attachment_pdf_extracted",
            name=name,
            size_bytes=size_bytes,
            extracted_chars=min(total_chars, max_chars),
            truncated=truncated,
        )
        return TextRepresentation(
            original_name=name,
            original_mime=mime,
            extracted_text=text,
            extracted_chars=len(text),
            truncated=truncated,
            size_bytes=size_bytes,
        )

    def _represent_text(
        self,
        *,
        name: str,
        mime: str,
        data: str,
        size_bytes: int | None,
    ) -> AttachmentRepresentation:
        raw = _b64decode(data)
        if raw is None:
            reason = "Text file could not be decoded."
            self._log_rejected(name=name, mime=mime, reason=reason, size_bytes=size_bytes)
            return RejectedRepresentation(
                original_name=name,
                original_mime=mime,
                reason=reason,
                size_bytes=size_bytes,
            )

        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("utf-8", errors="replace")

        total_chars = len(text)
        max_chars = int(self._config.pdf_max_extracted_chars)
        truncated = total_chars > max_chars
        if truncated:
            text = (
                _TRUNCATION_NOTE_TEMPLATE.format(kept=max_chars, total=total_chars)
                + text[:max_chars]
            )

        return TextRepresentation(
            original_name=name,
            original_mime=mime,
            extracted_text=text,
            extracted_chars=len(text),
            truncated=truncated,
            size_bytes=size_bytes,
        )

    def _log_rejected(self, *, name: str, mime: str, reason: str, size_bytes: int | None) -> None:
        logger.warning(
            "attachment_rejected",
            name=name,
            mime=mime,
            reason=reason,
            size_bytes=size_bytes,
        )


# ---------------------------------------------------------------------------
# Helpers (module-private)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _ExtractionError:
    reason: str


def _coerce_size(raw: Any) -> int | None:
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _b64decode(data: str) -> bytes | None:
    try:
        return base64.b64decode(data, validate=False)
    except (binascii.Error, ValueError):
        return None


def _extract_pdf_text_sync(raw: bytes) -> str | _ExtractionError:
    """Synchronous PDF text extraction.

    Returns the concatenated page text, or an ``_ExtractionError`` describing
    why the file could not be represented.
    """
    try:
        from pypdf import PdfReader
        from pypdf.errors import FileNotDecryptedError, PdfReadError
    except Exception:  # noqa: BLE001 - dependency wiring issue
        return _ExtractionError(reason="PDF extraction is temporarily unavailable.")

    try:
        reader = PdfReader(io.BytesIO(raw))
    except PdfReadError:
        return _ExtractionError(reason="PDF could not be opened. The file may be corrupt.")
    except Exception:  # noqa: BLE001 - pypdf can raise various low-level errors
        return _ExtractionError(reason="PDF could not be opened. The file may be corrupt.")

    if getattr(reader, "is_encrypted", False):
        return _ExtractionError(
            reason=("PDF is password-protected. Please remove the password and try again.")
        )

    pages_text: list[str] = []
    try:
        for page in reader.pages:
            try:
                pages_text.append(page.extract_text() or "")
            except FileNotDecryptedError:
                return _ExtractionError(
                    reason=("PDF is password-protected. Please remove the password and try again.")
                )
            except Exception:  # noqa: BLE001 - skip unreadable page but continue
                continue
    except Exception:  # noqa: BLE001 - extremely defensive
        return _ExtractionError(reason="PDF could not be opened. The file may be corrupt.")

    joined = "\n".join(part for part in pages_text if part).strip()
    if not joined:
        return _ExtractionError(
            reason=(
                "PDF appears to be image-only or scanned. Text extraction is "
                "not available; please upload a text-based PDF or paste the "
                "relevant content directly."
            )
        )
    return joined


def _run_with_timeout(func: Any, *, args: tuple[Any, ...], timeout_seconds: float) -> Any:
    """Run ``func(*args)`` with a soft wall-clock timeout.

    Uses a daemon thread so a stuck extraction does not prevent process
    shutdown. On timeout, returns ``_ExtractionError`` with the
    user-visible reason. The underlying thread keeps running but is
    daemonized so the interpreter can exit.
    """
    result: dict[str, Any] = {}

    def _target() -> None:
        try:
            result["value"] = func(*args)
        except Exception as exc:  # noqa: BLE001 - captured and surfaced below
            result["error"] = exc

    start = time.monotonic()
    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    thread.join(timeout=timeout_seconds)
    elapsed = time.monotonic() - start

    if thread.is_alive():
        logger.warning(
            "attachment_pdf_extraction_timeout",
            elapsed_seconds=round(elapsed, 3),
            timeout_seconds=timeout_seconds,
        )
        return _ExtractionError(
            reason="PDF extraction took longer than allowed. Please try a smaller file."
        )

    if "error" in result:
        logger.exception(
            "attachment_pdf_extraction_unexpected_error",
            error=str(result["error"]),
        )
        return _ExtractionError(reason="PDF could not be opened. The file may be corrupt.")

    return result["value"]
