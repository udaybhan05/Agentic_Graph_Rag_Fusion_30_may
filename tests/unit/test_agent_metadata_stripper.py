"""Unit tests for the ``AgentMetadataStripper`` streaming filter (Spec 017)."""

from __future__ import annotations

import pytest

from retrieval_agent.api.helpers import strip_agent_metadata_text
from retrieval_agent.api.routes.copilot import AgentMetadataStripper


class TestAgentMetadataStripperFull:
    """Tag fully contained in a single delta."""

    def test_passthrough_when_no_tag(self):
        s = AgentMetadataStripper()
        assert s.filter_delta("m1", "Hello world") == "Hello world"
        assert s.flush("m1") == ""

    def test_full_tag_removed_in_one_delta(self):
        s = AgentMetadataStripper()
        delta = (
            "Here is the answer.\n\n"
            "<agent_metadata>"
            "<confidence>high</confidence>"
            "<grounding>fully_grounded</grounding>"
            "<reasoning>x</reasoning>"
            "</agent_metadata>"
        )
        out = s.filter_delta("m1", delta)
        assert out == "Here is the answer.\n\n"
        assert s.flush("m1") == ""

    def test_tag_with_trailing_text_after(self):
        s = AgentMetadataStripper()
        delta = "Answer.<agent_metadata>x</agent_metadata> footer"
        out = s.filter_delta("m1", delta)
        assert out == "Answer. footer"


class TestAgentMetadataStripperStreaming:
    """Tag split across multiple deltas."""

    def test_tag_split_across_three_chunks(self):
        s = AgentMetadataStripper()
        chunks = [
            "Hello. <agent_",
            "metadata><conf",
            "idence>high</confidence></agent_metadata> bye",
        ]
        outputs = [s.filter_delta("m1", c) for c in chunks]
        assert "".join(outputs) + s.flush("m1") == "Hello.  bye"

    def test_partial_open_tag_at_end_buffered(self):
        s = AgentMetadataStripper()
        # "<agent" on its own could be the start of our tag -> buffered
        out1 = s.filter_delta("m1", "Hello <agent")
        assert out1 == "Hello "  # trailing "<agent" buffered
        out2 = s.filter_delta("m1", "_other>world")  # not our tag
        assert out2 == "<agent_other>world"

    def test_close_tag_split(self):
        s = AgentMetadataStripper()
        s.filter_delta("m1", "A<agent_metadata>x")
        out = s.filter_delta("m1", "y</agent_met")
        assert out == ""
        out2 = s.filter_delta("m1", "adata>z")
        assert out2 == "z"

    def test_flush_without_close_drops_malformed_tail(self):
        s = AgentMetadataStripper()
        s.filter_delta("m1", "Hello<agent_metadata>unterminated")
        # flush should drop the still-suppressing buffer (malformed)
        assert s.flush("m1") == ""

    def test_independent_message_ids(self):
        s = AgentMetadataStripper()
        s.filter_delta("m1", "A<agent_metadata>x")
        # m2 should be independent
        assert s.filter_delta("m2", "clean text") == "clean text"
        assert s.filter_delta("m1", "</agent_metadata>done") == "done"


class TestStripAgentMetadataText:
    def test_no_tag_returns_original(self):
        assert strip_agent_metadata_text("hello") == "hello"

    def test_strips_single_block(self):
        raw = "Answer.\n<agent_metadata><confidence>high</confidence></agent_metadata>"
        assert strip_agent_metadata_text(raw) == "Answer."

    def test_strips_multiple_blocks(self):
        raw = "A<agent_metadata>x</agent_metadata>B<agent_metadata>y</agent_metadata>"
        assert strip_agent_metadata_text(raw) == "AB"

    def test_case_insensitive(self):
        raw = "Answer.<AGENT_METADATA>x</AGENT_METADATA>"
        assert strip_agent_metadata_text(raw) == "Answer."

    def test_handles_empty(self):
        assert strip_agent_metadata_text("") == ""

    @pytest.mark.parametrize(
        "text",
        [
            "plain text without tag",
            "<other>still plain</other>",
            "<agent_metadata_like>not our tag</agent_metadata_like>",
        ],
    )
    def test_non_matching_passthrough(self, text):
        assert strip_agent_metadata_text(text) == text
