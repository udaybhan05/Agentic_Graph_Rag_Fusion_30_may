"""Slash-command dispatch node — sits in front of ``conversational_gate``.

Handles Case 2 of the LRA / Thinky Actions integration (scope L7 + L9):

* When an inbound user turn starts with ``/``, we parse it into
  ``(slash, rest)`` and look the slash up in the Thinky Actions
  catalog.
* On a hit we **rewrite the user message to embed the dispatch intent
  and route to ``agent``** — bypassing the gate (we already know the
  turn is substantive) but keeping the agent in charge of tool
  selection. The agent decides whether to call KB / web tools first
  (artifact-rich requests like "/create-deck about emagine" benefit
  from research) or dispatch the skill directly (utility requests like
  "/currency-convert 100 USD to EUR"). Either way, the slash command
  becomes a UX hint about the user's target skill, not a hard
  routing shortcut.
* On a miss we trigger one best-effort catalog refresh and re-check.
  Still missing → fall through to ``conversational_gate`` unchanged;
  the agent LLM handles the request as free text (Case 3).
* On non-slash turns we pass through to ``conversational_gate`` with
  zero added cost — no LLM call, no network hit.

Why a dedicated node instead of extending ``conversational_gate``:

* ``conversational_gate`` already has one job (conversational vs
  substantive classification). Overloading it muddles the trace.
* A free-standing node gives slash-aware behaviours (intent rewrite,
  command history, future overrides) a clean hook without yet another
  branch in the gate.
* The graph diagram reads naturally: entry → slash_dispatch → (agent |
  conversational_gate) → … .
"""

from __future__ import annotations

import re
import shlex
from typing import Any, Literal

import structlog
from langchain_core.messages import (
    BaseMessage,
    HumanMessage,
    RemoveMessage,
)
from langgraph.types import Command

from ...core.config import is_thinky_actions_enabled
from ...core.thinky_actions_catalog import ThinkyActionsCatalog, get_catalog
from ...core.thinky_actions_models import SkillDescriptor
from ...observability.attributes import add_node_attributes, capture_current_span
from ...tools import get_tool_registry
from ..state import RetrievalState

logger = structlog.get_logger()


SlashTarget = Literal["conversational_gate", "agent", "direct_response"]


# Slash command tokens at a word boundary. The lookbehind requires
# start-of-string or whitespace before the ``/`` so URLs
# (``http://example.com/path``) and embedded paths don't trigger.
# Capture group 1 is the command name (without the leading slash).
# We accept ``[a-z][a-z0-9_-]*`` (case-insensitive) — the same shape the
# Thinky Actions catalog publishes for ``slash_command``.
_SLASH_TOKEN_RE = re.compile(
    r"(?:(?<=^)|(?<=\s))/([a-z][a-z0-9_-]*)",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def _latest_human_message(messages: list[BaseMessage]) -> HumanMessage | None:
    """Return the latest ``HumanMessage`` in ``messages`` or ``None``.

    Skips system-injected human messages (e.g. the reflect checkpoint)
    via the same name sentinel ``conversational_gate`` uses; a real user
    turn never carries a ``name`` attribute.
    """
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage) and not getattr(msg, "name", None):
            return msg
    return None


def _extract_latest_user_text(messages: list[BaseMessage]) -> str:
    """Best-effort extraction of the latest user message's text.

    Matches the logic in ``conversational_gate`` so the two nodes agree
    on what counts as "the current user message". Tool / assistant
    turns are skipped; multimodal content is flattened to its text
    parts.
    """
    for msg in reversed(messages):
        if not isinstance(msg, HumanMessage):
            continue
        content = msg.content
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = [
                item.get("text", "")
                for item in content
                if isinstance(item, dict) and item.get("type") == "text"
            ]
            return " ".join(p for p in parts if p)
        if content is None:
            return ""
        return str(content)
    return ""


def _extract_slash_candidates(text: str) -> list[tuple[str, int, int]]:
    """Return all slash-command candidates in ``text`` at word boundaries.

    Each tuple is ``(slash, start, end)`` where ``slash`` is case-folded
    (``/createdeck``) and ``start``/``end`` index the slash token within
    ``text``. Word boundary = start-of-string or whitespace before the
    ``/`` — so URLs (``http://example.com/path``), inline file paths,
    and double slashes (``//etc/passwd``) don't match.
    """
    if not text:
        return []
    out: list[tuple[str, int, int]] = []
    for m in _SLASH_TOKEN_RE.finditer(text):
        slash = "/" + m.group(1).casefold()
        out.append((slash, m.start(), m.end()))
    return out


def _strip_slash_token_at(text: str, start: int, end: int) -> str:
    """Excise the slash token at ``[start, end)`` and tidy adjacent space.

    Used to derive the agent's "topic" when the slash sits mid-sentence
    (``"Build a /create-deck for me"`` -> ``"Build a for me"``). Without
    the whitespace collapse the topic would carry a visible double space
    where the token used to be.
    """
    before = text[:start]
    after = text[end:]
    if before.endswith((" ", "\t")) and after.startswith((" ", "\t")):
        return (before + after.lstrip(" \t")).strip()
    return (before + after).strip()


def _parse_slash(text: str) -> tuple[str, str] | None:
    """Return ``(slash, topic)`` for the first slash candidate in ``text``.

    Recognises ``/skill`` at the start of the message OR mid-sentence
    (``"Please use /skill now"``) — the matcher is regex-driven with
    word-boundary anchoring (start-of-string or whitespace before ``/``)
    so URLs (``http://x/y``), embedded paths, and double slashes
    (``//etc/passwd``) don't trigger. Returns ``None`` for messages with
    no slash candidate.

    ``topic`` is the message text minus the matched slash token, with
    the resulting whitespace gap collapsed — gives the agent a clean
    paraphrase of the user's stated request. For a leading-only case
    this is identical to the legacy "rest of message after slash"
    behaviour.

    Note: when the message contains MULTIPLE distinct slash tokens the
    node-level disambiguation (catalog match + ambiguity check) runs
    against the full candidate list — this helper only returns the
    first occurrence so unit tests have a stable handle on the legacy
    contract.
    """
    candidates = _extract_slash_candidates(text)
    if not candidates:
        return None
    slash, start, end = candidates[0]
    topic = _strip_slash_token_at(text, start, end)
    return slash, topic


def _strip_leading_slash_token(text: str) -> str:
    """Remove the leading ``/slash`` token from a user message.

    Used by the unknown-slash fallback (FR-007): when no catalog entry
    matches, we let the rest of the graph handle the turn as free text,
    but only AFTER the slash is gone — otherwise the spec-020 lane
    classifier and agent LLM see ``/unknown-cmd rest of text`` and can
    lane-classify the slash noise as an internal entity.
    """
    stripped = text.lstrip()
    if not stripped.startswith("/") or stripped.startswith("//"):
        return text
    head, sep, rest = stripped.partition(" ")
    # Preserve the original leading whitespace so the FE sees the same
    # formatting it sent minus the slash token.
    lead = text[: len(text) - len(stripped)]
    return (lead + (rest if sep else "")).strip() or ""


def _match_slash_in_catalog(catalog: ThinkyActionsCatalog, slash: str) -> SkillDescriptor | None:
    """Resolve a normalised slash command to a ``SkillDescriptor``.

    Only returns executable (``visibility="public"``) skills and skills
    whose tool is currently bound in the process registry — a skill
    that appears in the catalog but failed to bind (e.g. duplicate id)
    should NOT be treated as executable here; we fall through to
    Case 3 LLM routing instead of dispatching to a missing tool.
    """
    descriptor = catalog.find_by_slash(slash)
    if descriptor is None:
        return None
    if descriptor.visibility != "public":
        return None
    if not get_tool_registry().is_executable(descriptor.id):
        return None
    return descriptor


def _build_slash_dispatch_hint(
    skill: SkillDescriptor,
    *,
    original_text: str,
    topic: str,
) -> dict[str, str]:
    """Build the dispatch hint that ``agent_node`` reads from state and
    injects into its system prompt. The user's ``HumanMessage`` is
    intentionally left untouched on this code path so the FE keeps
    showing the original input (``/create-deck about emagine``) instead
    of an internal rewrite.

    Why a state field instead of a synthetic message:

    * Replacing the ``HumanMessage`` made the FE's chat bubble show the
      rewritten prompt, which leaked agent-internal phrasing into the
      conversation log.
    * Injecting an extra ``SystemMessage`` mid-conversation works for
      one model family but not all (some providers cap consecutive
      system messages, others render them inline as user-visible text).
    * A typed state field is the clean LangGraph idiom — the agent's
      ``_build_system_prompt`` already composes per-turn dynamic blocks
      (``turn_intent_block``, ``prior_plans_block``); the dispatch hint
      slots in the same way.
    """
    return {
        "slash": skill.slash_command or "",
        "skill_id": skill.id,
        "topic": topic,
        "original_content": original_text,
    }


def _extract_extra_args(rest: str) -> dict[str, Any]:
    """Best-effort parse of ``key=value`` pairs from a slash tail.

    Reserved for future use — today we keep the behaviour minimal
    (prompt-only) so the tool surface is predictable. Declared here so
    unit tests can exercise the parsing logic before it's wired in.
    """
    extras: dict[str, Any] = {}
    if not rest:
        return extras
    try:
        parts = shlex.split(rest)
    except ValueError:
        return extras
    for part in parts:
        if "=" not in part:
            continue
        key, _, value = part.partition("=")
        key = key.strip()
        if not key or key in extras:
            continue
        extras[key] = value.strip()
    return extras


# ---------------------------------------------------------------------------
# Node
# ---------------------------------------------------------------------------


async def slash_dispatch_node(
    state: RetrievalState,
) -> Command[SlashTarget]:
    """Route the turn to ``tools`` on a slash-hit, else pass through.

    Emits a structured span annotation so traces show which branch
    fired and why — useful for debugging "why did LRA call the LLM on
    what looked like a slash command".
    """
    node_span = capture_current_span()

    tools_bound = state.get("tools") or []
    messages: list[BaseMessage] = state.get("messages", [])
    text = _extract_latest_user_text(messages)

    # The top-level ``route_entry`` already sends zero-tool requests
    # straight to ``direct_response``. This node is only reached when
    # the caller sent a non-empty tools array, but we still guard in
    # case a test wires the graph differently.
    if not tools_bound:
        return Command(goto="direct_response")

    candidates = _extract_slash_candidates(text)
    if not candidates:
        add_node_attributes(
            "slash_dispatch",
            span=node_span,
            **{"slash_dispatch.branch": "pass_through", "slash_dispatch.reason": "no_slash"},
        )
        return Command(goto="conversational_gate")

    # First candidate stands in for span/log slugs even when the message
    # carries multiple — keeps trace fields predictable for non-dispatch
    # branches.
    first_slash = candidates[0][0]

    if not is_thinky_actions_enabled():
        # Feature flag off — never attempt dispatch, just pass through.
        # The agent LLM will treat the slash as plain text.
        add_node_attributes(
            "slash_dispatch",
            span=node_span,
            **{
                "slash_dispatch.branch": "pass_through",
                "slash_dispatch.reason": "feature_flag_off",
                "slash_dispatch.slash": first_slash,
            },
        )
        logger.info("slash_dispatch_feature_flag_off", slash=first_slash)
        return Command(goto="conversational_gate")

    catalog = get_catalog()

    # Resolve every unique candidate against the catalog. Preserve
    # first-seen order so a single match remains positionally stable
    # for topic computation.
    matched: list[tuple[str, int, int, SkillDescriptor]] = []
    seen: set[str] = set()
    for slash, start, end in candidates:
        if slash in seen:
            continue
        seen.add(slash)
        skill = _match_slash_in_catalog(catalog, slash)
        if skill is not None:
            matched.append((slash, start, end, skill))

    # One cheap refresh on a full miss — an FE deploy adding a slash
    # without a bounce should land on the right tool within seconds.
    if not matched and catalog.is_initialized:
        try:
            await catalog.refresh_once()
        except Exception:  # noqa: BLE001 — refresh best-effort
            logger.warning("slash_dispatch_catalog_refresh_failed", slash=first_slash)
        for slash, start, end in candidates:
            if any(slash == m[0] for m in matched):
                continue
            skill = _match_slash_in_catalog(catalog, slash)
            if skill is not None:
                matched.append((slash, start, end, skill))

    distinct_matched = {m[0] for m in matched}

    if len(distinct_matched) > 1:
        # Multiple distinct catalog-known slashes in one message —
        # e.g. "should I use /create-deck or /create-presentation?".
        # Falling through lets the agent ask the user to choose,
        # rather than silently dispatching one. The user message stays
        # intact so the agent sees the full question.
        add_node_attributes(
            "slash_dispatch",
            span=node_span,
            **{
                "slash_dispatch.branch": "pass_through",
                "slash_dispatch.reason": "ambiguous_multiple_slashes",
                "slash_dispatch.candidates": ",".join(sorted(distinct_matched)),
            },
        )
        logger.info(
            "slash_dispatch_ambiguous",
            slashes=sorted(distinct_matched),
        )
        return Command(goto="conversational_gate")

    if not matched:
        # FR-007: unknown slash(es) → fall back to free-text routing.
        # Strip a leading ``/slash`` token so the gate / agent see clean
        # prose; embedded unknown slashes are left in place since the
        # surrounding sentence still reads naturally and stripping
        # mid-sentence would warp the meaning. Mutating an existing
        # HumanMessage in the add_messages reducer means we delete the
        # original and re-insert the rewritten one (LangGraph keys by
        # id — RemoveMessage is the sanctioned way to evict).
        update: dict[str, Any] = {}
        original = _latest_human_message(messages)
        if original is not None:
            rewritten_text = _strip_leading_slash_token(text)
            if rewritten_text != text:
                new_msg = HumanMessage(
                    content=rewritten_text,
                    additional_kwargs={
                        **(original.additional_kwargs or {}),
                        "slash_dispatch_rewrite": {
                            "original_slash": first_slash,
                            "original_content": text,
                        },
                    },
                )
                update["messages"] = [RemoveMessage(id=original.id), new_msg]

        add_node_attributes(
            "slash_dispatch",
            span=node_span,
            **{
                "slash_dispatch.branch": "pass_through",
                "slash_dispatch.reason": "unknown_slash",
                "slash_dispatch.slash": first_slash,
                "slash_dispatch.rewrote_message": "messages" in update,
            },
        )
        logger.info(
            "slash_dispatch_unknown_slash",
            slash=first_slash,
            skill_count=len(catalog.all_skills()),
            rewrote=bool(update),
        )
        return Command(goto="conversational_gate", update=update or None)

    # Single catalog match — dispatch to agent with the slash hint.
    # ``topic`` is the message text minus the slash token, so a
    # mid-sentence dispatch ("Build a presentation using
    # /create-landing-page") preserves the user's stated intent in the
    # brief the agent forwards to the skill.
    slash, start, end, skill = matched[0]
    topic = _strip_slash_token_at(text, start, end)
    hint = _build_slash_dispatch_hint(skill, original_text=text, topic=topic)

    add_node_attributes(
        "slash_dispatch",
        span=node_span,
        **{
            "slash_dispatch.branch": "dispatch",
            "slash_dispatch.slash": slash,
            "slash_dispatch.skill": skill.id,
            "slash_dispatch.prompt_chars": len(topic),
            "slash_dispatch.target": "agent",
            "slash_dispatch.position": "leading" if start == 0 else "embedded",
        },
    )
    logger.info(
        "slash_dispatch_matched",
        slash=slash,
        skill=skill.id,
        prompt_chars=len(topic),
        target="agent",
        position="leading" if start == 0 else "embedded",
    )

    return Command(
        goto="agent",
        # ``was_skill_dispatch`` tells finalize / online-eval / cross-
        # session memory to skip their LLM scoring + preference
        # extraction for this turn. The flag never clears on subsequent
        # reducer merges within the same graph run (no node flips it
        # back to False).
        #
        # Reset ``gate_classification`` + ``turn_intent`` to the current
        # turn's reality. The gate didn't run on this turn (we bypassed
        # it), and a slash-dispatched skill call IS substantive. Without
        # this reset the previous turn's "conversational" classification
        # bleeds through the checkpointer and finalize picks the wrong
        # model badge (Haiku instead of Sonnet) and the wrong judge skip
        # reason ("conversational_gate" instead of "skill_dispatch").
        update={
            "was_skill_dispatch": True,
            "gate_classification": "substantive",
            "turn_intent": None,
            "slash_dispatch_hint": hint,
        },
    )


__all__ = ["slash_dispatch_node"]
