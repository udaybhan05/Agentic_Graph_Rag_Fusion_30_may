"""Slash-only gate defence-in-depth in ``tool_node``.

Layer 1 (``agent_node`` bind-time filter) already prevents the LLM
from picking unauthorised thinky-actions skills. Layer 2 here is the
backstop: if a stale tool_call from an earlier turn or an LLM that
hallucinates a tool name not in its current catalog still produces a
thinky call, ``tool_node_fn`` refuses it with a structured
``skill_requires_slash`` failure envelope.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import ToolMessage

from retrieval_agent.graph.nodes.tool_node import (
    _build_skill_requires_slash_message,
    _identify_unauthorised_thinky_calls,
)
from retrieval_agent.tools.registry.models import (
    RegisteredTool,
    ToolCategory,
    ToolMetadata,
)


def _registered(tool_id: str, *, category: ToolCategory) -> RegisteredTool:
    return RegisteredTool(
        tool=None,
        metadata=ToolMetadata(
            id=tool_id,
            display_name=tool_id,
            category=category,
            description="",
        ),
    )


def _registry(entries: dict[str, RegisteredTool]) -> MagicMock:
    reg = MagicMock()
    reg.get = lambda tid: entries.get(tid)
    return reg


@pytest.fixture
def registry() -> MagicMock:
    return _registry(
        {
            "powerpoint-deck": _registered("powerpoint-deck", category=ToolCategory.THINKY_ACTIONS),
            "html-presentation": _registered(
                "html-presentation", category=ToolCategory.THINKY_ACTIONS
            ),
            "html-landing-pages": _registered(
                "html-landing-pages", category=ToolCategory.THINKY_ACTIONS
            ),
            "emagine_vector_search": _registered(
                "emagine_vector_search", category=ToolCategory.RETRIEVAL
            ),
        }
    )


def _tc(name: str, tc_id: str = "call-1") -> dict:
    return {"name": name, "id": tc_id, "args": {}}


class TestIdentifyUnauthorisedThinkyCalls:
    def test_returns_empty_when_flag_disabled(self, registry):
        # Feature flag off → gate is a no-op even on free-text turn.
        assert (
            _identify_unauthorised_thinky_calls(
                pending_calls=[_tc("powerpoint-deck")],
                was_skill_dispatch=False,
                iteration_eligible_skill_ids=set(),
                skills_require_slash=False,
                registry=registry,
            )
            == []
        )

    def test_returns_empty_when_slash_dispatched(self, registry):
        # Slash matched this turn → gate bypasses, no refusals.
        assert (
            _identify_unauthorised_thinky_calls(
                pending_calls=[_tc("powerpoint-deck")],
                was_skill_dispatch=True,
                iteration_eligible_skill_ids=set(),
                skills_require_slash=True,
                registry=registry,
            )
            == []
        )

    def test_returns_empty_when_iteration_eligible(self, registry):
        # User has a prior plan for powerpoint-deck → free-text
        # iteration is allowed for that skill.
        assert (
            _identify_unauthorised_thinky_calls(
                pending_calls=[_tc("powerpoint-deck")],
                was_skill_dispatch=False,
                iteration_eligible_skill_ids={"powerpoint-deck"},
                skills_require_slash=True,
                registry=registry,
            )
            == []
        )

    def test_blocks_thinky_call_without_slash_or_prior_plan(self, registry):
        # Free-text turn, no prior plan, agent somehow tried to call
        # the deck skill anyway → block.
        blocked = _identify_unauthorised_thinky_calls(
            pending_calls=[_tc("powerpoint-deck")],
            was_skill_dispatch=False,
            iteration_eligible_skill_ids=set(),
            skills_require_slash=True,
            registry=registry,
        )
        assert len(blocked) == 1
        assert blocked[0]["name"] == "powerpoint-deck"

    def test_blocks_only_unauthorised_thinky_calls_in_mixed_batch(self, registry):
        # Mixed batch: one iteration-eligible skill, one unauthorised
        # skill, one non-thinky tool. Only the unauthorised skill is
        # blocked; the others execute normally.
        blocked = _identify_unauthorised_thinky_calls(
            pending_calls=[
                _tc("powerpoint-deck", "call-1"),  # iteration-eligible
                _tc("html-landing-pages", "call-2"),  # NOT eligible
                _tc("emagine_vector_search", "call-3"),  # non-thinky
            ],
            was_skill_dispatch=False,
            iteration_eligible_skill_ids={"powerpoint-deck"},
            skills_require_slash=True,
            registry=registry,
        )
        assert [b["name"] for b in blocked] == ["html-landing-pages"]

    def test_unregistered_tool_not_blocked(self, registry):
        # Unknown tool name (test stub, dynamic injection) — gate
        # can't classify it, passes through. Either the actual tool
        # raises or another guard catches it.
        blocked = _identify_unauthorised_thinky_calls(
            pending_calls=[_tc("future_unknown_tool")],
            was_skill_dispatch=False,
            iteration_eligible_skill_ids=set(),
            skills_require_slash=True,
            registry=registry,
        )
        assert blocked == []


class TestBuildSkillRequiresSlashMessage:
    def test_emits_failure_envelope_with_skill_requires_slash_code(self):
        msg = _build_skill_requires_slash_message(_tc("powerpoint-deck", "call-42"))
        assert isinstance(msg, ToolMessage)
        assert msg.tool_call_id == "call-42"
        assert msg.name == "powerpoint-deck"
        payload = json.loads(msg.content)
        assert payload["status"] == "failure"
        assert payload["error"]["code"] == "skill_requires_slash"
        assert payload["error"]["status_code"] == 403
        # The user-facing message must mention the skill name so the
        # agent's narration can name it back to the user.
        assert "powerpoint-deck" in payload["error"]["message"]

    def test_falls_back_to_generic_hint_when_slash_unknown(self):
        # A skill with no slash registered (or catalog miss) still
        # produces a sensible refusal — generic "matching slash
        # command" rather than crashing.
        msg = _build_skill_requires_slash_message(_tc("unknown-skill"))
        payload = json.loads(msg.content)
        assert payload["error"]["code"] == "skill_requires_slash"
        assert "matching slash command" in payload["error"]["message"]
