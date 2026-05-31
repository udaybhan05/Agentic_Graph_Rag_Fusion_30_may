"""Spec 024 T064 — tool_node forwards plan handles in tool_output_metas.

Thinky-Actions skills running on the planner+renderer path emit
``plan_id`` / ``plan_summary`` / ``plan_url`` on the artifact object.
``_extract_plan_handles`` lifts those onto the ToolOutputMeta so:

* the FE renders the inline plan summary (via AG-UI tool-call meta)
* finalize records the plan_id to cross-session memory (T073)
* the next turn's agent reads it via ``get_latest_plan`` to set
  ``prior_plan_id`` on iteration

Backward compat is the safety invariant: legacy ``mode: llm_loop``
skills, non-skill tools (graph search, vector search, etc.), and
opaque payloads must NOT crash and must leave the new fields empty.
"""

from __future__ import annotations

import json

from langchain_core.messages import ToolMessage

from retrieval_agent.graph.nodes.tool_node import (
    _build_tool_output_metas,
    _extract_plan_handles,
)


def _planner_renderer_payload(
    plan_id: str = "plan-abc",
    *,
    title: str = "Q3 Sales Review",
) -> str:
    """JSON envelope a thinky-actions skill emits on the planner+renderer path."""
    return json.dumps(
        {
            "status": "success",
            "skill": "powerpoint-deck",
            "artifact": {
                "primary_name": "deck.pptx",
                "primary_url": "/artifacts/abc/deck.pptx",
                "plan_id": plan_id,
                "plan_summary": {
                    "title": title,
                    "slide_count": 10,
                    "section_count": None,
                    "summary_bullets": ["a", "b", "c", "d"],
                },
                "plan_url": f"/api/v1/skill-plans/{plan_id}",
            },
        }
    )


def _legacy_payload() -> str:
    """JSON envelope a ``mode: llm_loop`` skill emits — no plan fields."""
    return json.dumps(
        {
            "status": "success",
            "skill": "html-presentation",
            "artifact": {
                "primary_name": "report.html",
                "primary_url": "/artifacts/xyz/report.html",
            },
        }
    )


def _tool_call(name: str) -> dict:
    return {"name": name, "id": "call_1", "args": {}}


def _tool_message(name: str, content: str) -> ToolMessage:
    return ToolMessage(name=name, content=content, tool_call_id="call_1")


class TestExtractPlanHandles:
    def test_planner_renderer_payload_extracts_handles(self):
        result = _extract_plan_handles(_planner_renderer_payload(plan_id="pid42"))
        assert result is not None
        plan_id, summary, url = result
        assert plan_id == "pid42"
        assert summary == {
            "title": "Q3 Sales Review",
            "slide_count": 10,
            "section_count": None,
            "summary_bullets": ["a", "b", "c", "d"],
        }
        assert url == "/api/v1/skill-plans/pid42"

    def test_legacy_payload_returns_none(self):
        assert _extract_plan_handles(_legacy_payload()) is None

    def test_non_json_returns_none(self):
        assert _extract_plan_handles("plain text response") is None

    def test_empty_string_returns_none(self):
        assert _extract_plan_handles("") is None

    def test_array_top_level_returns_none(self):
        assert _extract_plan_handles(json.dumps([{"plan_id": "x"}])) is None

    def test_artifact_without_plan_fields_returns_none(self):
        payload = json.dumps({"status": "success", "artifact": {"primary_name": "x"}})
        assert _extract_plan_handles(payload) is None

    def test_partial_plan_fields_still_returned(self):
        # Only plan_id present (no summary/url) — still surface what we have.
        payload = json.dumps({"status": "success", "artifact": {"plan_id": "pid"}})
        result = _extract_plan_handles(payload)
        assert result is not None
        assert result[0] == "pid"
        assert result[1] is None
        assert result[2] == ""

    def test_summary_must_be_dict(self):
        # If plan_summary is not a dict, drop it (don't propagate junk).
        payload = json.dumps(
            {"status": "success", "artifact": {"plan_id": "pid", "plan_summary": "not-a-dict"}}
        )
        result = _extract_plan_handles(payload)
        assert result is not None
        assert result[1] is None


class TestBuildToolOutputMetas:
    def test_planner_renderer_meta_carries_plan_handles(self):
        metas = _build_tool_output_metas(
            pending_calls=[_tool_call("powerpoint-deck")],
            result_messages=[_tool_message("powerpoint-deck", _planner_renderer_payload())],
            elapsed_ms=1234,
        )
        assert len(metas) == 1
        meta = metas[0]
        assert meta["tool_id"] == "powerpoint-deck"
        assert meta["plan_id"] == "plan-abc"
        assert meta["plan_summary"]["title"] == "Q3 Sales Review"
        assert meta["plan_url"] == "/api/v1/skill-plans/plan-abc"

    def test_legacy_skill_meta_has_empty_plan_fields(self):
        """Backward compat: a ``mode: llm_loop`` skill response leaves
        the new fields empty/None so downstream logic that checks
        ``meta.get('plan_id')`` correctly skips legacy turns.
        """
        metas = _build_tool_output_metas(
            pending_calls=[_tool_call("html-presentation")],
            result_messages=[_tool_message("html-presentation", _legacy_payload())],
            elapsed_ms=1000,
        )
        assert len(metas) == 1
        meta = metas[0]
        assert meta["plan_id"] == ""
        assert meta["plan_summary"] is None
        assert meta["plan_url"] == ""

    def test_non_skill_tool_meta_has_empty_plan_fields(self):
        """Graph / vector / SQL search tools never carry plan handles —
        their JSON shape is ``[{...rows}]`` or ``{"results":[...]}``.
        """
        graph_payload = json.dumps([{"id": "n1", "name": "Foo"}])
        metas = _build_tool_output_metas(
            pending_calls=[_tool_call("emagine_graph_search")],
            result_messages=[_tool_message("emagine_graph_search", graph_payload)],
            elapsed_ms=500,
        )
        assert metas[0]["plan_id"] == ""
        assert metas[0]["plan_summary"] is None

    def test_missing_tool_message_leaves_plan_fields_empty(self):
        """If no ToolMessage came back for a pending tool call, has_errors
        flips to True; plan fields stay empty (no payload to parse)."""
        metas = _build_tool_output_metas(
            pending_calls=[_tool_call("powerpoint-deck")],
            result_messages=[],
            elapsed_ms=500,
        )
        assert metas[0]["has_errors"] is True
        assert metas[0]["plan_id"] == ""

    def test_first_plan_id_wins_on_multi_message_batch(self):
        """If a tool emits multiple ToolMessages, the FIRST plan_id wins —
        deterministic, doesn't depend on dict iteration order."""
        msg1 = _tool_message("powerpoint-deck", _planner_renderer_payload(plan_id="first"))
        msg2 = _tool_message("powerpoint-deck", _planner_renderer_payload(plan_id="second"))
        metas = _build_tool_output_metas(
            pending_calls=[_tool_call("powerpoint-deck")],
            result_messages=[msg1, msg2],
            elapsed_ms=500,
        )
        assert metas[0]["plan_id"] == "first"
