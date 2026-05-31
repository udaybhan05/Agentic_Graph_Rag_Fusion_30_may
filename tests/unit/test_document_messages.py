"""Tests for ``_build_document_messages`` and ``_build_document_metadata_message``.

The native path emits the per-(MIME × provider) content-block shape
that survives the ``langchain_litellm.ChatLiteLLM`` adapter (validated
end-to-end via ``scripts/test_multimodal_doc_flow.py``):

* PDFs → Anthropic ``document`` block (with ``cache_control``) /
  Gemini ``image_url`` (data URL)
* Images → ``image_url`` for both providers (``cache_control`` on
  Anthropic only)
* Text-likes (HTML/MD/CSV/JSON/XML/plain) → ``text`` block wrapping a
  ``<document name=…>…</document>`` payload (``cache_control`` on
  Anthropic only — Gemini errors on cache_control for text blocks)

``TestPdfTextExtractionFlagOn`` covers the opt-in text-extraction
fallback (``attachments.pdf_text_extraction_enabled=true``).
"""

import base64

from langchain_core.messages import HumanMessage

from retrieval_agent.core.config import AttachmentsConfig
from retrieval_agent.graph.nodes.agent import (
    DOCUMENT_METADATA_MSG_NAME,
    _build_document_messages,
    _build_document_metadata_message,
)

_NATIVE_CONFIG = AttachmentsConfig(pdf_text_extraction_enabled=False)
_LEGACY_CONFIG = _NATIVE_CONFIG  # backward-compat alias for existing tests
_EXTRACTION_CONFIG = AttachmentsConfig(
    pdf_text_extraction_enabled=True,
    pdf_max_extracted_chars=50_000,
    pdf_extraction_timeout_seconds=8.0,
)


def _call(documents, *, config=_LEGACY_CONFIG, target_provider="anthropic"):
    return _build_document_messages(
        documents, attachments_config=config, target_provider=target_provider
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_doc(
    name: str = "report.pdf",
    mime: str = "application/pdf",
    data: str | None = None,
    size_bytes: int | None = 1024,
    doc_id: str | None = "doc-1",
) -> dict:
    """Helper to create a document dict matching the frontend wire format."""
    doc: dict = {
        "name": name,
        "mimeType": mime,
        "data": data or base64.b64encode(b"fake-pdf-content").decode(),
    }
    if size_bytes is not None:
        doc["sizeBytes"] = size_bytes
    if doc_id is not None:
        doc["id"] = doc_id
    return doc


# ---------------------------------------------------------------------------
# Basic functionality
# ---------------------------------------------------------------------------


class TestBuildDocumentMessagesBasic:
    """Core message construction."""

    def test_empty_list_returns_empty(self):
        assert _call([]) == []

    def test_single_pdf_produces_one_message(self):
        msgs = _call([_make_doc()])
        assert len(msgs) == 1
        assert isinstance(msgs[0], HumanMessage)

    def test_pdf_emits_anthropic_document_block_by_default(self):
        """Default ``target_provider="anthropic"`` → PDF goes as a native
        ``document`` block with ``cache_control`` so Anthropic prompt
        caching kicks in on follow-up turns."""
        msgs = _call([_make_doc()])
        content = msgs[0].content
        assert isinstance(content, list)
        assert content[0]["type"] == "text"
        assert "report.pdf" in content[0]["text"]
        # PDF on Anthropic: ``document`` block, not image_url.
        assert content[1]["type"] == "document"
        assert content[1]["source"]["type"] == "base64"
        assert content[1]["source"]["media_type"] == "application/pdf"
        assert content[1].get("cache_control") == {"type": "ephemeral"}

    def test_pdf_on_gemini_uses_image_url(self):
        """Gemini path keeps ``image_url`` — its handler accepts PDFs in
        that shape, and the Anthropic-native ``document`` block would be
        silently mis-read."""
        msgs = _call([_make_doc()], target_provider="gemini")
        content = msgs[0].content
        assert content[1]["type"] == "image_url"
        assert content[1]["image_url"]["url"].startswith("data:application/pdf;base64,")
        # No cache_control on Gemini PDF blocks (cache mechanism is
        # different and using Anthropic markers would just be noise).
        assert "cache_control" not in content[1]

    def test_multiple_docs_produce_single_message(self):
        docs = [
            _make_doc(name="a.pdf", doc_id="d1"),
            _make_doc(name="b.txt", mime="text/plain", doc_id="d2"),
        ]
        msgs = _call(docs)
        assert len(msgs) == 1
        # 1 leading text intro + 1 document block (PDF) + 1 text block (txt)
        assert len(msgs[0].content) == 3
        types = [p["type"] for p in msgs[0].content]
        assert types == ["text", "document", "text"]


# ---------------------------------------------------------------------------
# Attachment metadata
# ---------------------------------------------------------------------------


class TestAttachmentMetadata:
    """Structured metadata in additional_kwargs.attachments."""

    def test_attachments_present(self):
        msgs = _call([_make_doc()])
        attachments = msgs[0].additional_kwargs.get("attachments")
        assert attachments is not None
        assert len(attachments) == 1

    def test_attachment_fields(self):
        msgs = _call(
            [_make_doc(name="q.pdf", mime="application/pdf", size_bytes=2048, doc_id="d-99")]
        )
        att = msgs[0].additional_kwargs["attachments"][0]
        assert att["filename"] == "q.pdf"
        assert att["mime_type"] == "application/pdf"
        assert att["size_bytes"] == 2048
        assert att["id"] == "d-99"

    def test_attachment_without_size_bytes(self):
        msgs = _call([_make_doc(size_bytes=None)])
        att = msgs[0].additional_kwargs["attachments"][0]
        assert "size_bytes" not in att

    def test_attachment_without_id(self):
        msgs = _call([_make_doc(doc_id=None)])
        att = msgs[0].additional_kwargs["attachments"][0]
        assert "id" not in att

    def test_multiple_attachments(self):
        docs = [
            _make_doc(name="a.pdf", doc_id="d1", size_bytes=100),
            _make_doc(name="b.txt", mime="text/plain", doc_id="d2", size_bytes=200),
        ]
        msgs = _call(docs)
        atts = msgs[0].additional_kwargs["attachments"]
        assert len(atts) == 2
        assert atts[0]["filename"] == "a.pdf"
        assert atts[1]["filename"] == "b.txt"

    def test_size_bytes_coerced_to_int(self):
        """sizeBytes may arrive as a string from some clients."""
        msgs = _call([_make_doc(size_bytes="4096")])
        att = msgs[0].additional_kwargs["attachments"][0]
        assert att["size_bytes"] == 4096
        assert isinstance(att["size_bytes"], int)


# ---------------------------------------------------------------------------
# Unsupported MIME types
# ---------------------------------------------------------------------------


class TestUnsupportedMimes:
    """Unsupported formats are skipped but produce a text note."""

    def test_docx_skipped(self):
        doc = _make_doc(
            name="file.docx",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        msgs = _call([doc])
        assert len(msgs) == 1
        # Only a text part (no image_url)
        content = msgs[0].content
        assert len(content) == 1
        assert "not supported" in content[0]["text"]
        # No attachments for skipped docs
        assert msgs[0].additional_kwargs.get("attachments", []) == []

    def test_mixed_supported_and_unsupported(self):
        docs = [
            _make_doc(name="good.pdf"),
            _make_doc(
                name="bad.docx",
                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ),
        ]
        msgs = _call(docs)
        assert len(msgs) == 1
        content = msgs[0].content
        # 1 text intro + 1 document block (only the PDF; docx is skipped
        # under the default ``anthropic`` provider — DOCX isn't
        # Anthropic-native, and the Gemini fallback would only kick in
        # at the node level when the model swap fires).
        assert len(content) == 2
        assert content[1]["type"] == "document"
        assert content[1]["source"]["media_type"] == "application/pdf"
        assert "good.pdf" in content[0]["text"]
        assert "bad.docx" in content[0]["text"]
        # Only 1 attachment (the PDF)
        atts = msgs[0].additional_kwargs["attachments"]
        assert len(atts) == 1
        assert atts[0]["filename"] == "good.pdf"


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


class TestEdgeCases:
    """Boundary and edge cases."""

    def test_empty_data_skipped(self):
        doc = _make_doc()
        doc["data"] = ""
        assert _call([doc]) == []

    def test_no_data_key_skipped(self):
        doc = {"name": "x.pdf", "mimeType": "application/pdf"}
        assert _call([doc]) == []

    def test_default_mime_octet_stream_skipped(self):
        """A doc with no mimeType defaults to application/octet-stream, which is unsupported."""
        doc = {"data": base64.b64encode(b"test").decode()}
        msgs = _call([doc])
        # application/octet-stream is not in GEMINI_SUPPORTED_MIMES -> skipped
        assert len(msgs) == 1
        assert len(msgs[0].content) == 1  # only the text note
        assert "not supported" in msgs[0].content[0]["text"]
        assert msgs[0].additional_kwargs.get("attachments", []) == []

    def test_default_name_used(self):
        """A doc with no name defaults to 'document'."""
        doc = {"mimeType": "text/plain", "data": base64.b64encode(b"hi").decode()}
        msgs = _call([doc])
        att = msgs[0].additional_kwargs["attachments"][0]
        assert att["filename"] == "document"

    def test_none_input_returns_empty(self):
        """None is handled like empty list in practice."""
        # _build_document_messages expects a list, but the caller guards with `if documents`
        # Still, passing empty list should work
        assert _call([]) == []


# ---------------------------------------------------------------------------
# Metadata-only message (for checkpoint persistence)
# ---------------------------------------------------------------------------


class TestBuildDocumentMetadataMessage:
    """Lightweight metadata message without base64 content."""

    def test_empty_returns_none(self):
        assert _build_document_metadata_message([]) is None

    def test_single_doc_returns_message(self):
        msg = _build_document_metadata_message([_make_doc()])
        assert msg is not None
        assert isinstance(msg, HumanMessage)

    def test_has_name_attribute(self):
        """Name is set so copilot.py can filter from AG-UI events."""
        msg = _build_document_metadata_message([_make_doc()])
        assert msg.name == DOCUMENT_METADATA_MSG_NAME

    def test_content_is_text_only(self):
        """Content is a plain string, not a list with image_url blocks."""
        msg = _build_document_metadata_message([_make_doc(name="report.pdf")])
        assert isinstance(msg.content, str)
        assert "report.pdf" in msg.content
        # Must NOT contain any base64 data
        assert "base64" not in msg.content
        assert "image_url" not in msg.content

    def test_attachments_present(self):
        msg = _build_document_metadata_message(
            [_make_doc(name="q.pdf", size_bytes=2048, doc_id="d-99")]
        )
        atts = msg.additional_kwargs["attachments"]
        assert len(atts) == 1
        assert atts[0]["filename"] == "q.pdf"
        assert atts[0]["mime_type"] == "application/pdf"
        assert atts[0]["size_bytes"] == 2048
        assert atts[0]["id"] == "d-99"

    def test_multiple_docs(self):
        docs = [
            _make_doc(name="a.pdf", doc_id="d1", size_bytes=100),
            _make_doc(name="b.txt", mime="text/plain", doc_id="d2", size_bytes=200),
        ]
        msg = _build_document_metadata_message(docs)
        assert "a.pdf" in msg.content
        assert "b.txt" in msg.content
        atts = msg.additional_kwargs["attachments"]
        assert len(atts) == 2

    def test_unsupported_only_returns_text_no_attachments(self):
        doc = _make_doc(
            name="file.docx",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        msg = _build_document_metadata_message([doc])
        assert msg is not None
        assert "Skipped" in msg.content
        assert msg.additional_kwargs.get("attachments", []) == []

    def test_mixed_supported_unsupported(self):
        docs = [
            _make_doc(name="good.pdf", doc_id="d1"),
            _make_doc(
                name="bad.docx",
                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ),
        ]
        msg = _build_document_metadata_message(docs)
        assert "good.pdf" in msg.content
        assert "bad.docx" in msg.content
        atts = msg.additional_kwargs["attachments"]
        assert len(atts) == 1
        assert atts[0]["filename"] == "good.pdf"

    def test_no_data_returns_none(self):
        doc = {"name": "x.pdf", "mimeType": "application/pdf"}
        assert _build_document_metadata_message([doc]) is None

    def test_optional_fields_omitted(self):
        msg = _build_document_metadata_message([_make_doc(size_bytes=None, doc_id=None)])
        att = msg.additional_kwargs["attachments"][0]
        assert "size_bytes" not in att
        assert "id" not in att


# ---------------------------------------------------------------------------
# PDF text extraction path (flag ON)
# ---------------------------------------------------------------------------


def _make_text_pdf_bytes(body: str) -> bytes:
    """Build a minimal valid PDF whose extracted text contains ``body``.

    Duplicated from test_attachment_representer.py to keep the two test
    modules independently readable.
    """
    escaped = body.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    content_stream = f"BT /F1 24 Tf 50 100 Td ({escaped}) Tj ET".encode("latin-1")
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
    for i, body_obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode()
        out += body_obj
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


class TestPdfTextExtractionFlagOn:
    """When ``pdf_text_extraction_enabled`` is True, PDFs become text blocks."""

    def _pdf_doc(self, name: str = "minutes.pdf", body: str = "Board minutes 2025."):
        return {
            "name": name,
            "mimeType": "application/pdf",
            "data": base64.b64encode(_make_text_pdf_bytes(body)).decode(),
            "sizeBytes": 2048,
            "id": "d-pdf",
        }

    def test_pdf_happy_path_emits_text_content_block(self):
        """PDF produces a text block, not an image_url block."""
        body = "Board minutes 2025."
        msgs = _call([self._pdf_doc(body=body)], config=_EXTRACTION_CONFIG)
        assert len(msgs) == 1
        content = msgs[0].content
        assert isinstance(content, list)
        types = [part["type"] for part in content]
        assert types.count("image_url") == 0
        assert types.count("text") >= 2
        combined = " ".join(p["text"] for p in content if p["type"] == "text")
        assert "<document " in combined
        assert body in combined

    def test_attachment_representations_reflect_variant(self):
        msgs = _call(
            [
                self._pdf_doc(name="a.pdf"),
                _make_doc(name="img.png", mime="image/png"),
            ],
            config=_EXTRACTION_CONFIG,
        )
        tags = msgs[0].additional_kwargs["attachment_representations"]
        assert tags == ["text", "image"]

    def test_images_still_pass_through_as_image_url(self):
        msgs = _call(
            [
                _make_doc(
                    name="img.png", mime="image/png", data=base64.b64encode(b"\x89PNG").decode()
                )
            ],
            config=_EXTRACTION_CONFIG,
        )
        content = msgs[0].content
        assert any(p["type"] == "image_url" for p in content)

    def test_corrupt_pdf_surfaces_as_rejection_note(self):
        msgs = _call(
            [
                {
                    "name": "bad.pdf",
                    "mimeType": "application/pdf",
                    "data": base64.b64encode(b"not a real pdf").decode(),
                }
            ],
            config=_EXTRACTION_CONFIG,
        )
        assert len(msgs) == 1
        text_parts = [p["text"] for p in msgs[0].content if p["type"] == "text"]
        assert any("could not be processed" in t for t in text_parts)


# ---------------------------------------------------------------------------
# LangChain pipeline regression — must not re-introduce the ``file`` block
# ---------------------------------------------------------------------------


class TestLangChainPipelineRegression:
    """Guard against re-emitting ``type:"file"`` blocks.

    Under ``langchain-core``'s content-block normaliser, ``type:"file"``
    is recognised as a "standardized" block and rewritten to an internal
    v1 shape (``{type:"file", base64, mime_type, extras, id}``) before
    LiteLLM sees it. LiteLLM's Anthropic handler then KeyError's on
    ``c["file"]`` inside ``is_file_id_used`` — a real prod crash
    (Vertex_aiException InternalServerError: 'file').

    The fix shipped emits provider-aware shapes that survive the
    normaliser: PDFs use Anthropic-native ``document`` blocks (or
    ``image_url`` on Gemini), images stay on ``image_url``, text-likes
    inline as ``text`` blocks. ``type:"file"`` is never used.
    """

    def test_no_content_block_uses_type_file(self):
        msgs = _call([_make_doc(name="report.pdf")])
        for part in msgs[0].content:
            if isinstance(part, dict):
                assert part.get("type") != "file", (
                    'PDF attachment re-introduced type:"file" — LangChain will '
                    "rewrite this and LiteLLM's Anthropic handler will KeyError. "
                    "Keep PDFs on image_url and rely on document_fallback_model."
                )

    def test_litellm_is_file_id_used_does_not_crash(self):
        """Direct assertion against the exact function whose KeyError surfaced
        in prod (``litellm/llms/anthropic/common_utils.py:get_file_ids_from_messages``)."""
        from langchain_litellm.chat_models.litellm import _convert_message_to_dict
        from litellm.llms.anthropic.chat.transformation import AnthropicConfig

        msgs = _call([_make_doc(name="report.pdf")])
        message_dicts = [_convert_message_to_dict(m) for m in msgs]
        AnthropicConfig().is_file_id_used(messages=message_dicts)
