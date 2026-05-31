"""Graph-topology tests for the lean architecture with conversational gate (Spec 017)."""

from __future__ import annotations

from langchain_core.messages import AIMessage


def test_route_entry_routes_to_slash_dispatch_when_tools_present():
    """Tools present → slash_dispatch (which passes through to the gate).

    The Thinky Actions integration (L7 of the LRA scope doc) inserts
    slash_dispatch in front of conversational_gate. slash_dispatch is a
    deterministic no-LLM node that only diverts on an actual slash-
    command hit — the Spec-017 flows routed to the gate still reach it
    on the very next hop.
    """
    from retrieval_agent.graph.retrieval_graph import route_entry

    assert route_entry({"tools": [{"name": "tavily"}]}) == "slash_dispatch"


def test_route_entry_routes_to_direct_response_without_tools():
    from retrieval_agent.graph.retrieval_graph import route_entry

    assert route_entry({"tools": []}) == "direct_response"
    assert route_entry({}) == "direct_response"


def test_should_continue_to_tools_on_tool_calls():
    from retrieval_agent.graph.retrieval_graph import should_continue

    msg = AIMessage(content="", tool_calls=[{"id": "1", "name": "x", "args": {}}])
    assert should_continue({"messages": [msg]}) == "tools"


def test_should_continue_to_finalize_on_final_answer():
    from retrieval_agent.graph.retrieval_graph import should_continue

    msg = AIMessage(content="Here is the answer.")
    assert should_continue({"messages": [msg]}) == "finalize"


def test_should_continue_finalizes_after_thinky_skill_504():
    """Pin the prod cliff: skill 504 + LLM picks another skill = 8 minutes
    of wall-clock burn (corr 5916a410-...). After one skill 504 in the
    current turn, the next agent batch MUST be short-circuited to finalize
    even if the LLM emitted fresh tool_calls for another skill."""
    from langchain_core.messages import HumanMessage, ToolMessage

    from retrieval_agent.graph.retrieval_graph import should_continue

    skill_504_payload = (
        '{"status": "failure", "skill": "powerpoint-deck", '
        '"error": {"code": "http_504", "message": "exceeded budget", "status_code": 504}}'
    )
    messages = [
        HumanMessage(content="/create-deck for the report"),
        AIMessage(
            content="",
            tool_calls=[{"id": "1", "name": "powerpoint-deck", "args": {"prompt": "..."}}],
        ),
        ToolMessage(content=skill_504_payload, name="powerpoint-deck", tool_call_id="1"),
        AIMessage(
            content="",
            tool_calls=[{"id": "2", "name": "html-presentation", "args": {"prompt": "..."}}],
        ),
    ]
    assert should_continue({"messages": messages}) == "finalize"


def test_should_continue_unaffected_by_skill_504_from_prior_turn():
    """A skill failure on a *previous* turn must not block fresh skill
    calls on the current turn — the resume window is per-turn, scoped by
    the last real HumanMessage."""
    from langchain_core.messages import HumanMessage, ToolMessage

    from retrieval_agent.graph.retrieval_graph import should_continue

    prior_504 = (
        '{"status": "failure", "skill": "powerpoint-deck", '
        '"error": {"code": "http_504", "status_code": 504}}'
    )
    messages = [
        HumanMessage(content="first request"),
        AIMessage(content="", tool_calls=[{"id": "1", "name": "powerpoint-deck", "args": {}}]),
        ToolMessage(content=prior_504, name="powerpoint-deck", tool_call_id="1"),
        AIMessage(content="Skill timed out, please narrow your brief."),
        HumanMessage(content="ok narrower brief: 5-slide deck on Q4"),
        AIMessage(content="", tool_calls=[{"id": "2", "name": "powerpoint-deck", "args": {}}]),
    ]
    # New turn, no recent 504 in scope → tools.
    assert should_continue({"messages": messages}) == "tools"


def test_graph_has_no_removed_nodes():
    """The compiled graph must not contain the permanently-removed nodes."""
    from retrieval_agent.graph.retrieval_graph import create_retrieval_graph

    graph = create_retrieval_graph()
    node_names = set(graph.nodes.keys()) if hasattr(graph, "nodes") else set()
    # ``verify`` and ``planner`` were deleted in Spec 017 and MUST NOT come back.
    assert "verify" not in node_names
    assert "planner" not in node_names


def test_graph_has_expected_lean_nodes():
    """Expected nodes under Spec 017 (post gate-restore):
    conversational_gate, agent, tools, reflect, direct_response, finalize."""
    from retrieval_agent.graph.retrieval_graph import create_retrieval_graph

    graph = create_retrieval_graph()
    node_names = set(graph.nodes.keys()) if hasattr(graph, "nodes") else set()
    expected = {
        "conversational_gate",
        "agent",
        "tools",
        "reflect",
        "direct_response",
        "finalize",
    }
    assert expected.issubset(node_names), f"Missing lean architecture nodes. Found: {node_names}"


# ---------------------------------------------------------------------------
# ``route_after_tools`` — terminal routing.
#
# ``request_clarification`` is the only terminal tool. After it fires the
# clarification card is on the FE, the turn is blocked on user input, and
# looping back through ``reflect -> agent`` would burn an LLM hop on an
# empty / duplicate prose turn.
# ---------------------------------------------------------------------------


class TestRouteAfterTools:
    """Branching behaviour of the conditional edge installed after ``tools``."""

    def test_finalizes_on_terminal_only_batch(self):
        from retrieval_agent.graph.retrieval_graph import route_after_tools

        msg = AIMessage(
            content="",
            tool_calls=[
                {
                    "id": "1",
                    "name": "request_clarification",
                    "args": {"question": "Which?", "options": ["A", "B"]},
                }
            ],
        )
        assert route_after_tools({"messages": [msg]}) == "finalize"

    def test_reflects_when_mixed_with_substantive_tool(self):
        """Mixed batch still reflects — losing retrieval data is worse than the hop."""
        from retrieval_agent.graph.retrieval_graph import route_after_tools

        msg = AIMessage(
            content="",
            tool_calls=[
                {"id": "1", "name": "perplexity_search", "args": {"query": "x"}},
                {
                    "id": "2",
                    "name": "request_clarification",
                    "args": {"question": "?", "options": ["A", "B"]},
                },
            ],
        )
        assert route_after_tools({"messages": [msg]}) == "reflect"

    def test_reflects_on_normal_tool_batch(self):
        from retrieval_agent.graph.retrieval_graph import route_after_tools

        msg = AIMessage(
            content="",
            tool_calls=[{"id": "1", "name": "graph_search", "args": {"q": "x"}}],
        )
        assert route_after_tools({"messages": [msg]}) == "reflect"

    def test_suggest_followups_is_not_terminal_anymore(self):
        """Legacy ``suggest_followups`` was removed in favour of the parallel
        finalize call. Its name must not route to finalize — it shouldn't
        show up at all, but if an old checkpoint replays with it, the
        graph must not short-circuit."""
        from retrieval_agent.graph.retrieval_graph import route_after_tools

        msg = AIMessage(
            content="",
            tool_calls=[
                {
                    "id": "1",
                    "name": "suggest_followups",
                    "args": {"suggestions": ["a?", "b?"]},
                }
            ],
        )
        assert route_after_tools({"messages": [msg]}) == "reflect"


class TestToolClassifications:
    """Contract tests on the infra.yaml tool-classification sets."""

    def test_analyze_and_plan_is_zero_cost(self):
        from retrieval_agent.core.config import get_graph_config

        assert "analyze_and_plan" in get_graph_config().zero_cost_tools

    def test_suggest_followups_not_in_zero_cost(self):
        """The legacy tool was removed; it must not reappear in the set."""
        from retrieval_agent.core.config import get_graph_config

        assert "suggest_followups" not in get_graph_config().zero_cost_tools

    def test_non_retrieval_superset_of_zero_cost(self):
        """Every iteration-exempt tool is also non-retrieval — anything
        that doesn't pay a round is by definition not external evidence."""
        from retrieval_agent.core.config import get_graph_config

        cfg = get_graph_config()
        assert set(cfg.zero_cost_tools).issubset(set(cfg.non_retrieval_tools))

    def test_request_clarification_is_non_retrieval(self):
        """Clarification returns a UI card, not evidence — must be filtered
        from finalize / judge / distillation."""
        from retrieval_agent.core.config import get_graph_config

        assert "request_clarification" in get_graph_config().non_retrieval_tools

    def test_request_clarification_is_not_zero_cost(self):
        """Clarification IS the turn's substantive act — it consumes a
        productive round even though its payload isn't evidence."""
        from retrieval_agent.core.config import get_graph_config

        assert "request_clarification" not in get_graph_config().zero_cost_tools
