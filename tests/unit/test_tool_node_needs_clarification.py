"""``needs_clarification`` plumbing through ``tool_node``.

The thinky-actions API returns ``status: needs_clarification`` (HTTP
200) when the patcher refuses with structured suggestions. The tool
wrapper serialises that into a JSON envelope; ``tool_node`` lifts the
clarification payload onto ``tool_output_metas`` so the FE can render
a clarification card directly. The agent does NOT need to call
``request_clarification`` as a follow-up — and if it tries, the
redundant-clarification guard refuses.
"""

from __future__ import annotations

import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from retrieval_agent.graph.nodes.tool_node import (
    _build_redundant_clarification_skip_message,
    _build_tool_output_metas,
    _extract_clarification,
    _identify_redundant_clarification_calls,
)


def _needs_clarification_envelope(
    skill: str = "powerpoint-deck",
    rationale: str = "Red isn't in the brand palette.",
) -> str:
    """JSON envelope thinky-actions returns when the patcher refuses
    with structured suggestions."""
    return json.dumps(
        {
            "status": "needs_clarification",
            "skill": skill,
            "action_run_id": "t1",
            "latency_ms": 5000,
            "source": "thinky-actions",
            "clarification": {
                "code": "low_confidence_patch",
                "rationale": rationale,
                "suggestions": [
                    {
                        "label": "Use Cream",
                        "restated_request": "Change supergraphic_colour to cream",
                        "expected_outcome": "Slide 1 becomes cream",
                    },
                    {
                        "label": "Use Charcoal",
                        "restated_request": "Change supergraphic_colour to charcoal",
                    },
                ],
            },
        }
    )


def _success_envelope() -> str:
    return json.dumps(
        {
            "status": "success",
            "skill": "powerpoint-deck",
            "action_run_id": "t1",
            "latency_ms": 5000,
            "source": "thinky-actions",
            "artifact": {
                "name": "deck.pptx",
                "url": "/api/thinky-artifacts/t1/deck.pptx",
                "plan_id": "p-abc",
                "plan_url": "/api/v1/skill-plans/p-abc",
            },
        }
    )


class TestExtractClarification:
    def test_extracts_from_needs_clarification_envelope(self) -> None:
        result = _extract_clarification(_needs_clarification_envelope())
        assert result is not None
        assert result["code"] == "low_confidence_patch"
        assert "brand palette" in result["rationale"]
        assert len(result["suggestions"]) == 2

    def test_returns_none_for_success_envelope(self) -> None:
        # Successful skill calls don't carry a clarification payload —
        # the FE doesn't need a clarification card on a download tile.
        assert _extract_clarification(_success_envelope()) is None

    def test_returns_none_for_failure_envelope(self) -> None:
        # Genuine failures (HTTP 422 path) keep the legacy error tile.
        envelope = json.dumps(
            {
                "status": "failure",
                "error": {"code": "plan_not_found", "message": "x"},
            }
        )
        assert _extract_clarification(envelope) is None

    def test_returns_none_for_malformed_input(self) -> None:
        assert _extract_clarification("") is None
        assert _extract_clarification("not json") is None
        assert _extract_clarification('{"status": null}') is None


class TestBuildToolOutputMetas:
    def test_needs_clarification_meta_carries_payload_with_status_override(
        self,
    ) -> None:
        # Status is ``needs_clarification`` (NOT error) so the FE
        # doesn't render a red error tile alongside the clarification
        # card. ``has_errors`` is False; ``error_detail`` is empty.
        pending_calls = [{"name": "powerpoint-deck", "id": "tc-1"}]
        result_messages = [
            ToolMessage(
                content=_needs_clarification_envelope(),
                tool_call_id="tc-1",
                name="powerpoint-deck",
            ),
        ]
        metas = _build_tool_output_metas(
            pending_calls=pending_calls,
            result_messages=result_messages,
            elapsed_ms=5000,
        )
        assert len(metas) == 1
        meta = metas[0]
        assert meta["status"] == "needs_clarification"
        assert meta["has_errors"] is False
        assert meta["error_detail"] == ""
        # Clarification payload threaded through verbatim.
        assert meta["clarification"] is not None
        assert meta["clarification"]["code"] == "low_confidence_patch"
        assert len(meta["clarification"]["suggestions"]) == 2

    def test_success_meta_has_no_clarification(self) -> None:
        pending_calls = [{"name": "powerpoint-deck", "id": "tc-2"}]
        result_messages = [
            ToolMessage(
                content=_success_envelope(),
                tool_call_id="tc-2",
                name="powerpoint-deck",
            ),
        ]
        metas = _build_tool_output_metas(
            pending_calls=pending_calls,
            result_messages=result_messages,
            elapsed_ms=5000,
        )
        # Status not ``needs_clarification`` (the override only fires
        # when a clarification payload is present); the artifact-only
        # envelope routes through the existing success/empty heuristic
        # — what matters here is the clarification field is None and
        # plan handles are still extracted.
        assert metas[0]["status"] != "needs_clarification"
        assert metas[0]["clarification"] is None
        # Plan handles still extracted on the success path.
        assert metas[0]["plan_id"] == "p-abc"


class TestRedundantClarificationGuard:
    def _build_messages_with_prior_clarification(self) -> list:
        return [
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "powerpoint-deck", "id": "tc-1", "args": {}},
                ],
            ),
            ToolMessage(
                content=_needs_clarification_envelope(),
                tool_call_id="tc-1",
                name="powerpoint-deck",
            ),
        ]

    def test_blocks_request_clarification_after_needs_clarification(self) -> None:
        # The agent's prompt instructs it not to call
        # request_clarification after a skill emitted
        # needs_clarification. If it does anyway (cached prompt, LLM
        # error), the redundant call would render a SECOND, conflicting
        # clarification card on the FE. The guard blocks it.
        messages = self._build_messages_with_prior_clarification()
        pending = [{"name": "request_clarification", "id": "tc-2", "args": {}}]
        blocked = _identify_redundant_clarification_calls(pending_calls=pending, messages=messages)
        assert len(blocked) == 1
        assert blocked[0]["name"] == "request_clarification"

    def test_allows_request_clarification_when_no_prior_clarification(self) -> None:
        # First-call clarification (e.g. ambiguous user query, no
        # skill involvement yet) is still legitimate.
        messages = []  # no prior tool round
        pending = [{"name": "request_clarification", "id": "tc-1", "args": {}}]
        blocked = _identify_redundant_clarification_calls(pending_calls=pending, messages=messages)
        assert blocked == []

    def test_allows_request_clarification_after_success(self) -> None:
        # Skill succeeded → no clarification card on screen → agent
        # is free to ask a clarifying question if needed.
        messages = [
            AIMessage(
                content="",
                tool_calls=[{"name": "powerpoint-deck", "id": "tc-1", "args": {}}],
            ),
            ToolMessage(
                content=_success_envelope(),
                tool_call_id="tc-1",
                name="powerpoint-deck",
            ),
        ]
        pending = [{"name": "request_clarification", "id": "tc-2", "args": {}}]
        blocked = _identify_redundant_clarification_calls(pending_calls=pending, messages=messages)
        assert blocked == []

    def test_does_not_block_other_tools_in_batch(self) -> None:
        # If the agent calls a non-clarification tool in the same
        # batch (e.g. retrieval search), that call passes through.
        messages = self._build_messages_with_prior_clarification()
        pending = [
            {"name": "request_clarification", "id": "tc-2", "args": {}},
            {"name": "emagine_vector_search", "id": "tc-3", "args": {}},
        ]
        blocked = _identify_redundant_clarification_calls(pending_calls=pending, messages=messages)
        # Only the redundant clarification is blocked; the search
        # tool is left to the normal execution path.
        assert [tc["name"] for tc in blocked] == ["request_clarification"]


class TestRedundantClarificationGuardEdgeCases:
    """Walks back through ``messages`` until a real ``HumanMessage`` —
    not just the most-recent ToolMessage. Closes two gaps:

    * Intervening tool calls (e.g. ``analyze_and_plan``) between the
      ``needs_clarification`` ToolMessage and the agent's
      ``request_clarification`` — guard must still fire.
    * A NEW user turn after a prior clarification — guard must NOT
      fire (the clarification belongs to the closed turn)."""

    def test_blocks_with_intervening_tool_in_same_turn(self) -> None:
        # Sequence within one user turn:
        #   HumanMessage → AIMessage(thinky) → ToolMessage(needs_clar)
        #     → AIMessage(analyze) → ToolMessage(analyze_output)
        #     → AIMessage(request_clarification) [pending]
        # The MOST RECENT ToolMessage is analyze_output, NOT the
        # clarification. The old guard would miss; the new guard
        # walks until HumanMessage and catches the clarification.
        messages = [
            HumanMessage(content="change slide 1 to red"),
            AIMessage(
                content="",
                tool_calls=[{"name": "powerpoint-deck", "id": "tc-1", "args": {}}],
            ),
            ToolMessage(
                content=_needs_clarification_envelope(),
                tool_call_id="tc-1",
                name="powerpoint-deck",
            ),
            AIMessage(
                content="",
                tool_calls=[{"name": "analyze_and_plan", "id": "tc-2", "args": {}}],
            ),
            ToolMessage(
                content="thinking about it",
                tool_call_id="tc-2",
                name="analyze_and_plan",
            ),
        ]
        pending = [{"name": "request_clarification", "id": "tc-3", "args": {}}]
        blocked = _identify_redundant_clarification_calls(pending_calls=pending, messages=messages)
        assert len(blocked) == 1

    def test_allows_after_new_user_turn_starts(self) -> None:
        # Prior turn had a clarification, but the user typed a NEW
        # unrelated message. The pending request_clarification belongs
        # to the new turn — guard must NOT block.
        messages = [
            HumanMessage(content="change slide 1 to red"),
            AIMessage(
                content="",
                tool_calls=[{"name": "powerpoint-deck", "id": "tc-1", "args": {}}],
            ),
            ToolMessage(
                content=_needs_clarification_envelope(),
                tool_call_id="tc-1",
                name="powerpoint-deck",
            ),
            # New user message — turn boundary.
            HumanMessage(content="what colors should I choose between?"),
        ]
        pending = [{"name": "request_clarification", "id": "tc-2", "args": {}}]
        blocked = _identify_redundant_clarification_calls(pending_calls=pending, messages=messages)
        assert blocked == []


class TestSkipMessage:
    def test_skip_message_carries_explanatory_payload(self) -> None:
        msg = _build_redundant_clarification_skip_message(
            {"name": "request_clarification", "id": "tc-7"}
        )
        assert isinstance(msg, ToolMessage)
        assert msg.tool_call_id == "tc-7"
        payload = json.loads(msg.content)
        assert payload["status"] == "skipped"
        assert "redundant" in payload["reason"]
        assert "clarification card" in payload["reason"]
