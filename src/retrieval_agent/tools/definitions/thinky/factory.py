"""Catalog-driven ``BaseTool`` factory for Thinky Actions skills.

Each ``SkillDescriptor`` becomes one ``StructuredTool`` returning a JSON
string; upstream URLs are rewritten to a GBBE-relative prefix before the
agent sees them, and failures surface as structured envelopes (never
exceptions) so ``ToolNode`` keeps the agent loop alive.
"""

from __future__ import annotations

import json
import re
from typing import Any

import structlog
from langchain_core.messages import BaseMessage, ToolMessage
from langchain_core.messages.utils import convert_to_openai_messages
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import ensure_config
from langchain_core.tools import BaseTool, StructuredTool

from ....context.request_context import (
    get_current_turn_messages,
    get_current_user_id,
    get_was_skill_dispatch,
)
from ....core.config import get_thinky_actions_config
from ....core.thinky_actions_catalog import (
    CatalogChange,
    ThinkyActionsCatalog,
    get_catalog,
)
from ....core.thinky_actions_client import ThinkyActionsClient
from ....core.thinky_actions_models import ActionResult, SkillDescriptor
from ....core.types import is_success
from ....observability.attributes import add_node_attributes
from ...registry.models import ToolCategory, ToolMetadata
from ...registry.registry import ToolRegistry

logger = structlog.get_logger()


# Mirrors upstream ``BUDGET_MS_MAX`` — anything larger gets rejected.
_BUDGET_HARD_CAP_MS = 240_000

_THINKY_TOOL_SOURCE = "thinky_actions"

# Match server ceilings so we never ship a request known to 413.
_HISTORY_MAX_MESSAGES = 50


# Deterministic keyword → skill mapping. Used to detect cross-skill
# iteration overreach: agent dispatches skill A with iterate_on_prior=True
# but the user's most recent HumanMessage explicitly named skill B.
# Production caught this on 2026-04-30 (PDF traces): user said "create a
# presentation about it" with only an html-landing-pages prior plan in
# memory; agent dispatched html-landing-pages with iterate_on_prior=True
# instead of refusing and pointing the user at /create-presentation.
#
# Keyword sets are intentionally narrow — only unambiguous noun phrases
# tied to the user's create-verb (e.g. "deck" maps to powerpoint-deck;
# "presentation" maps to html-presentation). Free-text iteration verbs
# ("change slide 2", "remove the testimonial section") never trip the
# heuristic because they don't reference skill TYPE.
# Order matters: more specific phrases checked first so "html slide deck"
# matches html-presentation before "deck" matches powerpoint-deck.
# Phrases avoid bare singular nouns ("slide", "page") that appear in
# legitimate iteration requests like "edit slide 2" or "remove the page
# header" — those reference STRUCTURE inside an artifact, not the skill
# TYPE the user is asking to create.
_SKILL_KEYWORDS: dict[str, tuple[str, ...]] = {
    # Most specific phrases first (multi-word) — order them so a string
    # like "html slide deck" matches html-presentation, not powerpoint.
    "html-presentation": (
        "html slide deck",
        "html presentation",
        "html slides",
        "presentation",
    ),
    "html-landing-pages": (
        "landing page",
        "landing-page",
        "landing pages",
        "webpage",
        "web page",
    ),
    "powerpoint-deck": (
        "powerpoint deck",
        "powerpoint presentation",
        "powerpoint",
        "pptx",
        " deck",  # leading space avoids matching "decked", "decking", etc.
        "deck about",
        "deck on ",
    ),
}


def _detect_skill_keyword(text: str) -> str | None:
    """Return the skill_id whose keyword set best matches ``text``, or None.

    Iterates skills in ``_SKILL_KEYWORDS`` order; within each skill,
    iterates keywords in declared order. First match wins, so more
    specific phrases (declared first) take precedence over general
    fallbacks ("html slide deck" → html-presentation, not powerpoint-
    deck via "deck"). Pure heuristic — observability-only, NEVER used
    to override the agent's tool choice (the agent has full chat
    context; this function sees only the latest user message).
    """
    haystack = text.lower()
    # Pad with spaces so the leading-space " deck" pattern matches
    # word-boundary at start and end of the string too.
    padded = f" {haystack} "
    for skill_id, keywords in _SKILL_KEYWORDS.items():
        for kw in keywords:
            if kw in padded:
                return skill_id
    return None


def _latest_user_text() -> str:
    """Latest **user-authored** HumanMessage text from the turn slice.
    Skips system-injected HumanMessages (``name`` attribute set, e.g.
    corrective verifier nudges, attachment-injected synthetic prompts) —
    those aren't user intent and shouldn't drive the skill-mismatch
    heuristic. Mirrors the pattern in tool_node._identify_redundant_*.
    """
    from langchain_core.messages import HumanMessage

    messages = get_current_turn_messages()
    if not messages:
        return ""
    for msg in reversed(messages):
        if not isinstance(msg, HumanMessage):
            continue
        if getattr(msg, "name", None):
            continue
        content = msg.content
        if isinstance(content, str):
            return content
        parts: list[str] = []
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    text = part.get("text")
                    if isinstance(text, str):
                        parts.append(text)
        return " ".join(parts)
    return ""


_HISTORY_MAX_BYTES = 100_000
_RETRIEVAL_CONTEXT_MAX_BYTES = 50_000

# Aggressive per-source truncation so ~20 hits + metadata fit the 50 KB budget.
_RETRIEVAL_SOURCE_SNIPPET_MAX_CHARS = 500
_RETRIEVAL_MAX_SOURCES = 20


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _compute_budget_ms(expected_latency_ms: int, node_budget_ms: int | None) -> int:
    """Node override when present, else ``expected_latency_ms × 2``, clamped to the hard cap."""
    if node_budget_ms is not None and node_budget_ms > 0:
        return min(node_budget_ms, _BUDGET_HARD_CAP_MS)
    return min(int(expected_latency_ms * 2), _BUDGET_HARD_CAP_MS)


def _rewrite_artifact_path(path: str | None, prefix: str) -> tuple[str | None, bool]:
    """Rewrite ``/artifacts/...`` → ``{prefix}/...``; return ``(path, False)`` on malformed input."""
    if not path or not path.startswith("/artifacts/"):
        return path, False
    return prefix.rstrip("/") + path[len("/artifacts") :], True


def _pick_artifact_url(artifact: Any) -> str | None:
    """Prefer ``primary_url`` → ``zip_url`` → deprecated ``url`` / ``path``."""
    for candidate in (
        getattr(artifact, "primary_url", None),
        getattr(artifact, "zip_url", None),
        getattr(artifact, "url", None),
        getattr(artifact, "path", None),
    ):
        if candidate:
            return candidate
    return None


def _serialise_action_result(
    action: ActionResult,
    *,
    artifact_prefix: str,
    skill_id: str,
) -> str:
    """Turn an ``ActionResult`` into the JSON string the agent consumes.

    Artifact URLs are rewritten in-place. The envelope carries the
    upstream ``action_run_id`` (FE needs it to re-fetch artefacts) and a
    tiny ``source`` marker so the agent prompt-side heuristics can
    recognise Thinky outputs without parsing tool names.
    """
    payload: dict[str, Any] = {
        "status": action.status,
        "skill": skill_id,
        "action_run_id": action.action_run_id,
        "latency_ms": action.latency_ms,
        "source": _THINKY_TOOL_SOURCE,
    }

    if action.artifact is not None:
        chosen_url = _pick_artifact_url(action.artifact)
        rewritten, ok = _rewrite_artifact_path(chosen_url, artifact_prefix)
        if ok:
            display_name = (
                getattr(action.artifact, "primary_name", None)
                or getattr(action.artifact, "name", None)
                or ""
            )
            artifact_payload: dict[str, Any] = {
                "name": display_name,
                "url": rewritten,
                "content_type": getattr(action.artifact, "content_type", None),
                "size_bytes": getattr(action.artifact, "size_bytes", None),
            }
            # Multi-file runs: surface the bundle URL alongside the primary.
            if getattr(action.artifact, "primary_url", None) and getattr(
                action.artifact, "zip_url", None
            ):
                zip_rewritten, zip_ok = _rewrite_artifact_path(
                    action.artifact.zip_url, artifact_prefix
                )
                if zip_ok:
                    artifact_payload["zip_url"] = zip_rewritten
            # Spec 024 plan handles — propagated so tool_node + finalize
            # can route iteration turns through /skills/edit instead of
            # forcing the agent to transcribe a UUID (which it won't).
            plan_id_value = getattr(action.artifact, "plan_id", None)
            if plan_id_value:
                artifact_payload["plan_id"] = plan_id_value
            plan_summary_value = getattr(action.artifact, "plan_summary", None)
            if isinstance(plan_summary_value, dict) and plan_summary_value:
                artifact_payload["plan_summary"] = plan_summary_value
            plan_url_value = getattr(action.artifact, "plan_url", None)
            if plan_url_value:
                artifact_payload["plan_url"] = plan_url_value
            payload["artifact"] = artifact_payload
        else:
            # Malformed / missing URL → downgrade to a structured failure
            # so the agent doesn't render a broken success envelope.
            logger.warning(
                "thinky_actions_artifact_url_malformed",
                skill=skill_id,
                raw_primary_url=(getattr(action.artifact, "primary_url", None) or "")[:200],
                raw_zip_url=(getattr(action.artifact, "zip_url", None) or "")[:200],
                raw_path=(getattr(action.artifact, "path", None) or "")[:200],
            )
            payload["error"] = {
                **(action.error or {}),
                "code": "malformed_upstream_artifact",
                "message": (
                    "Thinky Actions returned an artifact with no usable "
                    "download URL; refusing to forward it to the frontend."
                ),
            }
            payload["status"] = "failure"

    if action.display is not None:
        payload["display"] = action.display

    if action.error is not None:
        payload["error"] = action.error

    # Forward the structured clarification (status=needs_clarification)
    # so the FE renders rationale + suggestion buttons directly — no
    # agent follow-up call needed (see ``<skill_artifact_handling>``).
    if action.clarification is not None:
        payload["clarification"] = action.clarification.model_dump(exclude_none=True)

    # Pass-through so ``finalize`` can aggregate cost/tokens for per-turn display.
    if action.usage is not None:
        payload["usage"] = action.usage.model_dump(exclude_none=True)

    return json.dumps(payload, ensure_ascii=False)


def _extract_thread_id(config: RunnableConfig | None) -> str:
    """Return the LangGraph ``thread_id`` from config; empty defers to upstream mint."""
    if not config:
        return ""
    configurable = config.get("configurable") or {}
    return str(configurable.get("thread_id", "") or "")


def _node_budget_ms(config: RunnableConfig | None) -> int | None:
    """Graph-node override for ``budget_ms``; ``None`` falls back to the skill default."""
    if not config:
        return None
    configurable = config.get("configurable") or {}
    value = configurable.get("budget_ms")
    if isinstance(value, int) and value > 0:
        return value
    return None


# Order-sensitive: check ``_sql_search`` before ``_sql``. Adding a new
# retrieval lane just needs a suffix here.
_RETRIEVAL_SOURCE_SUFFIXES: tuple[tuple[str, str], ...] = (
    ("_vector_search", "vector"),
    ("_graph_search", "graph"),
    ("_sql_search", "sql"),
    ("_sql", "sql"),
    ("_vector", "vector"),
    ("_graph", "graph"),
)

# Numbered-block tool outputs share the shape
# ``[N] ID: ... Score: 0.93 Source: weaviate [DataSource: emagine] [DocumentTitle: ...]\n<body>``.
# A lookahead split preserves each ``[N]`` marker at the head of its
# block so downstream parsers don't need to re-number.
_NUMBERED_BLOCK_SPLIT_RE = re.compile(r"(?=^\[\d+\]\s)", re.MULTILINE)
_NUMBERED_BLOCK_HEAD_RE = re.compile(r"^\[\d+\]\s")
_HEADER_ID_RE = re.compile(r"\bID:\s+(\S+)")
_HEADER_SCORE_RE = re.compile(r"\bScore:\s+([0-9.]+)")
_HEADER_SRC_RE = re.compile(r"\bSource:\s+(\S+)")
_HEADER_DATASOURCE_RE = re.compile(r"\bDataSource:\s+(\S+)")
# ``DocumentTitle:`` is the final key on the header line when present
# (see ``_format_results_as_numbered_text`` in domain_search.py), so we
# consume to end-of-line.
_HEADER_TITLE_RE = re.compile(r"\bDocumentTitle:\s+(.+?)\s*$")


def _classify_tool_source(tool_name: str) -> str:
    """Map a ToolMessage ``name`` to a coarse retrieval-source tag.

    Returns the tool name verbatim when no known suffix matches — the
    field is schema-free on the wire, so an unknown retrieval lane
    (``web_search``, future ``*_bm25_search``, …) is still usable by
    the skill as a free-form hint.
    """
    lowered = (tool_name or "").lower()
    for suffix, tag in _RETRIEVAL_SOURCE_SUFFIXES:
        if lowered.endswith(suffix):
            return tag
    return tool_name or "tool"


def _truncate_snippet(text: str, limit: int = _RETRIEVAL_SOURCE_SNIPPET_MAX_CHARS) -> str:
    """Trim to ``limit`` chars with an ellipsis marker when truncated."""
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def _parse_numbered_blocks(content: str, *, source_tag: str) -> list[dict[str, Any]]:
    """Split a numbered-block tool output into one source entry per hit.

    Returns ``[]`` when ``content`` doesn't look like numbered-block
    output (no ``[N] `` prefixes on any line); the caller falls back
    to a single whole-content source entry.
    """
    parts = [part for part in _NUMBERED_BLOCK_SPLIT_RE.split(content) if part.strip()]
    blocks = [part for part in parts if _NUMBERED_BLOCK_HEAD_RE.match(part)]
    if not blocks:
        return []

    entries: list[dict[str, Any]] = []
    for block in blocks:
        header, _, body = block.partition("\n")
        entry: dict[str, Any] = {"source": source_tag}
        if m := _HEADER_ID_RE.search(header):
            entry["doc_id"] = m.group(1)
        if m := _HEADER_SCORE_RE.search(header):
            try:
                entry["score"] = float(m.group(1))
            except ValueError:
                pass
        if m := _HEADER_SRC_RE.search(header):
            entry["retrieval_method"] = m.group(1)
        if m := _HEADER_DATASOURCE_RE.search(header):
            entry["data_source"] = m.group(1)
        if m := _HEADER_TITLE_RE.search(header):
            entry["title"] = m.group(1).strip()

        snippet_body = body.strip() or header.strip()
        entry["snippet"] = _truncate_snippet(snippet_body)
        entries.append(entry)
    return entries


def _tool_message_to_sources(
    content: str,
    *,
    tool_name: str,
) -> list[dict[str, Any]]:
    """Turn one ToolMessage payload into zero or more ``sources`` entries.

    AKB retrieval tools emit numbered-text output — one per hit — which
    we parse into discrete source dicts so the skill LLM sees a shape
    it can cite directly. SQL outputs and error envelopes don't carry
    that shape; we fall back to a single entry whose ``snippet`` is the
    truncated raw payload so the skill still has something to reason
    over.
    """
    if not content.strip():
        return []
    source_tag = _classify_tool_source(tool_name)

    # Try the per-hit parse first (covers ``*_vector_search`` and
    # ``*_graph_search``).
    parsed = _parse_numbered_blocks(content, source_tag=source_tag)
    if parsed:
        return parsed

    # Fallback: SQL formatted tables, error envelopes, "No results
    # found.", and any other non-numbered payload become a single
    # source whose snippet is the truncated raw body.
    return [
        {
            "source": source_tag,
            "snippet": _truncate_snippet(content),
        }
    ]


def _extract_retrieval_context(config: RunnableConfig | None) -> dict[str, Any] | None:
    """Build an AKB retrieval payload for ``/execute_lra``.

    Two sources, priority-ordered:

    1. An explicit ``config.configurable.retrieval_context`` dict — if a
       future orchestrator wants to pre-compose the payload it wins,
       untouched. Pre-composed payloads may use any shape the skill
       understands; we don't reshape caller-owned data.
    2. ``ToolMessage`` payloads off the in-turn message stack (stashed
       by ``tool_node_fn`` via the ``get_current_turn_messages``
       ContextVar). AKB tools emit numbered-block text
       (``[1] ID: ... Score: ...\\n<body>``) which we parse into
       ``{source, snippet, score, doc_id, title, ...}`` entries so the
       skill-side prompt can cite hits directly without re-parsing LRA's
       output format at generation time.

    Outgoing shape: ``{"sources": [...]}``. ``summary`` is reserved for
    future use (distilled upstream state); we don't populate it yet.

    Returns ``None`` when no retrieval context is available. Hard-caps
    at ``_RETRIEVAL_CONTEXT_MAX_BYTES`` so we never ship a 413-bait
    payload — Thinky Actions would reject it upstream anyway but
    trimming locally makes the failure mode explicit.
    """
    if config:
        configurable = config.get("configurable") or {}
        value = configurable.get("retrieval_context")
        if isinstance(value, dict) and value:
            return value

    messages = get_current_turn_messages()
    if not messages:
        return None

    sources: list[dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, ToolMessage):
            continue
        raw = msg.content if isinstance(msg.content, str) else str(msg.content or "")
        if not raw.strip():
            continue
        name = getattr(msg, "name", "") or ""
        sources.extend(_tool_message_to_sources(raw, tool_name=name))

    if not sources:
        return None

    # Prefer the most recent sources when overflowing the soft cap —
    # the latest retrieval turn is the one the user is asking the skill
    # to act on.
    if len(sources) > _RETRIEVAL_MAX_SOURCES:
        sources = sources[-_RETRIEVAL_MAX_SOURCES:]

    payload: dict[str, Any] = {"sources": sources}
    # Compact separators match the server's byte accounting and shave
    # ~5-10% off the encoded length for free.
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    # Trim oldest entries until we fit. Keep at least one even if the
    # single remaining source exceeds the cap — Thinky Actions' own
    # 50 KB cap catches that and returns a structured 413 we surface
    # unchanged to the agent.
    while len(sources) > 1 and len(encoded) > _RETRIEVAL_CONTEXT_MAX_BYTES:
        sources.pop(0)
        payload = {"sources": sources}
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return payload


def _extract_conversation_history(
    config: RunnableConfig | None,
) -> list[dict[str, Any]] | None:
    """Build ``conversation_history`` from the in-turn message stack.

    Converts the distilled-history messages to OpenAI-compatible dicts
    via LangChain's ``convert_to_openai_messages`` — Thinky Actions
    expects exactly that shape on the wire — and caps at
    ``_HISTORY_MAX_MESSAGES`` / ``_HISTORY_MAX_BYTES`` so we never ship a
    payload the upstream will 413 on.

    Falls back to ``config.configurable.conversation_history`` when the
    ContextVar hasn't been populated (e.g. direct ``_arun`` in tests).

    Returns ``None`` when no usable history exists — the upstream
    happily accepts a missing field and defaults to no-history mode.
    """
    # Priority 1: caller-provided via config. Sanitize through the same
    # pipeline as the ContextVar path — any external orchestrator that
    # hand-composes history can still carry ``role="tool"`` turns or
    # list-shape ``tool_use`` / ``tool_result`` blocks, and forwarding
    # those to Thinky Actions reproduces exactly the cross-tenant
    # tool-history bug the sanitizer was added to stop.
    if config:
        configurable = config.get("configurable") or {}
        explicit = configurable.get("conversation_history")
        if isinstance(explicit, list) and explicit:
            dict_entries = [m for m in explicit if isinstance(m, dict)]
            if not dict_entries:
                return None
            cleaned = _sanitize_history_for_thinky(dict_entries)
            return _trim_history(cleaned)

    raw_messages = get_current_turn_messages()
    if not raw_messages:
        return None

    candidates: list[BaseMessage] = []
    for msg in raw_messages:
        if isinstance(msg, BaseMessage):
            candidates.append(msg)
    if not candidates:
        return None

    # The tool_node wrapper stashes the message stack BEFORE the
    # ToolNode executes. When slash_dispatch forged a tool-call AIMessage
    # on this turn, the stack ends with an AIMessage whose tool_calls
    # have no matching ToolMessages yet — forwarding that upstream makes
    # Anthropic/OpenAI 400 out with "tool_calls must be followed by
    # tool messages". Trim trailing messages back to the last
    # fully-closed turn (last HumanMessage, last AIMessage with no
    # tool_calls, or last ToolMessage that resolves the preceding call).
    candidates = _trim_trailing_inflight(candidates)
    if not candidates:
        return None

    try:
        openai_msgs = convert_to_openai_messages(candidates)
    except Exception as exc:  # noqa: BLE001 — convert is best-effort
        logger.debug("thinky_actions_history_convert_failed", error=str(exc)[:200])
        return None

    # Strip LRA-internal tool traces AFTER OpenAI conversion and AFTER
    # partial-batch trimming. ``_trim_trailing_inflight`` handles
    # LRA-specific tool-call invariants; ``_sanitize_history_for_thinky``
    # handles the cross-tenant safety (Thinky Actions exposes a
    # different tool list, so any lingering ``tool_use`` / ``tool_result``
    # blocks only confuse the downstream model). Two composable steps
    # beat one monolith — see commit trail for the dev incident that
    # drove this.
    cleaned = _sanitize_history_for_thinky(openai_msgs)
    return _trim_history(cleaned)


def _sanitize_history_for_thinky(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Strip LRA-internal tool traces before forwarding to Thinky Actions.

    Thinky Actions' executor attaches its own tool list
    (``read_skill_file``, ``write_file``, ``run_shell``). Any
    ``tool_use`` / ``tool_result`` blocks referencing LRA-side tools
    (``emagine_sql_search``, ``emagine_vector_search``,
    ``request_clarification``, …) left in the history confuse the
    upstream model — it sees "in my previous turn I called
    ``emagine_sql_search``" but has no such tool exposed on the current
    turn, and either loops asking for clarification or stalls until
    ``budget_ms`` expires → 504 ``skill_budget_exceeded``.

    Cleanup rules:

    * Drop messages whose ``role`` is ``tool`` (OpenAI-shape tool
      results).
    * On assistant turns, drop ``tool_calls`` entirely — the skill has
      no way to match them to its own tools.
    * Flatten list-shaped ``content`` (Anthropic shape) down to plain
      text, keeping only ``type="text"`` blocks and dropping
      ``tool_use`` / ``tool_result`` blocks outright.
    * Drop turns that end up with empty content after stripping — a
      tool-result-only turn carries no signal for the skill.
    """
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        if role not in {"user", "assistant", "system"}:
            continue

        clean: dict[str, Any] = {k: v for k, v in m.items() if k != "tool_calls"}

        content = clean.get("content")
        if isinstance(content, list):
            text_parts = [
                blk.get("text", "")
                for blk in content
                if isinstance(blk, dict) and blk.get("type") == "text"
            ]
            text = "\n".join(part for part in text_parts if part).strip()
            if not text:
                continue
            clean["content"] = text
        elif isinstance(content, str):
            if not content.strip():
                continue
        else:
            continue

        out.append(clean)
    return out


def _trim_trailing_inflight(messages: list[BaseMessage]) -> list[BaseMessage]:
    """Drop any unresolved tool-call batch from the tail of ``messages``.

    Single forward pass: for each ``AIMessage`` with ``tool_calls``,
    verify every ``tool_call.id`` has a matching ``ToolMessage.tool_call_id``
    somewhere in the list. The first unresolved batch marks the boundary
    — we truncate to just before that ``AIMessage`` so the caller never
    forwards a partially-closed tool round.

    Why a forward scan (addresses the code-review finding):

    * A backward walk that accepts a trailing ``ToolMessage`` as
      "closed" misses the partial-multi-tool-call case. Example:
      ``AIMessage[a, b]`` + ``ToolMessage[a]`` — tail is a
      ``ToolMessage`` but the batch is not fully resolved, and the
      upstream LLM still 400s ("tool_calls must be followed by tool
      messages responding to each tool_call_id"). A forward scan
      catches this because it validates the AIMessage invariant, not
      the tail shape.
    * A well-formed earlier round is preserved intact — we only cut at
      the first invalid batch.

    Additionally, a trailing ``HumanMessage`` is dropped: the skill
    already receives the current user turn via ``prompt``; duplicating
    it prompts the upstream model to respond twice to the same question.
    """
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    resolved_ids: set[str] = {
        tool_call_id
        for m in messages
        if isinstance(m, ToolMessage) and (tool_call_id := getattr(m, "tool_call_id", ""))
    }

    truncate_at: int | None = None
    for idx, msg in enumerate(messages):
        if not isinstance(msg, AIMessage) or not msg.tool_calls:
            continue
        pending_ids = {call_id for tc in msg.tool_calls if (call_id := tc.get("id"))}
        if pending_ids and not pending_ids.issubset(resolved_ids):
            truncate_at = idx
            break

    trimmed = list(messages) if truncate_at is None else list(messages[:truncate_at])

    if trimmed and isinstance(trimmed[-1], HumanMessage):
        trimmed.pop()

    return trimmed


# Keys a schema is allowed to carry and still be treated as the "known
# empty default" we hoist over. Anything outside this set — ``$ref``,
# ``oneOf`` / ``allOf`` / ``anyOf`` / ``not``, ``patternProperties``,
# ``additionalProperties``, ``$defs``, ``items``, ``enum``, ``const``,
# … — is a real contract we must forward verbatim. Clobbering it would
# silently change what the agent can emit and break server-side
# validation on skills that grow richer schemas.
_EMPTY_DEFAULT_SCHEMA_KEYS: frozenset[str] = frozenset(
    {"type", "properties", "required", "title", "description"}
)


def _is_known_empty_default(parameters: dict[str, Any]) -> bool:
    """Return True iff ``parameters`` matches the skill-catalog default.

    The default shipped by all three public skills today is
    ``{"type": "object", "properties": {}, "required": []}`` (plus the
    occasional cosmetic ``title`` / ``description``). Only THAT exact
    shape is safe to replace with the synthetic ``prompt`` schema —
    any other JSON-Schema construct (``$ref``, composition, pattern
    properties, …) must pass through untouched.
    """
    if any(key not in _EMPTY_DEFAULT_SCHEMA_KEYS for key in parameters):
        return False
    schema_type = parameters.get("type", "object")
    if schema_type != "object":
        return False
    props = parameters.get("properties", {})
    if not isinstance(props, dict) or props:
        return False
    required = parameters.get("required", [])
    if not isinstance(required, list) or required:
        return False
    return True


def _inject_iterate_on_prior_field(schema: dict[str, Any]) -> dict[str, Any]:
    """Spec 024 — inject ``iterate_on_prior: bool`` into a tool's args
    schema. The wrapper resolves the canonical plan_id from
    cross-session memory by (thread_id, skill_id), so the LLM never
    sees or transcribes a UUID. Idempotent.
    """
    if not isinstance(schema, dict):
        return schema
    properties = schema.get("properties")
    if not isinstance(properties, dict) or "iterate_on_prior" in properties:
        return schema
    augmented = {
        **schema,
        "properties": {
            **properties,
            "iterate_on_prior": {
                "type": "boolean",
                "default": False,
                "description": (
                    "Set to TRUE when the user is asking to UPDATE / MODIFY "
                    "/ CHANGE / SHIFT / EDIT a previously-generated artifact "
                    "in this thread (e.g. 'change slide 2 title', 'shorten "
                    "section 3', 'swap slides 3 and 5'). Triggers the "
                    "iteration endpoint (~5-10s) instead of full "
                    "regeneration (~30s+). The system resolves the prior "
                    "plan_id automatically from cross-session memory — you "
                    "do NOT pass any UUIDs. "
                    "Set to FALSE (or omit) for fresh generation."
                ),
            },
        },
    }
    return augmented


# Backward-compat alias for callers still importing the old name.
_inject_prior_plan_id_field = _inject_iterate_on_prior_field


def _args_schema_with_prompt_fallback(parameters: dict[str, Any] | None) -> dict[str, Any]:
    """Hoist a ``prompt`` field into an empty JSON-Schema parameters spec.

    All three public Thinky Actions skills ship with
    ``{"type": "object", "properties": {}, "required": []}`` today (see
    the research.md note on deferring ``pydantic.create_model`` until
    skills grow real params). On Case 3 (LLM native tool-calling) the
    agent sees no fillable fields, emits ``args={}``, and our empty-
    prompt guard fires with ``missing_brief`` before any /execute_lra
    call — the skill never runs.

    Fix: when the upstream schema matches the known empty default,
    synthesize a schema that declares a REQUIRED ``prompt`` field with
    inline instructions. The agent then fills it with a concrete brief
    ("Build me a hero + three cards + CTA…") and ``/execute_lra``
    dispatches normally.

    Any schema carrying real constraints — ``properties`` with fields,
    ``$ref``, ``oneOf`` / ``allOf`` / ``anyOf``, ``patternProperties``,
    ``additionalProperties``, … — is passed through verbatim. Clobbering
    those would silently change the tool contract the catalog advertised
    and break server-side validation for skills that evolve beyond flat
    property dicts.
    """
    if parameters is None or not isinstance(parameters, dict) or not parameters:
        return {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": _PROMPT_FALLBACK_FIELD_DESCRIPTION,
                }
            },
            "required": ["prompt"],
        }

    if not _is_known_empty_default(parameters):
        return parameters

    return {
        "type": "object",
        "properties": {
            "prompt": {
                "type": "string",
                "description": _PROMPT_FALLBACK_FIELD_DESCRIPTION,
            }
        },
        "required": ["prompt"],
    }


_PROMPT_FALLBACK_FIELD_DESCRIPTION = (
    "Full, self-contained brief for the skill — describe the "
    "artefact to produce and anything the skill needs to know. "
    "Examples: 'Create a 3-slide deck of Q4 findings with a "
    "title slide, two body slides, and a CTA' / 'Build an "
    "on-brand HTML landing page with hero, three findings, "
    "and a workshop CTA'. The brief is the only text the "
    "skill sees — write it as if the skill has no prior "
    "context (retrieval is handled separately)."
)


def _trim_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """Drop the oldest messages until the payload fits the locked caps."""
    if not messages:
        return None
    trimmed = messages[-_HISTORY_MAX_MESSAGES:]
    encoded = json.dumps(trimmed, ensure_ascii=False).encode("utf-8")
    while trimmed and len(encoded) > _HISTORY_MAX_BYTES:
        trimmed = trimmed[1:]
        encoded = json.dumps(trimmed, ensure_ascii=False).encode("utf-8")
    return trimmed or None


def _split_kwargs(
    kwargs: dict[str, Any],
) -> tuple[str, str | None, bool, dict[str, Any]]:
    """Peel ``prompt`` / ``content`` / ``iterate_on_prior`` from kwargs.
    Legacy ``prior_plan_id`` arg from older agent builds is treated as
    iteration intent (value discarded — canonical ID comes from
    cross-session memory).
    """
    prompt_raw = kwargs.pop("prompt", "")
    prompt = str(prompt_raw) if prompt_raw is not None else ""

    content_raw = kwargs.pop("content", None)
    content = None if content_raw is None else str(content_raw)

    iterate_on_prior_raw = kwargs.pop("iterate_on_prior", None)
    iterate_on_prior = bool(iterate_on_prior_raw)

    legacy_prior_plan_id = kwargs.pop("prior_plan_id", None)
    if legacy_prior_plan_id and not iterate_on_prior:
        iterate_on_prior = True

    return prompt, content, iterate_on_prior, kwargs


# ---------------------------------------------------------------------------
# Tool factory
# ---------------------------------------------------------------------------


def build_skill_tool(
    *,
    skill: SkillDescriptor,
    client: ThinkyActionsClient,
    artifact_url_prefix: str,
) -> tuple[BaseTool, ToolMetadata]:
    """Return the ``(BaseTool, ToolMetadata)`` pair for one skill.

    The tool closes over the skill id / expected latency / artifact
    prefix so rebuilding it on a catalog refresh is cheap — drop the old
    closure, capture a new one.
    """
    skill_id = skill.id
    expected_latency_ms = skill.expected_latency_ms

    async def _execute(**kwargs: Any) -> str:
        """Dispatch the skill and return a JSON envelope.

        Kwargs are the skill-specific arguments the agent (or slash
        dispatcher) emitted. The runtime ``RunnableConfig`` — carrying
        ``thread_id``, an optional per-node ``budget_ms`` override, and
        a structured ``retrieval_context`` — is read off LangChain's
        per-async-task ContextVar via ``ensure_config()``. This avoids
        the brittle "config is a kwarg" path StructuredTool exposes via
        its function signature, which silently drops the config when
        the signature shape changes.
        """
        config: RunnableConfig = ensure_config()
        conversation_id = _extract_thread_id(config)
        user_id = get_current_user_id() or None
        prompt, content, iterate_on_prior, params = _split_kwargs(dict(kwargs))

        # Structural invariant — fresh dispatch needs a slash this turn.
        # Encoded here (not via prompt) so a failed iteration can't
        # silently regenerate and discard the user's prior content.
        # Closes the gap left by the agent_node slash-only bind gate.
        thinky_cfg = get_thinky_actions_config()
        was_slash_dispatch = get_was_skill_dispatch()
        if thinky_cfg.skills_require_slash and not was_slash_dispatch and not iterate_on_prior:
            slash = skill.slash_command or "the matching slash command"
            slash_hint = f"`{slash}`" if skill.slash_command else slash
            logger.warning(
                "thinky_actions_tool_fresh_dispatch_refused_no_slash",
                skill=skill_id,
                conversation_id=conversation_id,
            )
            return json.dumps(
                {
                    "status": "failure",
                    "skill": skill_id,
                    "error": {
                        "code": "skill_requires_slash",
                        "message": (
                            f"A fresh {skill_id} run requires the user to "
                            f"explicitly type {slash_hint}. If they want to "
                            f"UPDATE the prior artifact, set "
                            f"``iterate_on_prior=true`` instead. Tell the "
                            f"user to retype with {slash_hint} followed by "
                            f"their brief."
                        ),
                        "status_code": 403,
                    },
                    "source": _THINKY_TOOL_SOURCE,
                }
            )

        # Iteration path — change_request only; canonical plan_id is
        # resolved from cross-session memory by (thread_id, skill_id)
        # so the LLM never transcribes a UUID. Anything outside the
        # change_request is dropped (iteration is a structured patch,
        # not a fresh generation).
        if iterate_on_prior:
            if not prompt.strip():
                logger.info(
                    "thinky_actions_tool_iteration_missing_change",
                    skill=skill_id,
                )
                return json.dumps(
                    {
                        "status": "failure",
                        "skill": skill_id,
                        "error": {
                            "code": "missing_change_request",
                            "message": (
                                "Iteration on a prior plan needs a change "
                                "description. Add what you want changed after "
                                "the slash command — e.g. '/create-deck change "
                                "slide 2 title to Q3 Highlights'."
                            ),
                        },
                        "source": _THINKY_TOOL_SOURCE,
                    }
                )

            # Resolve the canonical plan_id. Cross-session memory is
            # the single source of truth — it was written by ``finalize``
            # at the end of the prior dispatching turn. If no record
            # exists, the user asked for iteration but there's nothing
            # to iterate on; return a structured error so the agent
            # tells the user to type the slash command for fresh
            # generation (rather than silently regenerating, which
            # discards their prior content without consent).
            from ....graph.cross_session_memory import get_latest_plan, resolve_runtime_store

            store = resolve_runtime_store(dict(config), None)
            canonical_plan_id: str | None = None
            if store is not None and conversation_id:
                record = await get_latest_plan(store, thread_id=conversation_id, skill_id=skill_id)
                if record is not None:
                    canonical_plan_id = record.latest_plan_id

            if not canonical_plan_id:
                logger.warning(
                    "thinky_actions_tool_iteration_no_prior_plan",
                    skill=skill_id,
                    conversation_id=conversation_id,
                )
                return json.dumps(
                    {
                        "status": "failure",
                        "skill": skill_id,
                        "error": {
                            "code": "no_prior_plan_to_iterate",
                            "message": (
                                f"You asked to update a previous {skill_id} "
                                f"artifact, but there's no prior plan in this "
                                f"thread to iterate on. Type the matching slash "
                                f"command (e.g. /create-deck) followed by your "
                                f"brief to generate one fresh."
                            ),
                            "status_code": 404,
                        },
                        "source": _THINKY_TOOL_SOURCE,
                    }
                )

            # Cross-skill iteration overreach detector (observability
            # only — no behaviour change). Flags the case where the
            # agent dispatches skill A with iterate_on_prior=True but
            # the user's latest HumanMessage explicitly named skill B.
            # Lets Phoenix compute the false-iteration rate post-prompt
            # fix. The agent has full chat context and may legitimately
            # iterate on a skill the user didn't name in the latest
            # message (e.g. "fix that"); the warning is signal not gate.
            user_text = _latest_user_text()
            user_named_skill = _detect_skill_keyword(user_text) if user_text else None
            skill_mismatch = user_named_skill is not None and user_named_skill != skill_id
            if skill_mismatch:
                logger.warning(
                    "thinky_actions_tool_iteration_skill_mismatch",
                    dispatched_skill=skill_id,
                    user_named_skill=user_named_skill,
                    conversation_id=conversation_id,
                    prior_plan_id=canonical_plan_id[:12],
                    user_text_chars=len(user_text),
                )

            logger.info(
                "thinky_actions_tool_iteration_invoke",
                skill=skill_id,
                conversation_id=conversation_id,
                prior_plan_id=canonical_plan_id[:12],
                change_request_chars=len(prompt),
                skill_mismatch=skill_mismatch,
            )
            # SC-005 — iteration adoption rate slice on the tool span.
            add_node_attributes(
                "thinky_skill_tool",
                skill_id=skill_id,
                skill_iteration_dispatched=True,
                skill_iteration_mismatch=skill_mismatch,
            )
            iter_result = await client.skills_edit(
                prior_plan_id=canonical_plan_id,
                change_request=prompt,
                conversation_id=conversation_id,
                user_id=user_id,
            )
            if not is_success(iter_result):
                logger.warning(
                    "thinky_actions_tool_iteration_failed",
                    skill=skill_id,
                    prior_plan_id=canonical_plan_id[:12],
                    error_code=iter_result.error.code,
                    status_code=iter_result.error.status_code,
                    has_details=bool(iter_result.error.details),
                )
                # Forward upstream ``details`` (e.g. patcher rationale +
                # clarification suggestions) into the agent-visible
                # envelope. The agent's ``skill_artifact_handling`` block
                # uses ``error.details.suggestions`` to render structured
                # options without baking domain rules into its prompt.
                error_payload: dict[str, Any] = {
                    "code": iter_result.error.code,
                    "message": iter_result.error.message,
                    "status_code": iter_result.error.status_code,
                }
                if iter_result.error.details:
                    error_payload["details"] = iter_result.error.details
                return json.dumps(
                    {
                        "status": "failure",
                        "skill": skill_id,
                        "error": error_payload,
                        "source": _THINKY_TOOL_SOURCE,
                    }
                )
            return _serialise_action_result(
                iter_result.value,
                artifact_prefix=artifact_url_prefix,
                skill_id=skill_id,
            )

        # Missing-brief guard (US2 Acceptance #3): ``/create-deck`` alone
        # ships an empty prompt. Thinky Actions would either 400 or
        # generate a low-signal artifact; surface a structured failure
        # envelope so the agent can tell the user what went wrong and
        # re-prompt.
        if not prompt.strip():
            logger.info("thinky_actions_tool_missing_brief", skill=skill_id)
            return json.dumps(
                {
                    "status": "failure",
                    "skill": skill_id,
                    "error": {
                        "code": "missing_brief",
                        "message": (
                            "No brief was supplied for this skill. Add a "
                            "description after the slash command — e.g. "
                            "'/create-deck a three-slide summary of our "
                            "Q4 findings'."
                        ),
                    },
                    "source": _THINKY_TOOL_SOURCE,
                }
            )

        budget_ms = _compute_budget_ms(
            expected_latency_ms,
            _node_budget_ms(config),
        )
        retrieval_context = _extract_retrieval_context(config)
        conversation_history = _extract_conversation_history(config)

        logger.info(
            "thinky_actions_tool_invoke",
            skill=skill_id,
            conversation_id=conversation_id,
            user_id_prefix=(user_id or "")[:12],
            budget_ms=budget_ms,
            has_content=content is not None,
            has_retrieval_context=retrieval_context is not None,
            history_message_count=len(conversation_history or []),
            param_keys=sorted(params),
        )
        # SC-005 denominator (total skill calls) — pairs with the
        # ``True`` emit on the iteration branch above.
        add_node_attributes(
            "thinky_skill_tool",
            skill_id=skill_id,
            skill_iteration_dispatched=False,
        )

        result = await client.execute_lra(
            skill=skill_id,
            prompt=prompt,
            conversation_id=conversation_id,
            content=content,
            params=params,
            conversation_history=conversation_history,
            retrieval_context=retrieval_context,
            budget_ms=budget_ms,
            user_id=user_id,
        )

        if not is_success(result):
            logger.warning(
                "thinky_actions_tool_failed",
                skill=skill_id,
                error_code=result.error.code,
                status_code=result.error.status_code,
                raw_message=result.error.message,
            )
            # Timeout-class errors are the dominant live failure mode
            # (skill budget exceeded server-side, or LRA ReadTimeout when
            # the server takes longer than the client allows). The raw
            # upstream message is a stack-tracey string the agent tends
            # to paraphrase into invented content. Hand it a friendly,
            # actionable sentence instead — the agent's natural
            # narration then points the user at a recovery they can
            # take, rather than fabricating a partial result. 4xx /
            # auth / circuit-breaker pass through verbatim because the
            # upstream detail is genuinely useful there.
            if result.error.code in ("http_504", "timeout"):
                friendly_message = (
                    f"The '{skill_id}' skill did not finish within its "
                    "latency budget. This usually means the brief had "
                    "a lot of implicit scope — try narrowing it (e.g. "
                    "'a 5-slide deck on Q4 revenue' instead of an "
                    "open-ended 'make a deck') and try again. No "
                    "partial output was saved."
                )
            else:
                friendly_message = result.error.message
            return json.dumps(
                {
                    "status": "failure",
                    "skill": skill_id,
                    "error": {
                        "code": result.error.code,
                        "message": friendly_message,
                        "status_code": result.error.status_code,
                    },
                    "source": _THINKY_TOOL_SOURCE,
                }
            )

        return _serialise_action_result(
            result.value,
            artifact_prefix=artifact_url_prefix,
            skill_id=skill_id,
        )

    # If the skill declares no parameters, the upstream LLM has nothing
    # to fill in when it tool-calls the skill — it lands with args={}
    # and our wrapper's empty-prompt guard trips (``missing_brief``).
    # Synthesize a required ``prompt`` field so the agent prompts the
    # skill with a meaningful brief on Case 3 free-text turns. Real
    # parameters from the catalog still take precedence; only the
    # empty-schema default is hoisted.
    args_schema = _inject_prior_plan_id_field(_args_schema_with_prompt_fallback(skill.parameters))

    tool = StructuredTool.from_function(
        name=skill.id,
        description=(
            skill.short_description or f"Thinky Actions skill: {skill.display_name or skill.id}"
        ),
        coroutine=_execute,
        args_schema=args_schema,  # type: ignore[arg-type]
    )

    metadata = ToolMetadata(
        id=skill.id,
        display_name=skill.display_name or skill.id,
        category=ToolCategory.THINKY_ACTIONS,
        description=skill.short_description or skill.display_name or skill.id,
        prompt_description=skill.short_description,
        # Thinky tools are bound server-side for every request; marking
        # them "internal with domain=internal" routes them through the
        # always-on auto-injection path in ``agent._extract_enabled_tools``.
        # They still surface in ``/api/glass-box/tools`` because
        # ``is_visible_to_frontend`` keeps the ``domain=internal``
        # sentinel visible.
        internal=True,
        domain="internal",
        enabled_by_default=True,
        source=_THINKY_TOOL_SOURCE,
        slash_command=skill.slash_command or "",
    )
    return tool, metadata


def register_thinky_actions_tools(
    registry: ToolRegistry,
    catalog: ThinkyActionsCatalog,
    *,
    client: ThinkyActionsClient,
    artifact_url_prefix: str,
) -> None:
    """Populate ``registry`` from the catalog's current snapshot.

    Called once during server lifespan AFTER
    ``ThinkyActionsCatalog.initialize()`` completes. Idempotent:
    registering the same skill twice is a no-op (the existing
    registration wins and we log a warning, mirroring the other
    loaders).
    """
    added = 0
    for skill in catalog.all_skills():
        if skill.visibility != "public":
            continue
        if registry.is_registered(skill.id):
            continue
        tool, metadata = build_skill_tool(
            skill=skill,
            client=client,
            artifact_url_prefix=artifact_url_prefix,
        )
        registry.register(tool, metadata)
        added += 1

    logger.info(
        "thinky_actions_tools_registered",
        added=added,
        total=len(catalog.all_skills()),
    )


def sync_registry_with_catalog(
    registry: ToolRegistry,
    *,
    client: ThinkyActionsClient,
    artifact_url_prefix: str,
) -> None:
    """Install a catalog listener that keeps ``registry`` in sync.

    On every refresh tick the listener diffs against the cache and
    creates / drops / rebuilds the tool bindings. Named so it reads
    correctly from both the lifespan wiring and tests.
    """
    catalog = get_catalog()

    def _listener(change: CatalogChange) -> None:
        added, removed_ids, changed = change

        for skill in added:
            if skill.visibility != "public":
                continue
            if registry.is_registered(skill.id):
                continue
            tool, metadata = build_skill_tool(
                skill=skill,
                client=client,
                artifact_url_prefix=artifact_url_prefix,
            )
            registry.register(tool, metadata)

        for skill_id in removed_ids:
            registry.drop(skill_id)

        for skill in changed:
            registry.drop(skill.id)
            if skill.visibility != "public":
                continue
            tool, metadata = build_skill_tool(
                skill=skill,
                client=client,
                artifact_url_prefix=artifact_url_prefix,
            )
            registry.register(tool, metadata)

    catalog.add_listener(_listener)


def get_configured_artifact_prefix() -> str:
    """Convenience accessor — the prefix LRA uses when rewriting URLs."""
    return get_thinky_actions_config().artifact_url_prefix


__all__ = [
    "build_skill_tool",
    "get_configured_artifact_prefix",
    "register_thinky_actions_tools",
    "sync_registry_with_catalog",
]
