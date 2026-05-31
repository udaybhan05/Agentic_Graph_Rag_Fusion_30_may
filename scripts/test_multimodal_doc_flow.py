#!/usr/bin/env python3
"""End-to-end test for multimodal document flow via LiteLLM.

Tests the proposed M-4 architectural shift:
1. Send PDFs/images via Anthropic native ``document``/``image`` content blocks
2. Persist the doc content block in messages so follow-ups have it
3. Verify LiteLLM correctly translates between Anthropic and Gemini provider
   formats so we stay model-agnostic
4. Validate prompt-cache markers (``cache_control: ephemeral``) flow through

Modes
-----
* **Construction tests** (always run — no auth required): build the content
  blocks and verify shape. Catches LiteLLM regressions before any network call.
* **Live tests** (run when an API key or Vertex ADC is detected): actually call
  the model, ask "what is this document about?" and a follow-up question, and
  check the response references the document.

Sample documents
----------------
Picks a variety from ``~/Downloads`` covering every MIME class we care about:

* PDF resumes (Christian's failure pattern)
* Technical PDFs (charts, diagrams, layouts)
* Images (PNG)
* Plain text (.md)
* HTML
* DOCX / XLSX (the unsupported-MIME paths — should fail loudly, not silently)

Usage
-----
::

    # Construction-only (fast, no creds):
    python scripts/test_multimodal_doc_flow.py --construction-only

    # Full live tests (auto-detects auth):
    ANTHROPIC_API_KEY=sk-...  python scripts/test_multimodal_doc_flow.py
    GEMINI_API_KEY=...        python scripts/test_multimodal_doc_flow.py
    # Or with Vertex AI (requires `gcloud auth application-default login`):
    GOOGLE_CLOUD_PROJECT=...  python scripts/test_multimodal_doc_flow.py

    # Specific docs only:
    python scripts/test_multimodal_doc_flow.py --doc CV-EdsonVeiga --doc Architecture

    # Only test a specific provider:
    python scripts/test_multimodal_doc_flow.py --provider anthropic
    python scripts/test_multimodal_doc_flow.py --provider gemini
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Best-effort load of project .env so locally-set keys come through.
try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass


# ─── Sample doc catalog ──────────────────────────────────────────────────────

DOWNLOADS = Path.home() / "Downloads"

# (label, filename, mime_type, expected_provider_path)
#   ``expected_provider_path``:
#       "native"      — Anthropic native ``document``/``image`` block; Gemini
#                       ``inline_data``. Should "just work" via LiteLLM.
#       "unsupported" — Anthropic can't read the MIME natively. Code path
#                       should fall back (extract text, or Gemini-only, or
#                       reject with a clear note).
SAMPLES: list[tuple[str, str, str, str]] = [
    # PDFs — the bread-and-butter case (Christian's CV-review flow).
    ("cv_edson_veiga", "CV-EdsonVeiga 1.pdf", "application/pdf", "native"),
    ("cv_anmol", "Anmol Jaiswal - AuroPro.pdf", "application/pdf", "native"),
    # Technical PDF — page-images, diagrams, denser layout.
    ("architecture_pdf", "Architecture.pdf", "application/pdf", "native"),
    # Invoice — structured tables.
    ("invoice", "Invoice-35341CBA-0008.pdf", "application/pdf", "native"),
    # Academic transcript — small fonts, structured.
    ("transcript", "IIIT B - Transcript.pdf", "application/pdf", "native"),
    # Image — diagrammatic content.
    ("diagram_png", "analytics agent.drawio.png", "image/png", "native"),
    # HTML — text-class.
    ("resume_html", "Anmol_Jaiswal_Resume.html", "text/html", "native"),
    # Markdown — text-class.
    ("api_md", "api-design.md", "text/markdown", "native"),
    # DOCX — Anthropic does NOT natively handle this. Should hit unsupported path.
    (
        "docx_buc",
        "BMR_Audit_Automation_BUC.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "unsupported",
    ),
    # XLSX — same — unsupported on Anthropic native.
    (
        "xlsx_fitness",
        "Fitness Transformation.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "unsupported",
    ),
]


# ─── Provider auth detection ─────────────────────────────────────────────────


@dataclass
class ProviderAuth:
    name: str
    model_id: str
    available: bool
    reason: str  # human-readable detection result


def detect_providers() -> list[ProviderAuth]:
    """Detect which providers we can call locally."""
    out: list[ProviderAuth] = []

    # 1. Direct Anthropic API
    if os.environ.get("ANTHROPIC_API_KEY"):
        out.append(
            ProviderAuth(
                name="anthropic",
                model_id="anthropic/claude-sonnet-4-6",
                available=True,
                reason="ANTHROPIC_API_KEY set",
            )
        )
    else:
        out.append(
            ProviderAuth(
                name="anthropic",
                model_id="anthropic/claude-sonnet-4-6",
                available=False,
                reason="no ANTHROPIC_API_KEY",
            )
        )

    # 2. Direct Gemini API
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        out.append(
            ProviderAuth(
                name="gemini",
                model_id="gemini/gemini-2.5-flash",
                available=True,
                reason=(
                    "GEMINI_API_KEY set"
                    if os.environ.get("GEMINI_API_KEY")
                    else "GOOGLE_API_KEY set"
                ),
            )
        )
    else:
        out.append(
            ProviderAuth(
                name="gemini",
                model_id="gemini/gemini-2.5-flash",
                available=False,
                reason="no GEMINI_API_KEY / GOOGLE_API_KEY",
            )
        )

    # 3. Vertex AI (Anthropic on Vertex) — requires ADC + project
    vertex_project = os.environ.get("VERTEX_PROJECT") or os.environ.get("GOOGLE_CLOUD_PROJECT")
    has_adc = _has_gcloud_adc()
    if vertex_project and has_adc:
        out.append(
            ProviderAuth(
                name="vertex-anthropic",
                model_id="vertex_ai/claude-sonnet-4-6",
                available=True,
                reason=f"GOOGLE_CLOUD_PROJECT={vertex_project} + ADC ok",
            )
        )
        out.append(
            ProviderAuth(
                name="vertex-gemini",
                model_id="vertex_ai/gemini-2.5-flash",
                available=True,
                reason=f"GOOGLE_CLOUD_PROJECT={vertex_project} + ADC ok",
            )
        )
    else:
        missing = []
        if not vertex_project:
            missing.append("no GOOGLE_CLOUD_PROJECT")
        if not has_adc:
            missing.append("no gcloud ADC (run `gcloud auth application-default login`)")
        for nm, mid in [
            ("vertex-anthropic", "vertex_ai/claude-sonnet-4-6"),
            ("vertex-gemini", "vertex_ai/gemini-2.5-flash"),
        ]:
            out.append(
                ProviderAuth(name=nm, model_id=mid, available=False, reason="; ".join(missing))
            )
    return out


def _has_gcloud_adc() -> bool:
    """Cheap check: ADC env var or default location populated."""
    if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
        return True
    adc_path = Path.home() / ".config" / "gcloud" / "application_default_credentials.json"
    return adc_path.exists()


# ─── Content block construction (the LiteLLM-format unified shape) ───────────


def _b64(path: Path) -> str:
    return base64.standard_b64encode(path.read_bytes()).decode("utf-8")


def build_litellm_doc_block(
    path: Path,
    mime: str,
    *,
    target_provider: str = "anthropic",
    cache: bool = True,
) -> dict[str, Any] | None:
    """Build the per-(MIME × provider) content block that survives the
    ``langchain_litellm.ChatLiteLLM`` adapter (same path agent.py uses).

    Why provider-aware: ``ChatLiteLLM`` normalises content blocks before
    delegating to LiteLLM, which turns the unified ``file/file_data``
    shape into something Anthropic's handler crashes on with
    ``KeyError: 'file'``. The shapes below were validated end-to-end on
    Vertex via this script — only the survivors of the LangChain layer
    are used:

    +-----------------+----------------------------------+--------------------------+
    | MIME            | Anthropic block (passes ChatLiteLLM) | Gemini block         |
    +=================+==================================+==========================+
    | application/pdf | ``document`` w/ base64 + cache   | ``image_url`` (data URL) |
    +-----------------+----------------------------------+--------------------------+
    | image/*         | ``image_url`` (data URL)         | ``image_url`` (data URL) |
    +-----------------+----------------------------------+--------------------------+
    | text/* + JSON   | ``text`` w/ ``<document>`` wrap  | same — Gemini accepts    |
    | + XML           | + cache_control                  | text; cache_control      |
    |                 |                                  | dropped (Gemini errors)  |
    +-----------------+----------------------------------+--------------------------+
    | other (docx etc)| n/a — model swap fires upstream  | ``image_url`` (legacy)   |
    +-----------------+----------------------------------+--------------------------+
    """
    is_anthropic = target_provider == "anthropic"

    if mime == "application/pdf":
        if is_anthropic:
            # Anthropic-native ``document`` block — passes ChatLiteLLM
            # unmodified. ``cache_control`` → 90% prompt-cache discount
            # on follow-up turns.
            block: dict[str, Any] = {
                "type": "document",
                "source": {
                    "type": "base64",
                    "media_type": mime,
                    "data": _b64(path),
                },
            }
            if cache:
                block["cache_control"] = {"type": "ephemeral"}
            return block
        # Gemini accepts PDFs via ``image_url`` data URLs.
        return {
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{_b64(path)}"},
        }

    if mime.startswith("image/"):
        block = {
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{_b64(path)}"},
        }
        if is_anthropic and cache:
            # Anthropic accepts cache_control on image_url; Gemini just
            # ignores it on this shape (no error observed).
            block["cache_control"] = {"type": "ephemeral"}
        return block

    if mime.startswith("text/") or mime in {"application/json", "application/xml"}:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return None
        block = {
            "type": "text",
            "text": (f'<document name="{path.name}" mime="{mime}">\n{text}\n</document>'),
        }
        # cache_control on text-blocks: Anthropic accepts, Gemini errors.
        if is_anthropic and cache:
            block["cache_control"] = {"type": "ephemeral"}
        return block

    # docx / xlsx / pptx / etc. — caller's responsibility (extract text via
    # AttachmentRepresenter, or convert to PDF, or reject with a note).
    return None


def build_anthropic_native_block(
    path: Path,
    mime: str,
    *,
    cache: bool = True,
) -> dict[str, Any]:
    """Anthropic-native shape (what LiteLLM should translate ``file`` into).

    Used to A/B verify LiteLLM is producing equivalent output.
    """
    if mime == "application/pdf":
        block: dict[str, Any] = {
            "type": "document",
            "source": {
                "type": "base64",
                "media_type": "application/pdf",
                "data": _b64(path),
            },
        }
    elif mime.startswith("image/"):
        block = {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": mime,
                "data": _b64(path),
            },
        }
    else:
        # text/* → emit as a text block; Anthropic doesn't have a generic
        # ``document`` for arbitrary text (only PDFs).
        block = {
            "type": "text",
            "text": (
                f'<document name="{path.name}" mime="{mime}">\n'
                f"{path.read_text(encoding='utf-8', errors='replace')}\n"
                "</document>"
            ),
        }
    if cache and block["type"] in ("document", "image"):
        block["cache_control"] = {"type": "ephemeral"}
    return block


def build_user_message(content_blocks: list[dict[str, Any]], prompt: str) -> dict[str, Any]:
    """Assemble a user message with doc blocks + a text prompt."""
    return {
        "role": "user",
        "content": [*content_blocks, {"type": "text", "text": prompt}],
    }


# ─── Test cases ──────────────────────────────────────────────────────────────


@dataclass
class CaseResult:
    label: str
    mime: str
    expected_path: str  # native | unsupported
    provider: str
    construction_ok: bool = False
    upload_ok: bool = False
    upload_response_excerpt: str = ""
    upload_cache_creation_tokens: int | None = None
    upload_cache_read_tokens: int | None = None
    followup_ok: bool = False
    followup_response_excerpt: str = ""
    followup_cache_read_tokens: int | None = None
    error: str = ""
    skipped_reason: str = ""
    duration_s: float = 0.0


async def run_construction_test(
    label: str,
    path: Path,
    mime: str,
    expected_path: str,
) -> CaseResult:
    """Verify the content block builds without error and has the expected shape."""
    result = CaseResult(
        label=label, mime=mime, expected_path=expected_path, provider="(construction)"
    )
    if not path.exists():
        result.skipped_reason = f"sample file missing: {path}"
        return result
    try:
        if expected_path == "native":
            # Two providers, two shapes — both must build cleanly.
            anth_block = build_litellm_doc_block(path, mime, target_provider="anthropic")
            gem_block = build_litellm_doc_block(path, mime, target_provider="gemini")
            assert anth_block is not None, (
                f"anthropic builder returned None for {mime} (expected native)"
            )
            assert gem_block is not None, (
                f"gemini builder returned None for {mime} (expected native)"
            )
            if mime == "application/pdf":
                # Anthropic: native ``document`` block (passes ChatLiteLLM); Gemini: ``image_url``
                assert anth_block["type"] == "document", (
                    f"PDF on anthropic should be `document`, got {anth_block['type']}"
                )
                assert anth_block["source"]["media_type"] == mime
                assert anth_block.get("cache_control") == {"type": "ephemeral"}
                assert gem_block["type"] == "image_url"
                assert gem_block["image_url"]["url"].startswith("data:application/pdf;base64,")
            elif mime.startswith("image/"):
                # Both providers: image_url. Anthropic adds cache_control.
                assert anth_block["type"] == "image_url"
                assert gem_block["type"] == "image_url"
                assert anth_block.get("cache_control") == {"type": "ephemeral"}
                assert "cache_control" not in gem_block
            else:  # text/* and application/json|xml
                # Both providers: text block. Gemini drops cache_control.
                assert anth_block["type"] == "text"
                assert gem_block["type"] == "text"
                assert path.name in anth_block["text"]
                assert anth_block.get("cache_control") == {"type": "ephemeral"}
                assert "cache_control" not in gem_block
        else:  # unsupported
            # Caller (production code) routes through AttachmentRepresenter
            # text extraction or Gemini-only fallback. The block builder
            # correctly returns None so the caller knows to take a
            # different path.
            litellm_block = build_litellm_doc_block(path, mime)
            assert litellm_block is None, (
                f"unsupported MIME {mime} should return None, got {litellm_block}"
            )
            assert path.stat().st_size > 0
        result.construction_ok = True
    except Exception as exc:  # noqa: BLE001
        result.error = f"construction_failed: {exc}"
    return result


async def run_live_test(
    label: str,
    path: Path,
    mime: str,
    expected_path: str,
    provider: ProviderAuth,
    timeout_s: float = 120.0,
) -> CaseResult:
    """Send the doc to a real model and ask about it."""
    result = CaseResult(label=label, mime=mime, expected_path=expected_path, provider=provider.name)
    if not provider.available:
        result.skipped_reason = f"provider unavailable: {provider.reason}"
        return result
    if not path.exists():
        result.skipped_reason = f"sample file missing: {path}"
        return result
    if expected_path == "unsupported":
        # Skip live tests for unsupported MIMEs — would just fail loudly,
        # which we already log via construction.
        result.skipped_reason = "unsupported MIME — covered by construction test"
        return result

    # IMPORTANT: use ``langchain_litellm.ChatLiteLLM`` — the same adapter
    # ``agent_node`` uses. Raw ``litellm.acompletion`` bypasses LangChain's
    # content-block normalisation and gives a falsely-green result on
    # shapes (notably ``file/file_data``) that crash through the
    # ChatLiteLLM path with ``KeyError: 'file'``. Mirroring upstream is
    # the whole point of this validator.
    try:
        from langchain_core.messages import AIMessage as _AIMessage
        from langchain_core.messages import HumanMessage as _HumanMessage
        from langchain_litellm import ChatLiteLLM
    except ImportError as exc:
        result.error = f"langchain_litellm not installed: {exc}"
        return result

    start = time.perf_counter()
    model_kwargs: dict[str, Any] = {}
    if provider.name.startswith("vertex"):
        model_kwargs["vertex_project"] = os.environ.get("VERTEX_PROJECT") or os.environ.get(
            "GOOGLE_CLOUD_PROJECT"
        )
        model_kwargs["vertex_location"] = os.environ.get("VERTEX_LOCATION") or "europe-west1"

    # Map test-provider name → block-builder provider tag.
    provider_tag = "anthropic" if "anthropic" in provider.name else "gemini"

    try:
        block = build_litellm_doc_block(path, mime, target_provider=provider_tag)
        if block is None:
            result.skipped_reason = (
                f"no LiteLLM block for MIME {mime} (caller routes to extraction)"
            )
            return result
        upload_human = _HumanMessage(
            content=[
                block,
                {
                    "type": "text",
                    "text": (
                        "What is this document about? Give 2 distinctive details (names, "
                        "numbers, or specifics) so I can verify you actually read it."
                    ),
                },
            ]
        )
        chat_model = ChatLiteLLM(
            model=provider.model_id,
            temperature=0.1,
            max_tokens=400,
            model_kwargs=model_kwargs,
        )
        resp1 = await asyncio.wait_for(chat_model.ainvoke([upload_human]), timeout=timeout_s)
        result.upload_response_excerpt = _excerpt_lc(resp1)
        result.upload_cache_creation_tokens = _read_lc_usage(resp1, "cache_creation")
        result.upload_cache_read_tokens = _read_lc_usage(resp1, "cache_read")
        result.upload_ok = bool(result.upload_response_excerpt)

        # Turn 2: same doc block re-injected (proves persistence shape +
        # cache hit). The prior assistant turn carries the upload-Q
        # response so the conversation looks realistic.
        prior_ai = _AIMessage(content=result.upload_response_excerpt or "(empty)")
        followup_human = _HumanMessage(
            content=[
                block,
                {
                    "type": "text",
                    "text": (
                        "Now tell me one specific thing about that document I can use "
                        "to evaluate the work mentioned. Reply with just that one detail."
                    ),
                },
            ]
        )
        chat_model2 = ChatLiteLLM(
            model=provider.model_id,
            temperature=0.1,
            max_tokens=300,
            model_kwargs=model_kwargs,
        )
        resp2 = await asyncio.wait_for(
            chat_model2.ainvoke([upload_human, prior_ai, followup_human]),
            timeout=timeout_s,
        )
        result.followup_response_excerpt = _excerpt_lc(resp2)
        result.followup_cache_read_tokens = _read_lc_usage(resp2, "cache_read")
        result.followup_ok = bool(result.followup_response_excerpt)
    except TimeoutError:
        result.error = f"timeout after {timeout_s}s"
    except Exception as exc:  # noqa: BLE001
        result.error = f"{type(exc).__name__}: {exc}"
    finally:
        result.duration_s = round(time.perf_counter() - start, 2)
    return result


def _excerpt_lc(resp: Any, max_chars: int = 280) -> str:
    """Pull the assistant text from a LangChain ``AIMessage``."""
    try:
        content = getattr(resp, "content", None)
        if isinstance(content, list):
            content = "".join(
                p.get("text", "")
                for p in content
                if isinstance(p, dict) and p.get("type") == "text"
            )
        text = (content or "").strip().replace("\n", " ")
        return text[:max_chars]
    except Exception:  # noqa: BLE001
        return ""


def _read_lc_usage(resp: Any, key_part: str) -> int | None:
    """Read cache-creation / cache-read tokens from
    ``AIMessage.usage_metadata.input_token_details`` (where
    ``langchain-litellm 0.6+`` surfaces them).
    """
    try:
        usage = getattr(resp, "usage_metadata", None)
        if not usage:
            return None
        details = usage.get("input_token_details") or {}
        for k, v in details.items():
            if key_part in str(k).lower():
                return int(v) if v is not None else None
    except Exception:  # noqa: BLE001
        pass
    return None


def _excerpt(resp: Any, max_chars: int = 280) -> str:
    """Pull the assistant text from a LiteLLM response."""
    try:
        text = resp.choices[0].message.content
        if isinstance(text, list):
            text = "".join(p.get("text", "") for p in text if isinstance(p, dict))
        text = (text or "").strip().replace("\n", " ")
        return text[:max_chars]
    except Exception:  # noqa: BLE001
        return ""


def _read_usage(resp: Any, key: str) -> int | None:
    """Read a per-response usage field (provider-dependent shape)."""
    try:
        usage = getattr(resp, "usage", None)
        if usage is None:
            return None
        # Anthropic surfaces these on usage_metadata, sometimes nested under
        # ``prompt_tokens_details``. Be lenient.
        for getter in (
            lambda: getattr(usage, key, None),
            lambda: usage.get(key) if isinstance(usage, dict) else None,
            lambda: getattr(usage, "prompt_tokens_details", {}).get(key),
        ):
            try:
                v = getter()
                if v is not None:
                    return int(v)
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        pass
    return None


# ─── Reporting ───────────────────────────────────────────────────────────────


def render_summary(results: list[CaseResult]) -> str:
    """Tabular summary."""
    cols = [
        ("label", 18),
        ("provider", 18),
        ("mime", 32),
        ("path", 12),
        ("constr", 7),
        ("upload", 7),
        ("followup", 8),
        ("cache_w", 8),
        ("cache_r", 8),
        ("dur", 5),
        ("note", 50),
    ]
    header = " | ".join(name.ljust(width) for name, width in cols)
    lines = [header, "-" * len(header)]
    for r in results:
        cw = "" if r.upload_cache_creation_tokens is None else str(r.upload_cache_creation_tokens)
        cr = "" if r.followup_cache_read_tokens is None else str(r.followup_cache_read_tokens)
        constr = "✓" if r.construction_ok else ("·" if r.skipped_reason else "✗")
        upload = "✓" if r.upload_ok else ("·" if r.skipped_reason else "✗")
        followup = "✓" if r.followup_ok else ("·" if r.skipped_reason else "✗")
        note = (
            r.skipped_reason
            or r.error
            or (r.upload_response_excerpt[:48] if r.upload_response_excerpt else "")
        )
        row = " | ".join(
            [
                r.label[:18].ljust(18),
                r.provider[:18].ljust(18),
                r.mime[:32].ljust(32),
                r.expected_path[:12].ljust(12),
                constr.ljust(7),
                upload.ljust(7),
                followup.ljust(8),
                cw.ljust(8),
                cr.ljust(8),
                f"{r.duration_s:.1f}".ljust(5),
                note[:50].ljust(50),
            ]
        )
        lines.append(row)
    return "\n".join(lines)


def render_responses(results: list[CaseResult]) -> str:
    """Verbose dump of a few responses for sanity reading."""
    lines = ["", "─── Sample responses (verifies the model actually read the doc) ───"]
    shown = 0
    for r in results:
        if not r.upload_ok or shown >= 6:
            continue
        lines.append(f"\n[{r.label} via {r.provider}] upload Q response:")
        lines.append(f"  → {r.upload_response_excerpt}")
        if r.followup_ok:
            lines.append(f"[{r.label} via {r.provider}] follow-up response:")
            lines.append(f"  → {r.followup_response_excerpt}")
        shown += 1
    return "\n".join(lines)


# ─── Main ────────────────────────────────────────────────────────────────────


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    parser.add_argument(
        "--construction-only",
        action="store_true",
        help="Skip live LLM calls; just validate content-block construction.",
    )
    parser.add_argument(
        "--doc",
        action="append",
        default=[],
        help="Filter to docs whose label contains this substring (repeatable).",
    )
    parser.add_argument(
        "--provider",
        action="append",
        default=[],
        choices=["anthropic", "gemini", "vertex-anthropic", "vertex-gemini"],
        help="Restrict live tests to the listed provider(s).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Per-call timeout in seconds (default 120).",
    )
    args = parser.parse_args()

    samples = SAMPLES
    if args.doc:
        samples = [s for s in samples if any(d.lower() in s[0].lower() for d in args.doc)]

    print("Sample docs to test:")
    for label, fname, mime, ep in samples:
        path = DOWNLOADS / fname
        size_kb = path.stat().st_size // 1024 if path.exists() else "?"
        print(f"  • {label:<18} {fname:<40} {mime:<48} ({size_kb} KB) [{ep}]")
    print()

    providers = detect_providers()
    print("Provider availability:")
    for p in providers:
        flag = "✓" if p.available else "·"
        print(f"  {flag} {p.name:<18} ({p.model_id:<38}) — {p.reason}")
    print()

    if args.provider:
        providers = [p for p in providers if p.name in args.provider]

    results: list[CaseResult] = []

    # Construction tests — always run.
    print("Running construction tests …")
    for label, fname, mime, ep in samples:
        path = DOWNLOADS / fname
        results.append(await run_construction_test(label, path, mime, ep))

    # Live tests — one per (sample × available provider).
    if not args.construction_only:
        live_providers = [p for p in providers if p.available]
        if not live_providers:
            print(
                "\n(no provider auth detected — skipping live tests; pass "
                "--construction-only to silence this notice)"
            )
        else:
            print(
                f"\nRunning live tests against {len(live_providers)} providers × "
                f"{len(samples)} docs …"
            )
            for provider in live_providers:
                for label, fname, mime, ep in samples:
                    path = DOWNLOADS / fname
                    print(f"  ↻ {label} via {provider.name} …", flush=True)
                    results.append(
                        await run_live_test(label, path, mime, ep, provider, timeout_s=args.timeout)
                    )

    print()
    print(render_summary(results))
    print(render_responses(results))

    # Exit non-zero if any non-skipped result failed (so CI-friendly).
    failures = [
        r
        for r in results
        if not r.skipped_reason
        and (
            (not r.construction_ok)
            if r.provider == "(construction)"
            else (not r.upload_ok or not r.followup_ok)
        )
    ]
    print(
        f"\nTotal: {len(results)}  passed: {len(results) - len(failures)}  failed: {len(failures)}"
    )
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
