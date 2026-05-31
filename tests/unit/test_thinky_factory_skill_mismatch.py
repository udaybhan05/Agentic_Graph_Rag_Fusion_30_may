"""Pin: cross-skill iteration overreach detection (observability-only).

Spec 024 follow-up — production caught (PDF traces 2026-04-30) the agent
dispatching ``html-landing-pages`` with ``iterate_on_prior=True`` because
that was the only prior plan in the thread, even though the user said
"create a presentation about it". The wrapper has no business overriding
the agent's skill choice, but it CAN log the mismatch so we can prove
the prompt-side fix lands and observe drift.

These tests pin the pure helpers — the heavyweight wrapper-level
integration of the warning lives in the factory and is exercised by
the existing iteration tests in test_thinky_factory_iteration.py."""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage

from retrieval_agent.context.request_context import set_current_turn_messages
from retrieval_agent.tools.definitions.thinky.factory import (
    _detect_skill_keyword,
    _latest_user_text,
)


class TestLatestUserText:
    """Pin: ``_latest_user_text`` returns the latest USER-AUTHORED
    HumanMessage, skipping name-bearing system-injected ones (verifier
    nudges, attachment-injected synthetic prompts). Mirrors the pattern
    in tool_node._identify_redundant_clarification_calls."""

    def test_returns_string_content_from_user_message(self) -> None:
        set_current_turn_messages([HumanMessage(content="create a presentation about emagine")])
        try:
            assert _latest_user_text() == "create a presentation about emagine"
        finally:
            set_current_turn_messages(None)

    def test_skips_name_bearing_human_messages(self) -> None:
        # System-injected verifier nudge appended after the user's real
        # ask. The detector must use the user's ask, not the verifier text.
        set_current_turn_messages(
            [
                HumanMessage(content="create a deck about emagine"),
                AIMessage(content="thinking..."),
                HumanMessage(content="please use HYBRID lane", name="lane_verifier"),
            ]
        )
        try:
            assert _latest_user_text() == "create a deck about emagine"
        finally:
            set_current_turn_messages(None)

    def test_extracts_text_from_multimodal_content(self) -> None:
        set_current_turn_messages(
            [
                HumanMessage(
                    content=[
                        {"type": "image", "image_url": "https://example.com/a.png"},
                        {"type": "text", "text": "create a landing page"},
                    ]
                )
            ]
        )
        try:
            assert _latest_user_text() == "create a landing page"
        finally:
            set_current_turn_messages(None)

    def test_returns_empty_when_no_user_message_in_turn(self) -> None:
        set_current_turn_messages([AIMessage(content="hello")])
        try:
            assert _latest_user_text() == ""
        finally:
            set_current_turn_messages(None)

    def test_returns_empty_when_contextvar_unset(self) -> None:
        set_current_turn_messages(None)
        assert _latest_user_text() == ""


class TestDetectSkillKeyword:
    """``_detect_skill_keyword`` returns the first matching skill_id
    or None. Pure heuristic — observability tripwire, never used to
    override the agent."""

    def test_powerpoint_keywords(self) -> None:
        assert _detect_skill_keyword("create a deck about emagine") == "powerpoint-deck"
        assert _detect_skill_keyword("PowerPoint deck please") == "powerpoint-deck"
        assert _detect_skill_keyword("export as pptx") == "powerpoint-deck"

    def test_html_presentation_keywords(self) -> None:
        assert _detect_skill_keyword("create a presentation about it") == "html-presentation"
        assert _detect_skill_keyword("build me an HTML slide deck") == "html-presentation"
        assert _detect_skill_keyword("HTML presentation please") == "html-presentation"

    def test_html_qualifier_wins_over_bare_deck(self) -> None:
        # PDF 1 trace: user typed /create-presentation; downstream the
        # agent should treat phrases like "html slide deck" as
        # html-presentation, not powerpoint-deck. Multi-word phrase wins.
        assert _detect_skill_keyword("an html slide deck") == "html-presentation"

    def test_html_landing_pages_keywords(self) -> None:
        assert _detect_skill_keyword("create a landing page about X") == "html-landing-pages"
        assert _detect_skill_keyword("build a webpage") == "html-landing-pages"

    def test_returns_none_when_no_skill_keyword_present(self) -> None:
        # Free-text iteration verbs don't reference a skill type — they're
        # legitimate iteration intent, no warning should fire.
        assert _detect_skill_keyword("change slide 2 to be more concise") is None
        assert _detect_skill_keyword("remove the testimonial section") is None
        assert _detect_skill_keyword("swap slides 3 and 5") is None
        assert _detect_skill_keyword("") is None

    def test_case_insensitive(self) -> None:
        assert _detect_skill_keyword("CREATE A DECK") == "powerpoint-deck"
        assert _detect_skill_keyword("Build A Landing Page") == "html-landing-pages"

    def test_first_match_wins_per_registration_order(self) -> None:
        # When a string contains multiple skill keywords, the first
        # registered skill wins. This is fine because skill_mismatch
        # only fires when user_named_skill != dispatched_skill — false
        # positives on multi-keyword strings are rare and benign
        # (warning, not a gate).
        result = _detect_skill_keyword("convert deck to landing page")
        assert result in {"powerpoint-deck", "html-landing-pages"}
