"""Slash-only gate for thinky-actions skill tools.

Pin tests for the bind-time filter (Layer 1) in ``agent_node`` that
keeps thinky-actions skills out of the LLM's tool catalog when the
user did NOT type an explicit slash this turn AND has no prior plan
recorded for the skill in this thread.

The companion Layer 2 (tool_node defence-in-depth refusal) lives in
``test_tool_node_slash_only_gate.py``.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from langchain_core.tools import BaseTool

from retrieval_agent.graph.nodes.agent import _filter_thinky_tools_by_dispatch_state
from retrieval_agent.tools.registry.models import (
    RegisteredTool,
    ToolCategory,
    ToolMetadata,
)


def _make_tool(name: str) -> BaseTool:
    tool = MagicMock(spec=BaseTool)
    tool.name = name
    return tool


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


class _StubRegistry:
    def __init__(self, entries: dict[str, RegisteredTool]) -> None:
        self._entries = entries

    def get(self, tool_id: str) -> RegisteredTool | None:
        return self._entries.get(tool_id)


class TestSlashOnlyGate:
    """The filter drops thinky-actions skills when:

    * the gate is enabled, AND
    * ``was_skill_dispatch`` is False (user did NOT type a slash), AND
    * the skill is NOT in ``iteration_eligible_skill_ids`` (no prior
      plan in this thread).

    Non-thinky tools (KB search, web search, etc.) are unaffected; the
    gate scopes only to the thinky-actions category.
    """

    def _registry(self) -> _StubRegistry:
        return _StubRegistry(
            {
                "powerpoint-deck": _registered(
                    "powerpoint-deck", category=ToolCategory.THINKY_ACTIONS
                ),
                "html-presentation": _registered(
                    "html-presentation", category=ToolCategory.THINKY_ACTIONS
                ),
                "html-landing-pages": _registered(
                    "html-landing-pages", category=ToolCategory.THINKY_ACTIONS
                ),
                "emagine_vector_search": _registered(
                    "emagine_vector_search", category=ToolCategory.RETRIEVAL
                ),
                "perplexity_search": _registered(
                    "perplexity_search", category=ToolCategory.WEB_SEARCH
                ),
            }
        )

    def test_drops_all_thinky_tools_when_no_slash_and_no_prior_plans(self) -> None:
        tools = [
            _make_tool("powerpoint-deck"),
            _make_tool("html-presentation"),
            _make_tool("emagine_vector_search"),
            _make_tool("perplexity_search"),
        ]
        filtered, dropped = _filter_thinky_tools_by_dispatch_state(
            tools,
            registry=self._registry(),
            was_skill_dispatch=False,
            iteration_eligible_skill_ids=set(),
            enabled=True,
        )
        # Only non-thinky tools survive.
        assert {t.name for t in filtered} == {"emagine_vector_search", "perplexity_search"}
        # Dropped list names every thinky tool that was filtered out.
        assert sorted(dropped) == ["html-presentation", "powerpoint-deck"]

    def test_keeps_iteration_eligible_skill_when_no_slash(self) -> None:
        # User previously dispatched powerpoint-deck in this thread.
        # Free-text iteration ("change slide 2") is allowed for that
        # skill but not for the others.
        tools = [
            _make_tool("powerpoint-deck"),
            _make_tool("html-presentation"),
            _make_tool("html-landing-pages"),
            _make_tool("emagine_vector_search"),
        ]
        filtered, dropped = _filter_thinky_tools_by_dispatch_state(
            tools,
            registry=self._registry(),
            was_skill_dispatch=False,
            iteration_eligible_skill_ids={"powerpoint-deck"},
            enabled=True,
        )
        assert {t.name for t in filtered} == {
            "powerpoint-deck",
            "emagine_vector_search",
        }
        assert sorted(dropped) == ["html-landing-pages", "html-presentation"]

    def test_keeps_all_thinky_tools_when_slash_dispatched(self) -> None:
        # Slash command matched this turn — the gate is bypassed,
        # all thinky tools stay bound.
        tools = [
            _make_tool("powerpoint-deck"),
            _make_tool("html-presentation"),
            _make_tool("emagine_vector_search"),
        ]
        filtered, dropped = _filter_thinky_tools_by_dispatch_state(
            tools,
            registry=self._registry(),
            was_skill_dispatch=True,
            iteration_eligible_skill_ids=set(),
            enabled=True,
        )
        assert {t.name for t in filtered} == {
            "powerpoint-deck",
            "html-presentation",
            "emagine_vector_search",
        }
        assert dropped == []

    def test_disabling_flag_short_circuits_the_gate(self) -> None:
        # Feature flag off — gate doesn't fire even on free-text turn.
        tools = [
            _make_tool("powerpoint-deck"),
            _make_tool("emagine_vector_search"),
        ]
        filtered, dropped = _filter_thinky_tools_by_dispatch_state(
            tools,
            registry=self._registry(),
            was_skill_dispatch=False,
            iteration_eligible_skill_ids=set(),
            enabled=False,
        )
        assert {t.name for t in filtered} == {"powerpoint-deck", "emagine_vector_search"}
        assert dropped == []

    def test_unregistered_tool_passes_through(self) -> None:
        # If a tool isn't registered (test stub, dynamic injection),
        # the gate doesn't try to classify it — pass through.
        tools = [
            _make_tool("powerpoint-deck"),
            _make_tool("future_unknown_tool"),
        ]
        filtered, _ = _filter_thinky_tools_by_dispatch_state(
            tools,
            registry=self._registry(),
            was_skill_dispatch=False,
            iteration_eligible_skill_ids=set(),
            enabled=True,
        )
        assert "future_unknown_tool" in {t.name for t in filtered}
        assert "powerpoint-deck" not in {t.name for t in filtered}
