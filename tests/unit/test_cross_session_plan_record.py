"""Spec 024 T063 — cross-session plan record write/read.

LRA persists the latest skill plan per ``(thread_id, skill_id)`` so the
agent can pass ``prior_plan_id`` on iteration without re-fetching the
full plan from GCS. These tests pin the namespace shape, the
graceful-fallback semantics on store errors, and cross-skill /
cross-thread isolation.
"""

from __future__ import annotations

from typing import Any

import pytest

from retrieval_agent.graph.cross_session_memory import (
    SkillPlanRecord,
    _plan_namespace,
    get_latest_plan,
    record_plan,
)


class _InMemoryStore:
    """Minimal async store standing in for the LangGraph cross-session backend."""

    def __init__(self) -> None:
        self._data: dict[tuple, dict[str, Any]] = {}
        self.put_calls: list[tuple] = []
        self.get_calls: list[tuple] = []

    async def aput(self, namespace, key, value) -> None:
        self.put_calls.append((tuple(namespace), key, value))
        self._data[(tuple(namespace), key)] = value

    async def aget(self, namespace, key):
        self.get_calls.append((tuple(namespace), key))
        v = self._data.get((tuple(namespace), key))
        if v is None:
            return None
        return {"value": v}


class _FailingStore:
    """Store whose every call raises — exercises the graceful-degradation path."""

    async def aput(self, *args, **kwargs):
        raise RuntimeError("simulated store failure on put")

    async def aget(self, *args, **kwargs):
        raise RuntimeError("simulated store failure on get")


class TestPlanNamespace:
    def test_namespace_shape_is_thread_skill_keyed(self):
        ns = _plan_namespace("thread-abc", "powerpoint-deck")
        assert ns == ("plans", "thread-abc", "powerpoint-deck")

    def test_different_skills_get_independent_namespaces(self):
        ns1 = _plan_namespace("t1", "powerpoint-deck")
        ns2 = _plan_namespace("t1", "html-presentation")
        assert ns1 != ns2

    def test_different_threads_get_independent_namespaces(self):
        ns1 = _plan_namespace("t1", "powerpoint-deck")
        ns2 = _plan_namespace("t2", "powerpoint-deck")
        assert ns1 != ns2


@pytest.mark.asyncio
class TestRecordPlanRoundTrip:
    async def test_record_then_get_returns_record(self):
        store = _InMemoryStore()
        await record_plan(
            store,
            thread_id="t1",
            skill_id="powerpoint-deck",
            plan_id="plan-abc",
            summary={"title": "Q3", "summary_bullets": ["a", "b", "c", "d"]},
            schema_version="1.0.0",
            template_library_version="2026.04.0",
        )
        record = await get_latest_plan(store, thread_id="t1", skill_id="powerpoint-deck")
        assert record is not None
        assert record.latest_plan_id == "plan-abc"
        assert record.summary["title"] == "Q3"
        assert record.schema_version == "1.0.0"

    async def test_record_advances_on_subsequent_write(self):
        store = _InMemoryStore()
        await record_plan(
            store,
            thread_id="t1",
            skill_id="powerpoint-deck",
            plan_id="v1",
            summary={"title": "v1"},
        )
        await record_plan(
            store,
            thread_id="t1",
            skill_id="powerpoint-deck",
            plan_id="v2",
            summary={"title": "v2"},
        )
        record = await get_latest_plan(store, thread_id="t1", skill_id="powerpoint-deck")
        assert record is not None
        assert record.latest_plan_id == "v2"
        # Both calls hit aput — record_plan is fire-and-forget overwrite.
        assert len(store.put_calls) == 2


@pytest.mark.asyncio
class TestRecordPlanGracefulFallback:
    async def test_record_swallows_store_errors(self):
        # Should NOT raise — record_plan is best-effort. The artifact
        # response on the user's turn is independent of memory writes.
        await record_plan(
            _FailingStore(),
            thread_id="t1",
            skill_id="powerpoint-deck",
            plan_id="abc",
        )

    async def test_get_returns_none_on_store_error(self):
        record = await get_latest_plan(_FailingStore(), thread_id="t1", skill_id="powerpoint-deck")
        assert record is None

    async def test_record_skips_on_missing_inputs(self):
        store = _InMemoryStore()
        # Empty thread_id / skill_id / plan_id all skip silently.
        await record_plan(store, thread_id="", skill_id="x", plan_id="y")
        await record_plan(store, thread_id="x", skill_id="", plan_id="y")
        await record_plan(store, thread_id="x", skill_id="y", plan_id="")
        await record_plan(None, thread_id="x", skill_id="y", plan_id="z")
        assert store.put_calls == []

    async def test_get_returns_none_when_no_record(self):
        store = _InMemoryStore()
        record = await get_latest_plan(store, thread_id="t1", skill_id="powerpoint-deck")
        assert record is None


@pytest.mark.asyncio
class TestCrossSkillCrossThreadIsolation:
    async def test_cross_skill_isolation(self):
        store = _InMemoryStore()
        await record_plan(store, thread_id="t1", skill_id="powerpoint-deck", plan_id="deck-1")
        await record_plan(store, thread_id="t1", skill_id="html-presentation", plan_id="html-1")

        deck = await get_latest_plan(store, thread_id="t1", skill_id="powerpoint-deck")
        html = await get_latest_plan(store, thread_id="t1", skill_id="html-presentation")
        assert deck is not None
        assert deck.latest_plan_id == "deck-1"
        assert html is not None
        assert html.latest_plan_id == "html-1"

    async def test_cross_thread_isolation(self):
        store = _InMemoryStore()
        await record_plan(store, thread_id="t1", skill_id="powerpoint-deck", plan_id="t1-plan")
        await record_plan(store, thread_id="t2", skill_id="powerpoint-deck", plan_id="t2-plan")

        t1 = await get_latest_plan(store, thread_id="t1", skill_id="powerpoint-deck")
        t2 = await get_latest_plan(store, thread_id="t2", skill_id="powerpoint-deck")
        # Cross-thread fetch returns the OTHER thread's plan ONLY if the
        # caller passes that thread's id — confirming namespace scoping.
        assert t1 is not None
        assert t1.latest_plan_id == "t1-plan"
        assert t2 is not None
        assert t2.latest_plan_id == "t2-plan"


class TestSkillPlanRecord:
    def test_default_record_has_empty_plan_id(self):
        rec = SkillPlanRecord()
        assert rec.latest_plan_id == ""
        assert rec.summary == {}
