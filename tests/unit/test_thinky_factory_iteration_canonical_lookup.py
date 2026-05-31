"""Iteration canonical-plan-id lookup in the thinky-actions tool wrapper.

Production caught (correlation 58e75d6b) the agent transcribing a
plan_id with a one-character flip (``aeaa`` → ``eeaa``) when calling
the iteration tool. Thinky-actions 404'd; the agent then silently
fell back to fresh regeneration, discarding the user's prior content.

The fix:
  * Tool args expose ``iterate_on_prior: bool`` (NOT a UUID).
  * Wrapper resolves the canonical plan_id from cross-session memory.
  * If iteration intent + no prior plan → structured
    ``no_prior_plan_to_iterate`` refusal so the agent tells the user
    to type the slash command.

These tests pin the new contract end-to-end (factory `_execute`
closure, with the store mocked).
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from retrieval_agent.core.thinky_actions_models import (
    ActionResult,
    ArtifactResponse,
    SkillDescriptor,
)
from retrieval_agent.core.types import success
from retrieval_agent.tools.definitions.thinky.factory import build_skill_tool


def _skill(skill_id: str = "powerpoint-deck") -> SkillDescriptor:
    return SkillDescriptor(
        id=skill_id,
        display_name="Powerpoint Deck",
        short_description="Generate a deck.",
        slash_command="/create-deck",
        expected_latency_ms=15_000,
    )


def _success_action_result(plan_id: str = "p-canonical") -> ActionResult:
    return ActionResult(
        status="success",
        artifact=ArtifactResponse(
            name="out.pptx",
            path="/artifacts/t1/out.pptx",
            content_type="application/octet-stream",
            size_bytes=42,
            plan_id=plan_id,
            plan_summary={"title": "X", "slide_count": 5},
            plan_url=f"/api/v1/skill-plans/{plan_id}",
        ),
        latency_ms=1200,
        action_run_id="t1",
    )


class _FakeIterClient:
    """Stand-in client capturing both ``execute_lra`` and ``skills_edit``
    invocations so tests can assert which path fired and with what
    plan_id."""

    def __init__(self) -> None:
        self.execute_lra = AsyncMock(side_effect=self._record_execute)
        self.skills_edit = AsyncMock(side_effect=self._record_edit)
        self.last_execute_call: dict[str, Any] | None = None
        self.last_edit_call: dict[str, Any] | None = None

    async def _record_execute(self, **kwargs: Any) -> object:
        self.last_execute_call = dict(kwargs)
        return success(_success_action_result(plan_id="p-fresh"))

    async def _record_edit(self, **kwargs: Any) -> object:
        self.last_edit_call = dict(kwargs)
        return success(_success_action_result(plan_id="p-iterated"))


@pytest.fixture
def patch_get_latest_plan(monkeypatch):
    """Patch ``get_latest_plan`` so the wrapper sees a canonical plan
    record without a real LangGraph store. Returns a ``set_record``
    callable the test uses to install / clear the canonical id."""
    state = {"record": None}

    async def fake_get_latest_plan(store, *, thread_id, skill_id):
        return state["record"]

    monkeypatch.setattr(
        "retrieval_agent.graph.cross_session_memory.get_latest_plan",
        fake_get_latest_plan,
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.cross_session_memory.resolve_runtime_store",
        lambda config, injected: MagicMock(),
    )

    def set_record(plan_id: str | None) -> None:
        if plan_id is None:
            state["record"] = None
            return
        record = MagicMock()
        record.latest_plan_id = plan_id
        state["record"] = record

    return set_record


class TestIterationCanonicalLookup:
    """``iterate_on_prior=true`` always uses the canonical plan_id from
    cross-session memory — the LLM-passed value (if any) is ignored."""

    async def test_canonical_plan_id_used_when_iterate_on_prior_true(
        self, patch_get_latest_plan
    ) -> None:
        patch_get_latest_plan("p-canonical-aeaa")
        client = _FakeIterClient()
        tool, _ = build_skill_tool(
            skill=_skill(),
            client=client,  # type: ignore[arg-type]
            artifact_url_prefix="/api/thinky-artifacts",
        )

        raw = await tool.ainvoke(
            {"prompt": "change slide 2 title", "iterate_on_prior": True},
            config={"configurable": {"thread_id": "t1"}},
        )

        payload = json.loads(raw)
        assert payload["status"] == "success"
        # skills_edit was called with the canonical plan_id (NOT
        # whatever the LLM might have transcribed).
        assert client.last_edit_call is not None
        assert client.last_edit_call["prior_plan_id"] == "p-canonical-aeaa"
        # execute_lra was NOT called (iteration path, not fresh).
        assert client.last_execute_call is None

    async def test_legacy_prior_plan_id_arg_treated_as_iteration_intent(
        self, patch_get_latest_plan
    ) -> None:
        # Older agent builds (or cached prompts) may still emit
        # ``prior_plan_id``. The wrapper IGNORES the value but treats
        # the field's presence as "iterate_on_prior=true".
        patch_get_latest_plan("p-canonical-aeaa")
        client = _FakeIterClient()
        tool, _ = build_skill_tool(
            skill=_skill(),
            client=client,  # type: ignore[arg-type]
            artifact_url_prefix="/api/thinky-artifacts",
        )

        # LLM passed a TYPO'd UUID — must NOT propagate to the call.
        raw = await tool.ainvoke(
            {
                "prompt": "change slide 2 title",
                "prior_plan_id": "p-canonical-eeaa",  # typo!
            },
            config={"configurable": {"thread_id": "t1"}},
        )

        payload = json.loads(raw)
        assert payload["status"] == "success"
        assert client.last_edit_call is not None
        # Canonical wins; LLM's typo silently corrected.
        assert client.last_edit_call["prior_plan_id"] == "p-canonical-aeaa"
        assert "p-canonical-eeaa" not in str(client.last_edit_call)

    async def test_no_prior_plan_returns_structured_refusal(self, patch_get_latest_plan) -> None:
        # User asks to iterate but cross-session memory has nothing —
        # don't silently regenerate (production lost user content
        # that way). Return a refusal envelope so the agent tells the
        # user to type the slash command.
        patch_get_latest_plan(None)
        client = _FakeIterClient()
        tool, _ = build_skill_tool(
            skill=_skill(),
            client=client,  # type: ignore[arg-type]
            artifact_url_prefix="/api/thinky-artifacts",
        )

        raw = await tool.ainvoke(
            {"prompt": "change slide 2 title", "iterate_on_prior": True},
            config={"configurable": {"thread_id": "t1"}},
        )

        payload = json.loads(raw)
        assert payload["status"] == "failure"
        assert payload["error"]["code"] == "no_prior_plan_to_iterate"
        # No upstream call fired.
        assert client.last_edit_call is None
        assert client.last_execute_call is None

    async def test_iterate_on_prior_false_uses_fresh_dispatch(
        self, patch_get_latest_plan, monkeypatch
    ) -> None:
        # Even when a canonical plan exists, ``iterate_on_prior=false``
        # routes to /execute_lra (fresh generation). This is the
        # "user typed slash command for a NEW topic" path. The
        # structural invariant requires ``was_skill_dispatch`` for
        # fresh dispatch — simulate the slash turn.
        monkeypatch.setattr(
            "retrieval_agent.tools.definitions.thinky.factory.get_was_skill_dispatch",
            lambda: True,
        )
        patch_get_latest_plan("p-old-deck")
        client = _FakeIterClient()
        tool, _ = build_skill_tool(
            skill=_skill(),
            client=client,  # type: ignore[arg-type]
            artifact_url_prefix="/api/thinky-artifacts",
        )

        raw = await tool.ainvoke(
            {"prompt": "make a brand new deck about Q4", "iterate_on_prior": False},
            config={"configurable": {"thread_id": "t1"}},
        )

        payload = json.loads(raw)
        assert payload["status"] == "success"
        assert client.last_execute_call is not None
        assert client.last_edit_call is None

    async def test_omitted_iterate_flag_uses_fresh_dispatch(
        self, patch_get_latest_plan, monkeypatch
    ) -> None:
        # ``iterate_on_prior`` not passed at all → fresh dispatch (when
        # the turn carried a slash; otherwise refused — see
        # ``test_fresh_dispatch_refused_on_non_slash_turn``).
        monkeypatch.setattr(
            "retrieval_agent.tools.definitions.thinky.factory.get_was_skill_dispatch",
            lambda: True,
        )
        patch_get_latest_plan("p-old-deck")
        client = _FakeIterClient()
        tool, _ = build_skill_tool(
            skill=_skill(),
            client=client,  # type: ignore[arg-type]
            artifact_url_prefix="/api/thinky-artifacts",
        )

        raw = await tool.ainvoke(
            {"prompt": "make a deck"},
            config={"configurable": {"thread_id": "t1"}},
        )

        payload = json.loads(raw)
        assert payload["status"] == "success"
        assert client.last_execute_call is not None
        assert client.last_edit_call is None

    async def test_iterate_with_empty_prompt_returns_missing_change_request(
        self, patch_get_latest_plan
    ) -> None:
        # Iteration without a change description has nothing to do.
        patch_get_latest_plan("p-canonical")
        client = _FakeIterClient()
        tool, _ = build_skill_tool(
            skill=_skill(),
            client=client,  # type: ignore[arg-type]
            artifact_url_prefix="/api/thinky-artifacts",
        )

        raw = await tool.ainvoke(
            {"prompt": "  ", "iterate_on_prior": True},
            config={"configurable": {"thread_id": "t1"}},
        )

        payload = json.loads(raw)
        assert payload["status"] == "failure"
        assert payload["error"]["code"] == "missing_change_request"
        # Wrapper short-circuits before any upstream call.
        assert client.last_edit_call is None
        assert client.last_execute_call is None

    async def test_fresh_dispatch_refused_on_non_slash_turn(
        self, patch_get_latest_plan, monkeypatch
    ) -> None:
        # Structural invariant — when the user did NOT type a slash
        # this turn AND the LLM didn't set ``iterate_on_prior=true``,
        # the wrapper refuses with ``skill_requires_slash``. Closes
        # the silent-regeneration hole observed in production
        # (correlation 58e75d6b — iteration 404'd, agent fell back
        # to fresh dispatch, lost user content).
        monkeypatch.setattr(
            "retrieval_agent.tools.definitions.thinky.factory.get_was_skill_dispatch",
            lambda: False,
        )
        patch_get_latest_plan("p-old-deck")
        client = _FakeIterClient()
        tool, _ = build_skill_tool(
            skill=_skill(),
            client=client,  # type: ignore[arg-type]
            artifact_url_prefix="/api/thinky-artifacts",
        )

        raw = await tool.ainvoke(
            {"prompt": "make a deck about Q3"},  # no iterate_on_prior, no slash
            config={"configurable": {"thread_id": "t1"}},
        )

        payload = json.loads(raw)
        assert payload["status"] == "failure"
        assert payload["error"]["code"] == "skill_requires_slash"
        # No upstream call — refusal is the entire response.
        assert client.last_execute_call is None
        assert client.last_edit_call is None
