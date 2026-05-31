"""End-to-end document-upload experiment harness.

Replays what FE + glass-box-be end up sending to the retrieval-agent and
lets us control every axis independently (MIME type, filename, payload
bytes). The goal is to answer, for any bug report involving attachments:

    * Does the agent receive the MIME the FE thinks it's sending?
    * Does the agent read the attached document or delegate to a tool?
    * Which model / fallback / reasoning effort actually ran?
    * Does renaming a PDF to ``.docx`` (or vice versa) change anything?

Usage:

    # 1. Port-forward to dev (or start a local agent on 8005)
    kubectl port-forward -n ignition-internal svc/retrieval-agents 8005:8001

    # 2. Run the preset matrix against the dev pod:
    uv run python scripts/experiment_document_uploads.py --matrix

    # 3. Or point it at your own file:
    uv run python scripts/experiment_document_uploads.py \
        --file path/to/foo.docx --mime application/pdf --rename foo.pdf \
        --query "what is in this file?"

Notes:
    * We talk to the agent's AG-UI endpoint directly (``/copilot``).
      glass-box-be is a passthrough proxy for the chat path, so skipping
      it changes nothing agent-side. The upload path (pdf-converter) is
      already covered by glass-box-be and is out of scope here — we send
      the final bytes directly.
    * Sample documents are fetched from public URLs on first run and
      cached in ``/tmp/ra_experiment_samples/``.
    * The script prints a compact per-case summary; the raw SSE events
      are dumped to ``/tmp/ra_experiment_runs/<case>.jsonl`` for deeper
      investigation.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import dataclasses as dc
import json
import mimetypes
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

DEFAULT_AGENT_URL = "http://localhost:8005"
SAMPLES_DIR = Path("/tmp/ra_experiment_samples")
RUNS_DIR = Path("/tmp/ra_experiment_runs")


# ── Sample generators (all offline, no CDN) ─────────────────────────────
# Every sample carries a unique verifiable marker string so, when the
# agent answers, we can eyeball whether it actually read the right file.


_PDF_MARKER = "Experiment PDF marker: quarterly revenue was 42M EUR in FY25."
_DOCX_MARKER = "Experiment DOCX marker: Q4 growth was 17 percent."
_XLSX_MARKER_ROWS = [
    ("Country", "Revenue_2025_EUR_M"),
    ("Denmark", "18.4"),
    ("Netherlands", "22.1"),
    ("Germany", "31.7"),
]
_PPTX_MARKER = "Experiment PPTX marker: Ignition roadmap FY26 strategy."


def _make_minimal_pdf(body: str) -> bytes:
    """Build a 1-page text PDF with ``body`` in Helvetica. Hand-rolled so
    we avoid a reportlab dependency just for the fixture."""
    # Escape PDF-string specials per § 7.3.4.2 of the PDF 1.7 spec.
    esc = body.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 14 Tf 50 720 Td ({esc}) Tj ET".encode("latin-1")
    stream_obj = (
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"
    )
    objs: list[bytes] = [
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
    for i, payload in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + payload + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n".encode() + b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode()
    out += (
        b"trailer\n<< /Size "
        + str(len(objs) + 1).encode()
        + b" /Root 1 0 R >>\nstartxref\n"
        + str(xref).encode()
        + b"\n%%EOF\n"
    )
    return bytes(out)


def _make_minimal_docx(body: str) -> bytes:
    """Build a minimal valid DOCX (OOXML ZIP with 4 entries)."""
    import io
    import zipfile

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{body}</w:t></w:r></w:p></w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document_xml)
    return buf.getvalue()


def _make_minimal_xlsx(rows: list[tuple[str, ...]]) -> bytes:
    """Build a minimal valid XLSX with the given cell rows (all strings)."""
    import io
    import zipfile

    sheet_rows = []
    for r, row in enumerate(rows, start=1):
        cells = "".join(
            f'<c r="{chr(ord("A") + c)}{r}" t="inlineStr"><is><t>{val}</t></is></c>'
            for c, val in enumerate(row)
        )
        sheet_rows.append(f'<row r="{r}">{cells}</row>')
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(sheet_rows)}</sheetData></worksheet>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


def _make_minimal_pptx(body: str) -> bytes:
    """Build a minimal valid PPTX with one slide containing ``body``."""
    import io
    import zipfile

    slide_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        "<p:cSld><p:spTree>"
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        "<p:grpSpPr/>"
        "<p:sp>"
        '<p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        "<p:spPr/>"
        f"<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>{body}</a:t></a:r></a:p></p:txBody>"
        "</p:sp>"
        "</p:spTree></p:cSld></p:sld>"
    )
    presentation_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst></p:presentation>'
    )
    presentation_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
        'Target="slides/slide1.xml"/>'
        "</Relationships>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/ppt/presentation.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        '<Override PartName="/ppt/slides/slide1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="ppt/presentation.xml"/>'
        "</Relationships>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("ppt/presentation.xml", presentation_xml)
        zf.writestr("ppt/_rels/presentation.xml.rels", presentation_rels)
        zf.writestr("ppt/slides/slide1.xml", slide_xml)
    return buf.getvalue()


# Tiny 1×1 red PNG — inline so we don't depend on a CDN.
_SAMPLE_PNG_BYTES: bytes = bytes.fromhex(
    "89504e470d0a1a0a0000000d494844520000000100000001"
    "0806000000"
    "1f15c4890000000d49444154789c63f8cfc0f00f00030501"
    "01a2f9c8eb0000000049454e44ae426082"
)


# Sample file → bytes generator. Each file has unique content so we can
# eyeball whether the agent read the *right* one in a multi-doc matrix.
SAMPLE_GENERATORS: dict[str, callable[[], bytes]] = {
    "sample.pdf": lambda: _make_minimal_pdf(_PDF_MARKER),
    "sample.docx": lambda: _make_minimal_docx(_DOCX_MARKER),
    "sample.xlsx": lambda: _make_minimal_xlsx(_XLSX_MARKER_ROWS),
    "sample.pptx": lambda: _make_minimal_pptx(_PPTX_MARKER),
    "sample.png": lambda: _SAMPLE_PNG_BYTES,
}

OFFICE_MIMES: dict[str, str] = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "doc": "application/msword",
    "xls": "application/vnd.ms-excel",
    "ppt": "application/vnd.ms-powerpoint",
}


# ── Case definition ────────────────────────────────────────────────────


@dc.dataclass
class Case:
    """One experiment cell.

    ``source_file`` names the file we read bytes from (resolved against the
    samples cache). ``advertised_mime`` / ``advertised_name`` are what the
    agent sees — they may deliberately mismatch the underlying bytes to
    reproduce the exact scenarios we've been debugging.
    """

    label: str
    source_file: str
    advertised_mime: str
    advertised_name: str
    query: str = "Summarise this file in 3 bullets."


def _preset_matrix() -> list[Case]:
    return [
        Case(
            "A. PDF bytes + application/pdf + .pdf name (baseline)",
            "sample.pdf",
            "application/pdf",
            "sample.pdf",
        ),
        Case(
            "B. PDF bytes + application/pdf + .docx name (FE dev's claim)",
            "sample.pdf",
            "application/pdf",
            "sample.docx",
        ),
        Case(
            "C. PDF bytes + docx MIME + .docx name (wrong MIME, right bytes)",
            "sample.pdf",
            OFFICE_MIMES["docx"],
            "sample.docx",
        ),
        Case(
            "D. DOCX bytes + application/pdf + .pdf name (lying MIME)",
            "sample.docx",
            "application/pdf",
            "sample.pdf",
        ),
        Case(
            "E. DOCX bytes + docx MIME + .docx name (old-style, pre-FE-fix)",
            "sample.docx",
            OFFICE_MIMES["docx"],
            "sample.docx",
        ),
        Case(
            "F. PNG bytes + image/png (image baseline)",
            "sample.png",
            "image/png",
            "sample.png",
        ),
        Case(
            "G. XLSX bytes + xlsx MIME (raw office, unsupported)",
            "sample.xlsx",
            OFFICE_MIMES["xlsx"],
            "sample.xlsx",
        ),
        Case(
            "H. PPTX bytes + pptx MIME (raw office, unsupported)",
            "sample.pptx",
            OFFICE_MIMES["pptx"],
            "sample.pptx",
        ),
    ]


# ── Sample materialisation ─────────────────────────────────────────────


def _ensure_samples(force: bool = False) -> None:
    """Generate every sample file locally. No network calls, no CDN
    flakiness — each file carries a unique marker string so the agent's
    answer proves it actually read the bytes (not just the filename)."""
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    for name, gen in SAMPLE_GENERATORS.items():
        path = SAMPLES_DIR / name
        if path.exists() and not force and path.stat().st_size > 0:
            continue
        blob = gen()
        path.write_bytes(blob)
        print(f"  generated {name} ({len(blob):,} bytes)", file=sys.stderr)


# ── Agent request / response ───────────────────────────────────────────


def _build_document(source_bytes: bytes, name: str, mime: str) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid4()),
        "fileId": str(uuid.uuid4()),
        "name": name,
        "mimeType": mime,
        "data": base64.b64encode(source_bytes).decode(),
        "sizeBytes": len(source_bytes),
    }


def _build_tools() -> list[dict[str, Any]]:
    # Match what glass-box-be forwards in a normal chat turn — all the
    # non-domain utility tools plus emagine KB. Kept light on purpose;
    # extend if reproducing bugs that require a richer tool palette.
    tool_ids = [
        "emagine_vector_search",
        "perplexity_search",
        "perplexity_ask",
        "date_time",
        "summarize",
        "currency_converter",
        "mermaid_chart",
        "analyze_and_plan",
        "request_clarification",
    ]
    return [{"name": tid, "description": "", "parameters": {}} for tid in tool_ids]


async def _run_case(case: Case, agent_url: str, user_id: str) -> dict[str, Any]:
    src = SAMPLES_DIR / case.source_file
    if not src.exists():
        return {"label": case.label, "error": f"missing sample {src}"}

    raw = src.read_bytes()
    magic = raw[:8]
    doc = _build_document(raw, case.advertised_name, case.advertised_mime)

    run_id = f"exp_{uuid.uuid4().hex[:8]}"
    thread_id = f"exp_{uuid.uuid4().hex[:12]}"

    input_data = {
        "run_id": run_id,
        "thread_id": thread_id,
        "messages": [
            {
                "id": f"msg_{uuid.uuid4().hex[:8]}",
                "role": "user",
                "content": case.query,
            }
        ],
        "tools": _build_tools(),
        "context": [],
        "state": {"documents": [doc]},
        "forwarded_props": {
            "user_id": user_id,
            "department": "experiment",
            "role": "user",
        },
    }

    events: list[dict[str, Any]] = []
    started = time.monotonic()
    http_status: int | None = None

    correlation_id = str(uuid.uuid4())
    async with httpx.AsyncClient(timeout=180.0) as client:
        try:
            async with client.stream(
                "POST",
                f"{agent_url.rstrip('/')}/copilot",
                json=input_data,
                headers={
                    "Accept": "text/event-stream",
                    "X-Correlation-ID": correlation_id,
                },
            ) as response:
                http_status = response.status_code
                if response.status_code != 200:
                    body = await response.aread()
                    return {
                        "label": case.label,
                        "http_status": http_status,
                        "error": body.decode(errors="replace")[:400],
                        "correlation_id": correlation_id,
                    }
                async for line in response.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    try:
                        events.append(json.loads(line[6:]))
                    except json.JSONDecodeError:
                        continue
        except Exception as exc:  # noqa: BLE001
            return {
                "label": case.label,
                "error": f"stream error: {exc}",
                "correlation_id": correlation_id,
            }

    elapsed = time.monotonic() - started

    # Dump raw events for forensic reads
    safe = case.label.replace(" ", "_").replace("/", "_")[:80]
    dump = RUNS_DIR / f"{safe}.jsonl"
    dump.write_text("\n".join(json.dumps(e) for e in events))

    summary = _summarise(events)
    summary.update(
        {
            "label": case.label,
            "advertised_mime": case.advertised_mime,
            "advertised_name": case.advertised_name,
            "source_file": case.source_file,
            "source_bytes": len(raw),
            "magic_bytes": magic.hex(),
            "magic_ascii": "".join(chr(b) if 32 <= b < 127 else "." for b in magic),
            "http_status": http_status,
            "wallclock_s": round(elapsed, 2),
            "event_count": len(events),
            "dump": str(dump),
            "correlation_id": correlation_id,
        }
    )
    return summary


# ── Event summarisation ────────────────────────────────────────────────


def _summarise(events: list[dict[str, Any]]) -> dict[str, Any]:
    final_text: list[str] = []
    tool_calls: list[str] = []
    state_snapshot: dict[str, Any] | None = None
    run_error: str | None = None

    for ev in events:
        t = ev.get("type", "")
        if t == "TEXT_MESSAGE_CONTENT":
            if (delta := ev.get("delta")) is not None:
                final_text.append(str(delta))
        elif t == "TOOL_CALL_START":
            tool_calls.append(str(ev.get("toolCallName", "?")))
        elif t == "STATE_SNAPSHOT":
            snap = ev.get("snapshot")
            if isinstance(snap, dict):
                state_snapshot = snap
        elif t == "RUN_ERROR":
            run_error = str(ev.get("message", ""))[:400]

    answer = "".join(final_text).strip()
    exec_meta: dict[str, Any] = {}
    if state_snapshot:
        em = state_snapshot.get("execution_meta")
        if isinstance(em, dict):
            exec_meta = em

    return {
        "tool_calls": tool_calls,
        "tool_call_count": len(tool_calls),
        "answer_chars": len(answer),
        "answer_preview": answer[:240],
        "model_id": exec_meta.get("model_id", ""),
        "configured_model_id": exec_meta.get("configured_model_id", ""),
        "fallback_reason": exec_meta.get("model_fallback_reason", ""),
        "confidence": exec_meta.get("confidence", ""),
        "grounding": exec_meta.get("grounding", ""),
        "total_latency_ms": exec_meta.get("total_latency_ms", 0),
        "source_count": exec_meta.get("source_count", 0),
        "run_error": run_error,
    }


# ── Reporting ──────────────────────────────────────────────────────────


def _print_report(results: list[dict[str, Any]]) -> None:
    for r in results:
        print()
        print("=" * 100)
        print(r.get("label"))
        print("=" * 100)
        if r.get("error"):
            print(f"  ERROR: {r['error']}")
            if r.get("http_status"):
                print(f"  http_status: {r['http_status']}")
            if cid := r.get("correlation_id"):
                print(f"  correlation: {cid}")
            continue
        print(
            f"  sent: mime={r['advertised_mime']}  "
            f"name={r['advertised_name']}  "
            f"bytes={r['source_bytes']:,}  "
            f"magic={r['magic_ascii']!r} ({r['magic_bytes']})"
        )
        print(
            f"  ran:  model={r['model_id'] or '?':40s}  fallback={r['fallback_reason'] or 'none'}"
        )
        print(
            f"        tool_calls={r['tool_call_count']} {r['tool_calls'] or ''}  "
            f"conf={r['confidence']} / grd={r['grounding']}  "
            f"latency={r['total_latency_ms']}ms  "
            f"wall={r['wallclock_s']}s"
        )
        if r.get("run_error"):
            print(f"  RUN_ERROR: {r['run_error']}")
        print(f"  answer[{r['answer_chars']}ch]: {r['answer_preview']!r}")
        print(f"  events → {r['dump']}  correlation={r['correlation_id']}")


# ── CLI ────────────────────────────────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--agent-url", default=DEFAULT_AGENT_URL)
    parser.add_argument("--user-id", default="experiment-user")
    parser.add_argument("--matrix", action="store_true", help="Run the preset case matrix")
    parser.add_argument("--refresh-samples", action="store_true")
    parser.add_argument("--file", action="append", default=[], help="Path to a file to send")
    parser.add_argument(
        "--mime",
        action="append",
        default=[],
        help="Override advertised MIME for the paired --file (else guessed)",
    )
    parser.add_argument(
        "--rename",
        action="append",
        default=[],
        help="Rename the advertised filename for the paired --file",
    )
    parser.add_argument("--query", default="Summarise this file in 3 bullets.")
    args = parser.parse_args()

    if not args.matrix and not args.file:
        parser.error("pass --matrix or at least one --file")

    async def run() -> None:
        _ensure_samples(force=args.refresh_samples)

        cases: list[Case] = []
        if args.matrix:
            cases.extend(_preset_matrix())
        for i, path in enumerate(args.file):
            p = Path(path).expanduser()
            if not p.exists():
                print(f"skipping missing file {p}", file=sys.stderr)
                continue
            # Copy user-provided file into samples dir so _run_case can resolve it
            cached = SAMPLES_DIR / p.name
            if cached.resolve() != p.resolve():
                cached.write_bytes(p.read_bytes())
            mime = args.mime[i] if i < len(args.mime) else None
            if not mime:
                mime, _ = mimetypes.guess_type(p.name)
                mime = mime or "application/octet-stream"
            name = args.rename[i] if i < len(args.rename) else p.name
            cases.append(
                Case(
                    label=f"USER {i}: {p.name} as {mime} (name={name})",
                    source_file=p.name,
                    advertised_mime=mime,
                    advertised_name=name,
                    query=args.query,
                )
            )

        results = []
        for case in cases:
            print(f"\n▶ running: {case.label}", file=sys.stderr)
            results.append(await _run_case(case, args.agent_url, args.user_id))
        _print_report(results)

    asyncio.run(run())


if __name__ == "__main__":
    main()
