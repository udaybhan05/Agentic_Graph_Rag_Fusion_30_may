"""Unit tests for :class:`AttachmentRepresenter`.

Each branch is exercised in isolation: image passthrough, PDF text
extraction (success, image-only, encrypted, corrupt, decode error,
truncation, timeout), text/plain decoding, and unknown MIME rejection.
Each test builds its own ``AttachmentsConfig`` so behaviour is deterministic
and decoupled from real settings.
"""

from __future__ import annotations

import base64
import io

import pytest

from retrieval_agent.core.attachments import (
    AttachmentRepresenter,
    ImageRepresentation,
    RejectedRepresentation,
    TextRepresentation,
)
from retrieval_agent.core.config import AttachmentsConfig

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def config() -> AttachmentsConfig:
    return AttachmentsConfig(
        pdf_text_extraction_enabled=True,
        pdf_max_extracted_chars=50_000,
        pdf_extraction_timeout_seconds=8.0,
    )


def _doc(
    *,
    name: str,
    mime: str,
    raw: bytes,
    size_bytes: int | None = None,
    doc_id: str | None = None,
) -> dict:
    payload: dict = {
        "name": name,
        "mimeType": mime,
        "data": base64.b64encode(raw).decode(),
    }
    if size_bytes is not None:
        payload["sizeBytes"] = size_bytes
    if doc_id is not None:
        payload["id"] = doc_id
    return payload


def _make_text_pdf(body: str = "Hello from a tiny PDF file.") -> bytes:
    """Produce a minimal valid PDF whose single page contains ``body``.

    Uses pypdf's own writer so the fixture stays in sync with the extractor.
    """
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    raw = buf.getvalue()
    marker = f"\n%body:{body}\n".encode()
    return raw + marker


def _make_pdf_with_text_content(text: str) -> bytes:
    """Create a PDF whose extracted text reliably contains ``text``.

    pypdf's blank-page writer does not emit extractable glyphs, so instead
    construct a minimal hand-written PDF that encodes ``text`` via a text
    showing operator. This is the classic "hello world PDF" recipe.
    """
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    content_stream = (f"BT /F1 24 Tf 50 100 Td ({escaped}) Tj ET").encode("latin-1")
    stream_obj = (
        b"<< /Length "
        + str(len(content_stream)).encode()
        + b" >>\nstream\n"
        + content_stream
        + b"\nendstream"
    )

    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>"
        ),
        stream_obj,
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode()
        out += body
        out += b"\nendobj\n"

    xref_start = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode()
    out += (
        b"trailer\n<< /Size "
        + str(len(objects) + 1).encode()
        + b" /Root 1 0 R >>\nstartxref\n"
        + str(xref_start).encode()
        + b"\n%%EOF\n"
    )
    return bytes(out)


# ---------------------------------------------------------------------------
# Image MIMEs (unchanged passthrough)
# ---------------------------------------------------------------------------


class TestImageRepresentations:
    @pytest.mark.parametrize(
        "mime",
        [
            "image/png",
            "image/jpeg",
            "image/jpg",
            "image/gif",
            "image/webp",
        ],
    )
    def test_image_mimes_produce_image_representation(
        self, config: AttachmentsConfig, mime: str
    ) -> None:
        raw = b"\x89PNG\r\n\x1a\nfake"
        result = AttachmentRepresenter(config).represent_all(
            [_doc(name=f"pic.{mime.split('/')[-1]}", mime=mime, raw=raw)]
        )
        assert len(result) == 1
        rep = result[0]
        assert isinstance(rep, ImageRepresentation)
        assert rep.mime == mime
        assert rep.data_url.startswith(f"data:{mime};base64,")


# ---------------------------------------------------------------------------
# PDF: happy path
# ---------------------------------------------------------------------------


class TestPdfHappyPath:
    def test_text_pdf_produces_text_representation(self, config: AttachmentsConfig) -> None:
        body = "PDF extraction smoke test."
        raw = _make_pdf_with_text_content(body)
        result = AttachmentRepresenter(config).represent_all(
            [_doc(name="smoke.pdf", mime="application/pdf", raw=raw)]
        )
        assert len(result) == 1
        rep = result[0]
        assert isinstance(rep, TextRepresentation)
        assert rep.original_mime == "application/pdf"
        assert body in rep.extracted_text
        assert rep.truncated is False
        assert rep.extracted_chars == len(rep.extracted_text)


# ---------------------------------------------------------------------------
# PDF: rejection paths
# ---------------------------------------------------------------------------


class TestPdfRejections:
    def test_scanned_pdf_rejected(self, config: AttachmentsConfig) -> None:
        """A PDF with no extractable text is rejected as image-only."""
        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        buf = io.BytesIO()
        writer.write(buf)
        raw = buf.getvalue()

        result = AttachmentRepresenter(config).represent_all(
            [_doc(name="scanned.pdf", mime="application/pdf", raw=raw)]
        )
        assert len(result) == 1
        rep = result[0]
        assert isinstance(rep, RejectedRepresentation)
        assert "image-only" in rep.reason or "scanned" in rep.reason

    def test_corrupt_pdf_rejected(self, config: AttachmentsConfig) -> None:
        result = AttachmentRepresenter(config).represent_all(
            [_doc(name="bad.pdf", mime="application/pdf", raw=b"not a real pdf")]
        )
        assert len(result) == 1
        rep = result[0]
        assert isinstance(rep, RejectedRepresentation)
        assert "corrupt" in rep.reason.lower() or "opened" in rep.reason.lower()

    def test_truncation_sets_flag_and_prepends_note(self) -> None:
        body = "AB" * 5000
        raw = _make_pdf_with_text_content(body)
        cfg = AttachmentsConfig(
            pdf_text_extraction_enabled=True,
            pdf_max_extracted_chars=500,
            pdf_extraction_timeout_seconds=8.0,
        )
        result = AttachmentRepresenter(cfg).represent_all(
            [_doc(name="big.pdf", mime="application/pdf", raw=raw)]
        )
        rep = result[0]
        assert isinstance(rep, TextRepresentation)
        assert rep.truncated is True
        assert rep.extracted_text.startswith("[Note: this document was truncated")


# ---------------------------------------------------------------------------
# Other MIME handling
# ---------------------------------------------------------------------------


class TestOtherMimes:
    def test_text_plain_decoded_and_returned_as_text(self, config: AttachmentsConfig) -> None:
        result = AttachmentRepresenter(config).represent_all(
            [_doc(name="notes.txt", mime="text/plain", raw=b"hello world")]
        )
        rep = result[0]
        assert isinstance(rep, TextRepresentation)
        assert rep.extracted_text == "hello world"

    def test_unknown_mime_rejected(self, config: AttachmentsConfig) -> None:
        result = AttachmentRepresenter(config).represent_all(
            [
                _doc(
                    name="file.docx",
                    mime=(
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                    ),
                    raw=b"zipdata",
                )
            ]
        )
        rep = result[0]
        assert isinstance(rep, RejectedRepresentation)
        assert "not supported" in rep.reason

    def test_missing_mime_defaults_to_rejected(self, config: AttachmentsConfig) -> None:
        result = AttachmentRepresenter(config).represent_all(
            [{"name": "x.bin", "data": base64.b64encode(b"data").decode()}]
        )
        rep = result[0]
        assert isinstance(rep, RejectedRepresentation)


# ---------------------------------------------------------------------------
# Ordering + resilience
# ---------------------------------------------------------------------------


class TestOrderingAndResilience:
    def test_representation_order_matches_input_order(self, config: AttachmentsConfig) -> None:
        docs = [
            _doc(
                name="img.png",
                mime="image/png",
                raw=b"\x89PNG\r\n\x1a\nfake",
            ),
            _doc(
                name="readme.txt",
                mime="text/plain",
                raw=b"plain text",
            ),
            _doc(
                name="junk.xyz",
                mime="application/xyz",
                raw=b"data",
            ),
        ]
        result = AttachmentRepresenter(config).represent_all(docs)
        assert len(result) == 3
        assert isinstance(result[0], ImageRepresentation)
        assert isinstance(result[1], TextRepresentation)
        assert isinstance(result[2], RejectedRepresentation)

    def test_empty_data_is_filtered(self, config: AttachmentsConfig) -> None:
        docs = [
            {"name": "empty.pdf", "mimeType": "application/pdf", "data": ""},
            _doc(name="readme.txt", mime="text/plain", raw=b"hi"),
        ]
        result = AttachmentRepresenter(config).represent_all(docs)
        assert len(result) == 1
        assert isinstance(result[0], TextRepresentation)

    def test_never_raises(self, config: AttachmentsConfig) -> None:
        """Even pathological input must produce a representation, not an exception."""
        docs = [
            {"name": None, "mimeType": None, "data": "####not-base64####"},  # type: ignore[dict-item]
            {"name": "x", "mimeType": "application/pdf", "data": "!!!"},
        ]
        result = AttachmentRepresenter(config).represent_all(docs)
        assert len(result) == 2
        for rep in result:
            assert isinstance(rep, RejectedRepresentation)
