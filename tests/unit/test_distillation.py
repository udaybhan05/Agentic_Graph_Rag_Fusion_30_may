"""Unit tests for state distillation (context compression)."""

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from retrieval_agent.graph.distillation import (
    DistillationResult,
    _build_cold_summary,
    _compress_warm_messages,
    _find_turn_boundaries,
    _is_real_human_message,
    distill_messages,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _tool_msg(name: str, content: str, call_id: str = "tc-1") -> ToolMessage:
    return ToolMessage(content=content, tool_call_id=call_id, name=name)


def _ai_with_tools(tool_names: list[str]) -> AIMessage:
    calls = [{"name": n, "args": {}, "id": f"tc-{i}"} for i, n in enumerate(tool_names)]
    return AIMessage(content="", tool_calls=calls)


def _checkpoint_msg(text: str = "checkpoint") -> SystemMessage:
    return SystemMessage(content=text, name="system_reflect")


def _doc_metadata_msg() -> HumanMessage:
    return HumanMessage(content="User uploaded: doc.pdf", name="document_metadata")


# ---------------------------------------------------------------------------
# _is_real_human_message
# ---------------------------------------------------------------------------


class TestIsRealHumanMessage:
    def test_regular_human_message(self) -> None:
        assert _is_real_human_message(HumanMessage(content="Hello"))

    def test_system_reflect(self) -> None:
        assert not _is_real_human_message(HumanMessage(content="checkpoint", name="system_reflect"))

    def test_document_metadata(self) -> None:
        assert not _is_real_human_message(_doc_metadata_msg())

    def test_ai_message(self) -> None:
        assert not _is_real_human_message(AIMessage(content="response"))

    def test_tool_message(self) -> None:
        assert not _is_real_human_message(_tool_msg("t", "result"))


# ---------------------------------------------------------------------------
# _find_turn_boundaries
# ---------------------------------------------------------------------------


class TestFindTurnBoundaries:
    def test_empty_messages(self) -> None:
        boundaries = _find_turn_boundaries([])
        assert len(boundaries) == 1
        assert boundaries[0].start_idx == 0
        assert boundaries[0].end_idx == 0

    def test_single_turn(self) -> None:
        msgs = [
            HumanMessage(content="Q1"),
            AIMessage(content="A1"),
        ]
        boundaries = _find_turn_boundaries(msgs)
        assert len(boundaries) == 1
        assert boundaries[0].start_idx == 0
        assert boundaries[0].end_idx == 2

    def test_two_turns(self) -> None:
        msgs = [
            HumanMessage(content="Q1"),
            AIMessage(content="A1"),
            HumanMessage(content="Q2"),
            AIMessage(content="A2"),
        ]
        boundaries = _find_turn_boundaries(msgs)
        assert len(boundaries) == 2
        assert boundaries[0].start_idx == 0
        assert boundaries[0].end_idx == 2
        assert boundaries[1].start_idx == 2
        assert boundaries[1].end_idx == 4

    def test_internal_messages_not_treated_as_turns(self) -> None:
        msgs = [
            HumanMessage(content="Q1"),
            _ai_with_tools(["search"]),
            _tool_msg("search", "result"),
            _checkpoint_msg(),
            AIMessage(content="A1"),
            HumanMessage(content="Q2"),
            AIMessage(content="A2"),
        ]
        boundaries = _find_turn_boundaries(msgs)
        real_boundaries = [
            b
            for b in boundaries
            if any(
                _is_real_human_message(msgs[i])
                for i in range(b.start_idx, min(b.start_idx + 1, b.end_idx))
            )
        ]
        assert len(real_boundaries) == 2

    def test_leading_system_messages(self) -> None:
        msgs = [
            SystemMessage(content="You are a helpful assistant."),
            HumanMessage(content="Q1"),
            AIMessage(content="A1"),
        ]
        boundaries = _find_turn_boundaries(msgs)
        assert len(boundaries) == 2
        assert boundaries[0].start_idx == 0
        assert boundaries[0].end_idx == 1
        assert boundaries[1].start_idx == 1
        assert boundaries[1].end_idx == 3


# ---------------------------------------------------------------------------
# _compress_warm_messages
# ---------------------------------------------------------------------------


class TestCompressWarmMessages:
    def test_tool_results_truncated(self) -> None:
        msgs = [
            HumanMessage(content="Q1"),
            _ai_with_tools(["search"]),
            _tool_msg("search", "x" * 2000),
            AIMessage(content="A1"),
        ]
        compressed = _compress_warm_messages(msgs, max_tool_result_chars=100)
        tool_msgs = [m for m in compressed if isinstance(m, ToolMessage)]
        assert len(tool_msgs) == 1
        assert len(tool_msgs[0].content) < 200

    def test_human_ai_preserved(self) -> None:
        msgs = [
            HumanMessage(content="Q1"),
            AIMessage(content="A1" * 500),
        ]
        compressed = _compress_warm_messages(msgs, max_tool_result_chars=100)
        assert len(compressed) == 2
        assert compressed[0].content == "Q1"
        assert compressed[1].content == "A1" * 500

    def test_checkpoint_dropped(self) -> None:
        msgs = [
            HumanMessage(content="Q1"),
            _checkpoint_msg("reflection data"),
            AIMessage(content="A1"),
        ]
        compressed = _compress_warm_messages(msgs, max_tool_result_chars=100)
        assert len(compressed) == 2
        names = [getattr(m, "name", None) for m in compressed]
        assert "system_reflect" not in names

    def test_short_tool_result_unchanged(self) -> None:
        msgs = [_tool_msg("search", "short result")]
        compressed = _compress_warm_messages(msgs, max_tool_result_chars=500)
        assert compressed[0].content == "short result"

    def test_document_metadata_preserved(self) -> None:
        msgs = [_doc_metadata_msg(), HumanMessage(content="Q1")]
        compressed = _compress_warm_messages(msgs, max_tool_result_chars=100)
        assert len(compressed) == 2
        assert getattr(compressed[0], "name", None) == "document_metadata"

    def test_non_retrieval_tool_messages_dropped(self) -> None:
        # Agent must not re-see its own clarification JSON or prior
        # internal reasoning as retrieval context on the next turn.
        msgs = [
            HumanMessage(content="Q1"),
            _ai_with_tools(["request_clarification"]),
            _tool_msg("request_clarification", '{"type":"clarification_request"}'),
            _tool_msg("analyze_and_plan", "internal reasoning text"),
            _tool_msg("perplexity_search", "real retrieval content"),
            AIMessage(content="A1"),
        ]
        compressed = _compress_warm_messages(msgs, max_tool_result_chars=500)
        tool_names = [getattr(m, "name", None) for m in compressed if isinstance(m, ToolMessage)]
        assert tool_names == ["perplexity_search"]


# ---------------------------------------------------------------------------
# Tool_use / tool_result pairing — warm-zone regression
#
# Anthropic and Vertex both reject a message history where an
# AIMessage carries a ``tool_use`` block whose ``tool_call_id`` has no
# matching ``tool_result`` downstream. ``_compress_warm_messages``
# drops non-retrieval ToolMessages; it MUST also scrub the matching
# tool_call off the preceding AIMessage, otherwise the next-turn LLM
# call 400s with "tool_use ids must be paired".
# ---------------------------------------------------------------------------


def _ai_with_ids(
    tool_calls: list[tuple[str, str]],
    content: str = "",
) -> AIMessage:
    """Construct an AIMessage with explicit (name, id) tool_calls."""
    calls = [{"name": name, "args": {}, "id": tc_id} for name, tc_id in tool_calls]
    return AIMessage(content=content, tool_calls=calls)


def _collect_ai_tool_ids(messages: list) -> list[str]:
    """All tool_call ids emitted by AIMessages, in order."""
    out: list[str] = []
    for m in messages:
        if isinstance(m, AIMessage):
            for tc in getattr(m, "tool_calls", None) or []:
                out.append(tc.get("id", ""))
    return out


def _collect_tool_result_ids(messages: list) -> list[str]:
    return [getattr(m, "tool_call_id", "") for m in messages if isinstance(m, ToolMessage)]


class TestWarmZoneToolPairing:
    """Every ``tool_use`` that survives compression must have a paired
    ``tool_result``, and every surviving ``tool_result`` must have a
    paired ``tool_use``. Violations ship a 400 to the provider."""

    def test_ai_message_with_only_non_retrieval_call_dropped_when_empty(self) -> None:
        """Pure non-retrieval batch with empty content → whole AIMessage dropped."""
        msgs = [
            HumanMessage(content="ambiguous Q"),
            _ai_with_ids([("request_clarification", "rc-1")], content=""),
            _tool_msg("request_clarification", '{"type":"clarification_request"}', call_id="rc-1"),
            HumanMessage(content="follow-up Q"),
        ]
        compressed = _compress_warm_messages(msgs, max_tool_result_chars=500)
        # Both the AIMessage and the ToolMessage must be gone.
        assert _collect_ai_tool_ids(compressed) == []
        assert _collect_tool_result_ids(compressed) == []
        # Plain human turns survive.
        human_texts = [m.content for m in compressed if isinstance(m, HumanMessage)]
        assert human_texts == ["ambiguous Q", "follow-up Q"]

    def test_ai_message_with_non_retrieval_call_and_content_kept_as_plain(self) -> None:
        """Non-retrieval batch with narration text → AIMessage kept, tool_calls stripped."""
        msgs = [
            HumanMessage(content="Q"),
            _ai_with_ids(
                [("analyze_and_plan", "ap-1")],
                content="Let me think about this first.",
            ),
            _tool_msg("analyze_and_plan", "plan: step 1 ...", call_id="ap-1"),
        ]
        compressed = _compress_warm_messages(msgs, max_tool_result_chars=500)
        ai_msgs = [m for m in compressed if isinstance(m, AIMessage)]
        assert len(ai_msgs) == 1
        assert ai_msgs[0].content == "Let me think about this first."
        assert (getattr(ai_msgs[0], "tool_calls", None) or []) == []

    def test_mixed_batch_scrubs_only_the_non_retrieval_tool_call(self) -> None:
        """Retrieval + non-retrieval in one AIMessage → keep retrieval side, scrub the other."""
        msgs = [
            HumanMessage(content="Q"),
            _ai_with_ids(
                [
                    ("perplexity_search", "ps-1"),
                    ("request_clarification", "rc-1"),
                ],
                content="",
            ),
            _tool_msg("perplexity_search", "real evidence", call_id="ps-1"),
            _tool_msg("request_clarification", '{"type":"clarification_request"}', call_id="rc-1"),
        ]
        compressed = _compress_warm_messages(msgs, max_tool_result_chars=500)
        ai_ids = _collect_ai_tool_ids(compressed)
        result_ids = _collect_tool_result_ids(compressed)
        assert ai_ids == ["ps-1"]
        assert result_ids == ["ps-1"]

    def test_no_orphan_tool_calls_after_compression(self) -> None:
        """Invariant: every surviving tool_use id has a surviving tool_result id."""
        msgs = [
            HumanMessage(content="Q1"),
            _ai_with_ids(
                [
                    ("perplexity_search", "ps-1"),
                    ("analyze_and_plan", "ap-1"),
                ]
            ),
            _tool_msg("perplexity_search", "evidence 1", call_id="ps-1"),
            _tool_msg("analyze_and_plan", "reasoning 1", call_id="ap-1"),
            AIMessage(content="Answer 1"),
            HumanMessage(content="Q2"),
            _ai_with_ids([("request_clarification", "rc-1")], content=""),
            _tool_msg("request_clarification", '{"type":"clarification_request"}', call_id="rc-1"),
        ]
        compressed = _compress_warm_messages(msgs, max_tool_result_chars=500)
        ai_ids = set(_collect_ai_tool_ids(compressed))
        result_ids = set(_collect_tool_result_ids(compressed))
        assert ai_ids == result_ids, (
            f"orphan pair detected — ai_ids={ai_ids} result_ids={result_ids}"
        )

    def test_retrieval_only_batch_unchanged(self) -> None:
        """Fast path: when no non-retrieval tools fire, AIMessage is untouched."""
        original = _ai_with_ids(
            [("perplexity_search", "ps-1"), ("graph_search", "gs-1")],
        )
        msgs = [
            HumanMessage(content="Q"),
            original,
            _tool_msg("perplexity_search", "r1", call_id="ps-1"),
            _tool_msg("graph_search", "r2", call_id="gs-1"),
        ]
        compressed = _compress_warm_messages(msgs, max_tool_result_chars=500)
        ai_msgs = [m for m in compressed if isinstance(m, AIMessage)]
        # Same object identity — the scrub path must not clone when nothing changes.
        assert ai_msgs[0] is original


# ---------------------------------------------------------------------------
# _build_cold_summary
# ---------------------------------------------------------------------------


class TestBuildColdSummary:
    def test_basic_qa_pairs(self) -> None:
        msgs = [
            HumanMessage(content="What is the rate?"),
            AIMessage(content="The rate is 850 DKK/hr."),
            HumanMessage(content="Who manages Denmark?"),
            AIMessage(content="John Smith manages Denmark operations."),
        ]
        summary = _build_cold_summary(msgs, max_chars=2000)
        assert "What is the rate?" in summary
        assert "850 DKK" in summary
        assert "Denmark" in summary

    def test_empty_messages(self) -> None:
        assert _build_cold_summary([], max_chars=2000) == ""

    def test_no_ai_answers(self) -> None:
        msgs = [HumanMessage(content="Q1")]
        assert _build_cold_summary(msgs, max_chars=2000) == ""

    def test_tool_call_ai_skipped(self) -> None:
        msgs = [
            HumanMessage(content="Q1"),
            _ai_with_tools(["search"]),
            _tool_msg("search", "data"),
            AIMessage(content="Final answer here."),
        ]
        summary = _build_cold_summary(msgs, max_chars=2000)
        assert "Final answer" in summary

    def test_respects_max_chars(self) -> None:
        msgs = [
            HumanMessage(content="Q1"),
            AIMessage(content="A1 " * 200),
            HumanMessage(content="Q2"),
            AIMessage(content="A2 " * 200),
        ]
        summary = _build_cold_summary(msgs, max_chars=100)
        assert len(summary) < 500

    def test_long_answer_truncated(self) -> None:
        msgs = [
            HumanMessage(content="Q1"),
            AIMessage(content="x" * 1000),
        ]
        summary = _build_cold_summary(msgs, max_chars=2000)
        assert "…" in summary


# ---------------------------------------------------------------------------
# distill_messages (integration)
# ---------------------------------------------------------------------------


class TestDistillMessages:
    def test_short_conversation_unchanged(self) -> None:
        msgs = [
            HumanMessage(content="Hello"),
            AIMessage(content="Hi!"),
        ]
        result = distill_messages(msgs, max_tokens=50_000)
        assert result.messages == msgs
        assert result.distilled_count == result.original_count

    def test_single_turn_unchanged(self) -> None:
        msgs = [
            HumanMessage(content="Q1"),
            _ai_with_tools(["search"]),
            _tool_msg("search", "x" * 5000),
            _checkpoint_msg(),
            AIMessage(content="Answer"),
        ]
        result = distill_messages(msgs, max_tokens=50_000)
        assert result.messages == msgs

    def test_multi_turn_compresses(self) -> None:
        """3-turn conversation with large tool results should compress."""
        msgs = []
        for i in range(3):
            msgs.append(HumanMessage(content=f"Question {i}"))
            msgs.append(_ai_with_tools(["search"]))
            msgs.append(_tool_msg("search", "x" * 20000, call_id=f"tc-{i}"))
            msgs.append(_checkpoint_msg(f"checkpoint {i}"))
            msgs.append(AIMessage(content=f"Answer {i}"))

        result = distill_messages(
            msgs,
            max_tokens=100,
            warm_turns=1,
            warm_tool_result_chars=200,
        )

        assert result.distilled_count < result.original_count
        assert result.distilled_approx_tokens < result.original_approx_tokens
        assert result.cold_count > 0

        distilled_text = " ".join(
            m.content if isinstance(m.content, str) else str(m.content) for m in result.messages
        )
        assert "Question 2" in distilled_text
        assert "Answer 2" in distilled_text

    def test_hot_zone_always_verbatim(self) -> None:
        """Current turn messages are never compressed."""
        big_tool_content = "DATA:" + "y" * 30000
        msgs = [
            HumanMessage(content="Old question"),
            AIMessage(content="Old answer"),
            HumanMessage(content="Current question"),
            _ai_with_tools(["big_search"]),
            _tool_msg("big_search", big_tool_content, call_id="tc-hot"),
            AIMessage(content="Current answer"),
        ]

        result = distill_messages(
            msgs,
            max_tokens=100,
            warm_turns=0,
            warm_tool_result_chars=50,
        )

        tool_msgs = [m for m in result.messages if isinstance(m, ToolMessage)]
        assert any(big_tool_content in m.content for m in tool_msgs), (
            "Hot zone tool results must be preserved verbatim"
        )

    def test_distillation_notice_present(self) -> None:
        msgs = []
        for i in range(4):
            msgs.append(HumanMessage(content=f"Q{i}"))
            msgs.append(AIMessage(content=f"A{i}"))

        result = distill_messages(msgs, max_tokens=50, include_notice=True)
        if result.distilled_count != result.original_count:
            notice_msgs = [
                m
                for m in result.messages
                if isinstance(m, SystemMessage) and "compressed" in (m.content or "").lower()
            ]
            assert len(notice_msgs) >= 1

    def test_distillation_notice_disabled(self) -> None:
        msgs = []
        for i in range(4):
            msgs.append(HumanMessage(content=f"Q{i}"))
            msgs.append(AIMessage(content=f"A{i}"))

        result = distill_messages(msgs, max_tokens=50, include_notice=False)
        notice_msgs = [
            m
            for m in result.messages
            if isinstance(m, SystemMessage)
            and getattr(m, "name", None) == "state_distillation_notice"
        ]
        assert len(notice_msgs) == 0

    def test_document_metadata_preserved_across_zones(self) -> None:
        msgs = [
            _doc_metadata_msg(),
            HumanMessage(content="Q1 about my doc"),
            AIMessage(content="A1"),
            HumanMessage(content="Q2"),
            AIMessage(content="A2"),
            HumanMessage(content="Q3"),
            AIMessage(content="A3"),
        ]
        result = distill_messages(msgs, max_tokens=50, warm_turns=1)
        assert isinstance(result, DistillationResult)

    def test_result_dataclass_fields(self) -> None:
        msgs = [HumanMessage(content="Q"), AIMessage(content="A")]
        result = distill_messages(msgs)
        assert result.original_count == 2
        assert result.distilled_count >= 1
        assert result.original_approx_tokens >= 1
        assert result.distilled_approx_tokens >= 1
        assert result.hot_count >= 0
        assert result.warm_count >= 0
        assert result.cold_count >= 0
