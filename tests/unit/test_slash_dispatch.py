"""Unit tests for the ``slash_dispatch`` graph node.

Covers the routing matrix (L7 + L9):

* Non-slash turn → pass-through to ``conversational_gate``.
* Matched slash in catalog → ``agent`` with a rewritten user message
  naming the target skill; the agent decides whether to research first
  via KB / web tools before dispatching the skill.
* Unknown slash with feature flag ON → one catalog refresh attempt, then
  fall through to ``conversational_gate`` if still missing.
* Feature flag OFF → always pass-through, never attempt dispatch.
* Empty tools array → ``direct_response`` (defensive; usually blocked
  upstream in ``route_entry``).
* Parsing edge cases: ``/`` alone, ``//path``, leading whitespace.
"""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import HumanMessage

from retrieval_agent.core.thinky_actions_catalog import (
    ThinkyActionsCatalog,
    reset_catalog,
)
from retrieval_agent.core.thinky_actions_models import SkillDescriptor
from retrieval_agent.graph.nodes.slash_dispatch import (
    _extract_extra_args,
    _extract_slash_candidates,
    _parse_slash,
    _strip_slash_token_at,
    slash_dispatch_node,
)

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_catalog() -> None:
    reset_catalog()
    yield
    reset_catalog()


def _state(text: str, *, tools: list | None = None) -> dict[str, Any]:
    msgs = [HumanMessage(content=text)] if text else []
    return {
        "messages": msgs,
        "tools": tools if tools is not None else [{"name": "domain_search"}],
    }


def _seed_catalog_with(
    monkeypatch: pytest.MonkeyPatch,
    descriptors: list[SkillDescriptor],
    *,
    executable_ids: set[str] | None = None,
) -> None:
    """Install a pre-populated catalog + stub tool registry.

    Tests for this node don't need real tool bindings — only the
    ``is_executable()`` lookup.
    """
    # 1) Pre-populate the catalog singleton.
    from retrieval_agent.core import thinky_actions_catalog as cat_module

    catalog = ThinkyActionsCatalog()
    catalog._skills = {d.id: d for d in descriptors}
    catalog._initialized = True
    monkeypatch.setattr(cat_module, "_catalog", catalog)

    # 2) Flip the feature flag on. Patch the name *inside* the dispatch
    #    module — it imported ``is_thinky_actions_enabled`` with
    #    ``from ...core.config import …``, so patching the original in
    #    ``core.config`` does not update the dispatch-module binding.
    import retrieval_agent.graph.nodes.slash_dispatch as dispatch_module_for_flag

    monkeypatch.setattr(dispatch_module_for_flag, "is_thinky_actions_enabled", lambda: True)

    # 3) Stub the tool registry ``is_executable`` lookup — by default every
    #    seeded skill counts as executable.
    executable = executable_ids if executable_ids is not None else {d.id for d in descriptors}
    import retrieval_agent.graph.nodes.slash_dispatch as dispatch_module

    class _FakeRegistry:
        def is_executable(self, tool_id: str) -> bool:
            return tool_id in executable

    monkeypatch.setattr(dispatch_module, "get_tool_registry", lambda: _FakeRegistry())


# ---------------------------------------------------------------------------
# Pure-parsing helpers
# ---------------------------------------------------------------------------


def test_parse_slash_returns_none_on_plain_text() -> None:
    assert _parse_slash("") is None
    assert _parse_slash("hey there") is None


def test_parse_slash_extracts_head_and_rest() -> None:
    assert _parse_slash("/create-deck make a 5-slide deck about Q4") == (
        "/create-deck",
        "make a 5-slide deck about Q4",
    )


def test_parse_slash_normalises_casing_and_strips_leading_space() -> None:
    assert _parse_slash("   /CreateDeck hello")[0] == "/createdeck"


def test_parse_slash_rejects_degenerate_forms() -> None:
    assert _parse_slash("/") is None
    assert _parse_slash("//etc/passwd") is None, (
        "double slash must be ignored — prevents path-like injections"
    )


def test_extract_extra_args_parses_key_value_pairs() -> None:
    extras = _extract_extra_args('style=corporate theme="navy blue"')
    assert extras == {"style": "corporate", "theme": "navy blue"}


def test_extract_extra_args_ignores_bare_tokens() -> None:
    """Bare words (no ``=``) are skipped; valid ``key=value`` pairs remain."""
    extras = _extract_extra_args("bare word key=ok another_bare")
    assert extras == {"key": "ok"}


def test_extract_extra_args_returns_empty_on_shlex_failure() -> None:
    """Unclosed quote → shlex raises ValueError → we return ``{}``.

    Losing the one valid pair in this edge case is acceptable; we'd
    rather emit zero args than half-parse a malformed string.
    """
    extras = _extract_extra_args("key=ok mismatched'quote")
    assert extras == {}


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------


async def test_no_slash_passes_through_to_conversational_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_catalog_with(monkeypatch, [])

    state = _state("hey, how are you?")
    cmd = await slash_dispatch_node(state)

    assert cmd.goto == "conversational_gate"
    assert cmd.update in (None, {})


async def test_matched_slash_routes_to_agent_with_state_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Matched slash → set ``slash_dispatch_hint`` on state and route
    to ``agent``. The user's HumanMessage is left unchanged so the FE
    keeps showing the original "/create-deck Q4 OKRs, 5 slides"
    instead of an internal rewrite. The agent reads the hint from
    state and injects a directive block into its system prompt."""
    _seed_catalog_with(
        monkeypatch,
        [
            SkillDescriptor(
                id="html-presentation",
                display_name="HTML Deck",
                short_description="Create a deck.",
                slash_command="/create-deck",
            )
        ],
    )

    state = _state("/create-deck Q4 OKRs, 5 slides")
    cmd = await slash_dispatch_node(state)

    assert cmd.goto == "agent"
    update = cmd.update or {}
    # User's HumanMessage MUST stay untouched — the FE renders the
    # latest HumanMessage in the chat bubble; rewriting it leaks
    # internal phrasing into the user-visible conversation log.
    assert "messages" not in update
    hint = update.get("slash_dispatch_hint")
    assert hint == {
        "slash": "/create-deck",
        "skill_id": "html-presentation",
        "topic": "Q4 OKRs, 5 slides",
        "original_content": "/create-deck Q4 OKRs, 5 slides",
    }


async def test_unknown_slash_passes_through_after_best_effort_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unknown slash → one refresh attempt → still missing → gate fallback."""
    _seed_catalog_with(monkeypatch, [])

    # Ensure the single refresh attempt we trigger doesn't explode.
    from retrieval_agent.core.thinky_actions_catalog import get_catalog

    refreshes: list[int] = []

    async def _fake_refresh() -> None:
        refreshes.append(1)

    monkeypatch.setattr(get_catalog(), "refresh_once", _fake_refresh)

    cmd = await slash_dispatch_node(_state("/mystery something"))

    assert cmd.goto == "conversational_gate"
    assert len(refreshes) == 1, "one refresh attempt on miss"


async def test_feature_flag_off_skips_dispatch_entirely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_catalog_with(
        monkeypatch,
        [
            SkillDescriptor(
                id="html-presentation",
                display_name="HTML",
                short_description="x",
                slash_command="/create-deck",
            )
        ],
    )
    # Override seed default: flag off.
    import retrieval_agent.graph.nodes.slash_dispatch as dispatch_module_for_flag

    monkeypatch.setattr(dispatch_module_for_flag, "is_thinky_actions_enabled", lambda: False)

    cmd = await slash_dispatch_node(_state("/create-deck anything"))
    assert cmd.goto == "conversational_gate"


async def test_empty_tools_array_routes_to_direct_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_catalog_with(monkeypatch, [])
    cmd = await slash_dispatch_node(_state("hello", tools=[]))
    assert cmd.goto == "direct_response"


async def test_matched_slash_sets_was_skill_dispatch_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-019/FR-020: finalize / preferences / online-eval rely on
    ``was_skill_dispatch=True`` in state to know they should skip scoring.

    Without this test, a refactor that drops the flag silently
    re-enables preference pollution (e.g. persisting EUR because the
    slash tail said "three slides in euros") and bogus judge verdicts.
    """
    _seed_catalog_with(
        monkeypatch,
        [
            SkillDescriptor(
                id="html-presentation",
                display_name="HTML",
                short_description="x",
                slash_command="/create-deck",
            )
        ],
    )

    cmd = await slash_dispatch_node(_state("/create-deck three slides in euros"))

    assert cmd.goto == "agent"
    assert (cmd.update or {}).get("was_skill_dispatch") is True


async def test_matched_slash_resets_stale_gate_classification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Slash-dispatched turns must reset ``gate_classification`` so the
    previous turn's classification doesn't bleed through the
    checkpointer. Without this, a /create-deck after a "hey there"
    greeting reports the Haiku model badge in finalize (because the
    stale ``gate_classification == "conversational"`` wins over
    ``was_skill_dispatch`` in the model_id selection logic).
    """
    _seed_catalog_with(
        monkeypatch,
        [
            SkillDescriptor(
                id="powerpoint-deck",
                display_name="Deck",
                short_description="x",
                slash_command="/create-deck",
            )
        ],
    )

    cmd = await slash_dispatch_node(_state("/create-deck about emagine"))

    assert cmd.goto == "agent"
    update = cmd.update or {}
    assert update.get("gate_classification") == "substantive"
    assert update.get("turn_intent") is None


async def test_unknown_slash_strips_leading_token_from_user_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-007: on catalog miss, mutate the HumanMessage to drop the
    ``/slash`` token so the downstream gate / agent sees clean prose
    instead of ``/mystery foo``.

    Without this step, the spec-020 lane classifier can lane-classify
    the slash prefix as a domain entity (see FR-018 risk).
    """
    _seed_catalog_with(monkeypatch, [])

    cmd = await slash_dispatch_node(_state("/unknown-cmd summarise last week's metrics"))

    assert cmd.goto == "conversational_gate"
    update = cmd.update or {}
    msgs = update.get("messages")
    assert msgs is not None, "unknown slash must rewrite the user message"
    # First item evicts the original; second is the rewritten HumanMessage.
    assert len(msgs) == 2
    rewritten = msgs[1]
    assert isinstance(rewritten, HumanMessage)
    assert rewritten.content == "summarise last week's metrics"
    assert (
        rewritten.additional_kwargs.get("slash_dispatch_rewrite", {}).get("original_slash")
        == "/unknown-cmd"
    )


async def test_matched_slash_without_executable_binding_falls_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catalog hit but the tool failed to bind → don't dispatch.

    Dispatching to a missing tool would raise inside ToolNode. Safer to
    defer to the agent LLM, which can apologise or try something else.
    """
    _seed_catalog_with(
        monkeypatch,
        [
            SkillDescriptor(
                id="html-presentation",
                display_name="HTML",
                short_description="x",
                slash_command="/create-deck",
            )
        ],
        executable_ids=set(),  # nothing bound
    )
    cmd = await slash_dispatch_node(_state("/create-deck anything"))
    assert cmd.goto == "conversational_gate"


# ---------------------------------------------------------------------------
# Slash anywhere in the message (regression: PR fixes "only matched at start")
# ---------------------------------------------------------------------------


def test_extract_slash_candidates_finds_leading_slash() -> None:
    candidates = _extract_slash_candidates("/create-deck about Q4")
    assert len(candidates) == 1
    slash, start, end = candidates[0]
    assert slash == "/create-deck"
    assert start == 0
    assert end == len("/create-deck")


def test_extract_slash_candidates_finds_embedded_slash() -> None:
    """Slash mid-sentence — the regression class fixed here. Without
    word-boundary scanning the original parser missed this and the
    agent's slash-only gate dropped the skill from the bind list."""
    text = "Please build a presentation using the /create-landing-page skill"
    candidates = _extract_slash_candidates(text)
    assert len(candidates) == 1
    slash, _, _ = candidates[0]
    assert slash == "/create-landing-page"


def test_extract_slash_candidates_skips_url_slashes() -> None:
    """``http://example.com/path`` must not produce a candidate — the
    embedded slashes are preceded by ``:`` / a letter, not whitespace."""
    candidates = _extract_slash_candidates("see http://example.com/path/info for details")
    assert candidates == []


def test_extract_slash_candidates_skips_double_slash() -> None:
    """``//etc/passwd`` would match a naive ``startswith('/')`` parser
    but not a word-boundary one — the second ``/`` is preceded by ``/``."""
    assert _extract_slash_candidates("//etc/passwd") == []
    assert _extract_slash_candidates("foo //bar baz") == []


def test_extract_slash_candidates_returns_multiple_in_order() -> None:
    text = "should I use /create-deck or /create-presentation here?"
    candidates = _extract_slash_candidates(text)
    slashes = [c[0] for c in candidates]
    assert slashes == ["/create-deck", "/create-presentation"]


def test_strip_slash_token_collapses_double_space() -> None:
    """Removing a slash from ``"a /skill b"`` must yield ``"a b"`` —
    without the collapse the topic would carry a visible double space."""
    text = "Build a /create-deck for me"
    start = text.index("/create-deck")
    end = start + len("/create-deck")
    assert _strip_slash_token_at(text, start, end) == "Build a for me"


def test_parse_slash_handles_embedded_slash() -> None:
    """``_parse_slash`` is the legacy public helper — its return shape
    stays the same but it now accepts mid-sentence slashes."""
    result = _parse_slash("Please build using /create-landing-page now")
    assert result == ("/create-landing-page", "Please build using now")


async def test_embedded_slash_routes_to_agent_with_topic_minus_slash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Headline regression: a turn like "I am happy with this content.
    Please build as presentation using the /create-landing-page skill"
    must dispatch to ``html-landing-pages`` with the message text minus
    the slash token as the topic. Otherwise the agent's slash-only gate
    drops thinky tools from the bind list and the LLM just describes
    what would happen."""
    _seed_catalog_with(
        monkeypatch,
        [
            SkillDescriptor(
                id="html-landing-pages",
                display_name="Landing Page",
                short_description="x",
                slash_command="/create-landing-page",
            )
        ],
    )

    message = (
        "I am happy with this content. Please build as presentation "
        "using the /create-landing-page skill"
    )
    cmd = await slash_dispatch_node(_state(message))

    assert cmd.goto == "agent"
    update = cmd.update or {}
    assert update.get("was_skill_dispatch") is True
    hint = update.get("slash_dispatch_hint") or {}
    assert hint.get("slash") == "/create-landing-page"
    assert hint.get("skill_id") == "html-landing-pages"
    assert hint.get("topic") == (
        "I am happy with this content. Please build as presentation using the skill"
    )
    # User-visible message stays intact (FE renders it).
    assert "messages" not in update


async def test_ambiguous_two_known_slashes_passes_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two distinct catalog-known slashes in one turn → ambiguous;
    fall through so the agent can ask the user to choose."""
    _seed_catalog_with(
        monkeypatch,
        [
            SkillDescriptor(
                id="powerpoint-deck",
                display_name="Deck",
                short_description="x",
                slash_command="/create-deck",
            ),
            SkillDescriptor(
                id="html-presentation",
                display_name="HTML",
                short_description="x",
                slash_command="/create-presentation",
            ),
        ],
    )

    cmd = await slash_dispatch_node(
        _state("should I use /create-deck or /create-presentation for this?")
    )

    assert cmd.goto == "conversational_gate"
    update = cmd.update or {}
    assert "slash_dispatch_hint" not in update
    assert "messages" not in update
    assert "was_skill_dispatch" not in update


async def test_repeated_same_slash_is_not_ambiguous(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two occurrences of the SAME slash → not ambiguous, dispatch."""
    _seed_catalog_with(
        monkeypatch,
        [
            SkillDescriptor(
                id="html-landing-pages",
                display_name="Landing",
                short_description="x",
                slash_command="/create-landing-page",
            )
        ],
    )

    cmd = await slash_dispatch_node(_state("/create-landing-page yes please /create-landing-page"))

    assert cmd.goto == "agent"
    hint = (cmd.update or {}).get("slash_dispatch_hint") or {}
    assert hint.get("slash") == "/create-landing-page"


async def test_known_plus_unknown_slash_dispatches_known(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One catalog-known slash + one unknown slash → dispatch the known
    one; the unknown is noise."""
    _seed_catalog_with(
        monkeypatch,
        [
            SkillDescriptor(
                id="html-landing-pages",
                display_name="Landing",
                short_description="x",
                slash_command="/create-landing-page",
            )
        ],
    )

    cmd = await slash_dispatch_node(_state("use /create-landing-page not /no-such-thing please"))

    assert cmd.goto == "agent"
    hint = (cmd.update or {}).get("slash_dispatch_hint") or {}
    assert hint.get("slash") == "/create-landing-page"
