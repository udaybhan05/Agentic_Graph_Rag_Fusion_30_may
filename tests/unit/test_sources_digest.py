"""Unit tests for 018 §5.6 — sources-fingerprint-aware reflect.

Covers two contracts that span ``tool_node`` (digest production) and
``reflect`` (digest consumption):

1. ``_sources_digest`` is deterministic, order-independent, and stable
   when the same sources come back twice. Empty-in → empty-out.
2. ``_build_tool_output_metas`` surfaces the digest on ``ToolOutputMeta``
   (so ``finalize`` and ``reflect`` downstream see the same value that
   ``tool_node`` computed).
3. ``reflect_node`` flags the second run of the same tool+digest pair
   by:
     - setting ``retrieval.repeated_tools`` / ``retrieval.repeated_tool_names``
       on the checkpoint message,
     - calling ``add_node_attributes`` with ``reflect.repeated_tool_count``
       and ``reflect.repeated_tools`` populated.

These tests don't exercise OpenInference / Phoenix — they just assert
the deterministic state transitions that Tier-2's replay audit can't
prove on a single run.
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from retrieval_agent.graph.nodes.reflect import CHECKPOINT_MSG_NAME, reflect_node
from retrieval_agent.graph.nodes.tool_node import (
    _build_tool_output_metas,
    _sources_digest,
)


class TestSourcesDigest:
    """Pure-function tests for :func:`_sources_digest`."""

    def test_empty_list_returns_empty_string(self) -> None:
        assert _sources_digest([]) == ""

    def test_all_empty_strings_return_empty_string(self) -> None:
        """``_extract_quality_from_content`` strips ids before appending,
        so ``_sources_digest`` itself only has to guard against the
        fully-empty case. Whitespace-only ids are not expected to reach
        this helper in production, but the filter (``if s``) skips empty
        strings unconditionally.
        """
        assert _sources_digest(["", "", ""]) == ""

    def test_stable_for_same_sources(self) -> None:
        ids = ["chunk-a", "chunk-b", "chunk-c"]
        first = _sources_digest(ids)
        second = _sources_digest(ids)
        assert first == second
        assert len(first) == 12

    def test_order_independent(self) -> None:
        """Same sources, different order → same digest (closes 018 §5.6).

        Reflect uses the digest to detect 'identical re-run'; a re-rank
        of the same hits should therefore match, not look different.
        """
        forward = _sources_digest(["a", "b", "c"])
        reverse = _sources_digest(["c", "b", "a"])
        assert forward == reverse

    def test_duplicates_are_collapsed(self) -> None:
        """Repeated ids in the same result shouldn't change the digest.

        Important because tools sometimes return the same chunk under
        slightly different metadata keys and the dedupe happens inside
        ``_sources_digest``.
        """
        deduped = _sources_digest(["a", "b"])
        with_dupes = _sources_digest(["a", "a", "b", "b", "b"])
        assert deduped == with_dupes

    def test_different_sources_differ(self) -> None:
        left = _sources_digest(["chunk-a", "chunk-b"])
        right = _sources_digest(["chunk-a", "chunk-c"])
        assert left != right


class TestBuildToolOutputMetasDigest:
    """`_build_tool_output_metas` surfaces the digest on its outputs."""

    @staticmethod
    def _call(tool_name: str, query: str = "java rates") -> dict:
        return {
            "id": "tc_1",
            "name": tool_name,
            "args": {"query": query},
        }

    @staticmethod
    def _tool_message(tool_name: str, content: str) -> ToolMessage:
        return ToolMessage(content=content, name=tool_name, tool_call_id="tc_1")

    def test_digest_populated_for_json_results_with_chunk_ids(self) -> None:
        """JSON payload with ``chunk_id`` → non-empty digest.

        This is the contract ``reflect`` relies on to detect re-runs.
        """
        content = (
            '{"results": ['
            '{"chunk_id": "c1", "text": "a", "score": 0.8},'
            '{"chunk_id": "c2", "text": "b", "score": 0.6}'
            "]}"
        )
        metas = _build_tool_output_metas(
            pending_calls=[self._call("emagine_vector_search")],
            result_messages=[self._tool_message("emagine_vector_search", content)],
            elapsed_ms=42,
        )
        assert len(metas) == 1
        assert metas[0]["sources_digest"] != ""
        assert len(metas[0]["sources_digest"]) == 12
        assert metas[0]["query"] == "java rates"

    def test_digest_empty_for_opaque_payloads(self) -> None:
        """Graph / SQL tools return scalar payloads without chunk ids.

        They therefore don't populate the digest — this is the 020
        'digest empty on this batch' observation we validated end-to-end.
        """
        content = '{"count": 42}'
        metas = _build_tool_output_metas(
            pending_calls=[self._call("emagine_graph_search")],
            result_messages=[self._tool_message("emagine_graph_search", content)],
            elapsed_ms=10,
        )
        assert len(metas) == 1
        assert metas[0]["sources_digest"] == ""

    def test_digest_matches_across_two_calls_with_same_sources(self) -> None:
        content = '{"results": [{"chunk_id": "c1"}, {"chunk_id": "c2"}]}'
        metas_a = _build_tool_output_metas(
            pending_calls=[self._call("emagine_vector_search", "first query")],
            result_messages=[self._tool_message("emagine_vector_search", content)],
            elapsed_ms=10,
        )
        metas_b = _build_tool_output_metas(
            pending_calls=[self._call("emagine_vector_search", "second query")],
            result_messages=[self._tool_message("emagine_vector_search", content)],
            elapsed_ms=15,
        )
        assert metas_a[0]["sources_digest"] == metas_b[0]["sources_digest"] != ""


@pytest.fixture
def _suppress_reflect_env(monkeypatch):
    """Freeze the round budget + zero-cost set so reflect is deterministic."""
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.reflect._get_zero_cost_tools",
        lambda: set(),
    )
    monkeypatch.setattr(
        "retrieval_agent.graph.nodes.reflect._get_max_rounds",
        lambda: 5,
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("_suppress_reflect_env")
class TestReflectRepeatedTools:
    """Reflect flags a repeated tool+digest pair on the current turn."""

    @staticmethod
    def _digest_meta(
        tool_id: str,
        digest: str,
        query: str = "java rates",
    ) -> dict:
        return {
            "tool_id": tool_id,
            "status": "success",
            "result_count": 2,
            "is_empty": False,
            "has_errors": False,
            "latency_ms": 42,
            "max_relevance_score": 0.75,
            "error_detail": "",
            "fallback_tools": [],
            "query": query,
            "sources_digest": digest,
        }

    async def test_repeated_digest_surfaces_in_checkpoint_and_attributes(
        self,
        monkeypatch,
    ) -> None:
        """A prior meta with the same ``sources_digest`` on the same tool
        id is classified as repeated — the checkpoint body calls it out
        and the span attributes include the tool name.
        """
        digest = "abc123abc123"

        captured_attrs: dict[str, object] = {}

        def _capture(_node, *, span=None, **attrs):
            captured_attrs.update(attrs)

        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.reflect.add_node_attributes",
            _capture,
        )

        prior = self._digest_meta("emagine_vector_search", digest, "java rate NL")
        latest = self._digest_meta(
            "emagine_vector_search",
            digest,
            "java rates netherlands",
        )

        state = {
            "messages": [
                HumanMessage(content="java rate"),
                AIMessage(
                    content="Calling tools",
                    tool_calls=[
                        {
                            "id": "tc_0",
                            "name": "emagine_vector_search",
                            "args": {"query": "java rates netherlands"},
                        },
                    ],
                ),
                ToolMessage(
                    content='{"results": [{"chunk_id": "c1"}, {"chunk_id": "c2"}]}',
                    name="emagine_vector_search",
                    tool_call_id="tc_0",
                ),
            ],
            "tool_output_metas": [prior, latest],
            "tool_rounds": 1,
        }

        result = await reflect_node(state)

        checkpoint = result["messages"][0]
        assert checkpoint.name == CHECKPOINT_MSG_NAME

        body = checkpoint.content
        assert "already returned the same sources" in body
        assert f"sources_digest={digest}" in body
        assert "java rate NL" in body

        assert captured_attrs.get("reflect.repeated_tool_count") == 1
        assert captured_attrs.get("reflect.repeated_tools") == "emagine_vector_search"

    async def test_different_digests_do_not_flag_repeat(self, monkeypatch) -> None:
        """Same tool, different digests → no repeat signal. This is the
        020 replay-05/replay-06 shape (two rounds, different hits each
        time) and it must stay as ``repeated_tool_count=0``.
        """
        captured_attrs: dict[str, object] = {}

        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.reflect.add_node_attributes",
            lambda _n, *, span=None, **attrs: captured_attrs.update(attrs),
        )

        prior = self._digest_meta("emagine_vector_search", "aaaaaaaaaaaa")
        latest = self._digest_meta("emagine_vector_search", "bbbbbbbbbbbb")

        state = {
            "messages": [
                HumanMessage(content="java rate"),
                AIMessage(
                    content="Calling tools",
                    tool_calls=[
                        {
                            "id": "tc_0",
                            "name": "emagine_vector_search",
                            "args": {"query": "java rates netherlands"},
                        },
                    ],
                ),
                ToolMessage(
                    content='{"results": [{"chunk_id": "x1"}]}',
                    name="emagine_vector_search",
                    tool_call_id="tc_0",
                ),
            ],
            "tool_output_metas": [prior, latest],
            "tool_rounds": 1,
        }

        result = await reflect_node(state)
        body = result["messages"][0].content

        assert "already returned the same sources" not in body
        assert captured_attrs.get("reflect.repeated_tool_count") == 0
        assert captured_attrs.get("reflect.repeated_tools") == ""

    async def test_empty_digest_is_never_flagged_as_repeat(
        self,
        monkeypatch,
    ) -> None:
        """Two tool calls with ``sources_digest=""`` (graph / SQL tools)
        must NOT be flagged as repeats, otherwise every structured tool
        would look like a redundant retry.
        """
        captured_attrs: dict[str, object] = {}

        monkeypatch.setattr(
            "retrieval_agent.graph.nodes.reflect.add_node_attributes",
            lambda _n, *, span=None, **attrs: captured_attrs.update(attrs),
        )

        prior = self._digest_meta("emagine_graph_search", "")
        latest = self._digest_meta("emagine_graph_search", "")

        state = {
            "messages": [
                HumanMessage(content="list roles"),
                AIMessage(
                    content="Calling tools",
                    tool_calls=[
                        {
                            "id": "tc_0",
                            "name": "emagine_graph_search",
                            "args": {"cypher": "MATCH (e:Employee) RETURN count(e)"},
                        },
                    ],
                ),
                ToolMessage(
                    content='{"count": 42}',
                    name="emagine_graph_search",
                    tool_call_id="tc_0",
                ),
            ],
            "tool_output_metas": [prior, latest],
            "tool_rounds": 1,
        }

        result = await reflect_node(state)
        body = result["messages"][0].content

        assert "already returned the same sources" not in body
        assert captured_attrs.get("reflect.repeated_tool_count") == 0
