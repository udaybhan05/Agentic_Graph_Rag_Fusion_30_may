"""Unit tests for the context management module."""

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from src.retrieval_agent.context import (
    ContextConfig,
    HistoryFormatter,
    ResultManager,
    TurnTracker,
    get_context_config,
    reset_context_singletons,
)


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def config() -> ContextConfig:
    """Create a test configuration."""
    return ContextConfig(
        max_tool_history_turns=5,
        max_tool_results_turns=1,
        max_message_history_turns=3,
        max_chars_per_message=100,
        max_chars_per_result=200,
        max_total_context_chars=1000,
        include_dropped_summary=True,
    )


@pytest.fixture
def turn_tracker(config: ContextConfig) -> TurnTracker:
    """Create a TurnTracker with test config."""
    return TurnTracker(config)


@pytest.fixture
def history_formatter(config: ContextConfig) -> HistoryFormatter:
    """Create a HistoryFormatter with test config."""
    return HistoryFormatter(config)


@pytest.fixture
def result_manager(config: ContextConfig) -> ResultManager:
    """Create a ResultManager with test config."""
    return ResultManager(config)


@pytest.fixture
def sample_messages() -> list:
    """Create sample conversation messages."""
    return [
        HumanMessage(content="What is billing?", id="msg-1"),
        AIMessage(content="Billing is the process of..."),
        HumanMessage(content="Tell me more about pricing", id="msg-2"),
        AIMessage(content="Pricing includes Premium and Standard..."),
        HumanMessage(content="Compare with competitors", id="msg-3"),
        AIMessage(content="Compared to competitors..."),
    ]


@pytest.fixture
def sample_turn_summaries() -> list:
    """Create sample turn summaries."""
    return [
        {"turn_id": "t1", "turn_number": 1, "tools_used": ["weaviate"], "query_preview": "billing"},
        {"turn_id": "t2", "turn_number": 2, "tools_used": ["weaviate", "neo4j"], "query_preview": "pricing"},
        {"turn_id": "t3", "turn_number": 3, "tools_used": ["tavily_deep"], "query_preview": "competitors"},
    ]


@pytest.fixture
def sample_results() -> list:
    """Create sample retrieval results."""
    return [
        {"id": "r1", "content": "Billing documentation content", "source": "weaviate", "score": 0.95},
        {"id": "r2", "content": "Pricing details from graph", "source": "neo4j", "score": 0.88},
        {"id": "r3", "content": "Web search results", "source": "tavily", "score": 0.75},
    ]


# =============================================================================
# ContextConfig Tests
# =============================================================================


class TestContextConfig:
    """Tests for ContextConfig."""

    def test_default_values(self):
        """Test default configuration values."""
        config = ContextConfig()
        assert config.max_tool_history_turns == 10
        assert config.max_tool_results_turns == 1
        assert config.max_message_history_turns == 5
        assert config.max_chars_per_message == 300
        assert config.max_chars_per_result == 1000
        assert config.max_total_context_chars == 15000
        assert config.include_dropped_summary is True

    def test_custom_values(self, config: ContextConfig):
        """Test custom configuration values."""
        assert config.max_tool_history_turns == 5
        assert config.max_tool_results_turns == 1
        assert config.max_message_history_turns == 3

    def test_config_is_frozen(self):
        """Test that config is immutable (frozen dataclass)."""
        config = ContextConfig()
        with pytest.raises(Exception):  # FrozenInstanceError
            config.max_tool_history_turns = 20


# =============================================================================
# TurnTracker Tests
# =============================================================================


class TestTurnTracker:
    """Tests for TurnTracker."""

    def test_compute_turn_id_from_message_id(self, turn_tracker: TurnTracker):
        """Test turn ID computed from HumanMessage ID."""
        messages = [HumanMessage(content="Hello", id="test-msg-12345678")]
        turn_id = turn_tracker.compute_turn_id(messages)
        assert turn_id == "test-msg-1234567"  # First 16 chars

    def test_compute_turn_id_from_content_hash(self, turn_tracker: TurnTracker):
        """Test turn ID computed from content hash when no ID."""
        messages = [HumanMessage(content="Hello world")]
        turn_id = turn_tracker.compute_turn_id(messages)
        assert len(turn_id) == 16  # MD5 hash truncated

    def test_compute_turn_id_empty_messages(self, turn_tracker: TurnTracker):
        """Test empty messages returns empty turn ID."""
        turn_id = turn_tracker.compute_turn_id([])
        assert turn_id == ""

    def test_extract_query(self, turn_tracker: TurnTracker, sample_messages: list):
        """Test query extraction from last HumanMessage."""
        query = turn_tracker.extract_query(sample_messages)
        assert query == "Compare with competitors"

    def test_extract_query_multimodal(self, turn_tracker: TurnTracker):
        """Test query extraction from multimodal content."""
        messages = [HumanMessage(content=[{"type": "text", "text": "Hello"}, {"type": "image"}])]
        query = turn_tracker.extract_query(messages)
        assert "Hello" in query

    def test_handle_turn_change_first_turn(self, turn_tracker: TurnTracker):
        """Test handling first turn (no previous turn)."""
        updates = turn_tracker.handle_turn_change(
            current_turn_id="",
            new_turn_id="new-turn-1",
            tools_called_history=[],
            turn_tools_summary=[],
        )
        assert updates == {"current_turn_id": "new-turn-1"}

    def test_handle_turn_change_same_turn(self, turn_tracker: TurnTracker):
        """Test handling same turn (no change)."""
        updates = turn_tracker.handle_turn_change(
            current_turn_id="turn-1",
            new_turn_id="turn-1",
            tools_called_history=["weaviate"],
            turn_tools_summary=[],
        )
        assert updates == {}

    def test_handle_turn_change_new_turn(self, turn_tracker: TurnTracker):
        """Test handling new turn with previous tools."""
        updates = turn_tracker.handle_turn_change(
            current_turn_id="turn-1",
            new_turn_id="turn-2",
            tools_called_history=["weaviate", "neo4j"],
            turn_tools_summary=[],
            query="previous query",
        )
        
        assert updates["current_turn_id"] == "turn-2"
        assert updates["tools_called_history"] == []  # Reset
        assert updates["accumulated_results"] == []  # Reset
        assert updates["iteration_count"] == 0
        assert len(updates["turn_tools_summary"]) == 1
        assert updates["turn_tools_summary"][0]["tools_used"] == ["weaviate", "neo4j"]

    def test_handle_turn_change_prunes_old_summaries(self, config: ContextConfig):
        """Test that old turn summaries are pruned."""
        config = ContextConfig(max_tool_history_turns=2)  # Only keep 2 turns
        tracker = TurnTracker(config)
        
        existing_summaries = [
            {"turn_id": "t1", "turn_number": 1, "tools_used": ["a"]},
            {"turn_id": "t2", "turn_number": 2, "tools_used": ["b"]},
        ]
        
        updates = tracker.handle_turn_change(
            current_turn_id="turn-3",
            new_turn_id="turn-4",
            tools_called_history=["c"],
            turn_tools_summary=existing_summaries,
        )
        
        # Should keep only last 2 summaries
        assert len(updates["turn_tools_summary"]) == 2
        assert updates["turn_tools_summary"][0]["tools_used"] == ["b"]
        assert updates["turn_tools_summary"][1]["tools_used"] == ["c"]

    def test_process_state(self, turn_tracker: TurnTracker):
        """Test full state processing."""
        state = {
            "current_turn_id": "old-turn",
            "tools_called_history": ["weaviate"],
            "turn_tools_summary": [],
        }
        messages = [HumanMessage(content="New question", id="new-turn-id")]
        
        updates = turn_tracker.process_state(state, messages)
        
        assert "current_turn_id" in updates
        assert updates["tools_called_history"] == []


# =============================================================================
# HistoryFormatter Tests
# =============================================================================


class TestHistoryFormatter:
    """Tests for HistoryFormatter."""

    def test_format_basic_empty(self, history_formatter: HistoryFormatter):
        """Test formatting empty messages."""
        result = history_formatter.format_basic([])
        assert result.text == ""
        assert result.turns_included == 0

    def test_format_basic(self, history_formatter: HistoryFormatter, sample_messages: list):
        """Test basic formatting."""
        result = history_formatter.format_basic(sample_messages)
        assert "User:" in result.text
        assert "Assistant:" in result.text
        assert result.turns_included > 0

    def test_format_basic_truncates_messages(self, config: ContextConfig):
        """Test that long messages are truncated."""
        formatter = HistoryFormatter(config)  # max_chars_per_message=100
        long_message = "x" * 200
        messages = [HumanMessage(content=long_message)]
        
        result = formatter.format_basic(messages)
        assert "..." in result.text
        assert len(result.text) < 200

    def test_format_with_tools_empty(self, history_formatter: HistoryFormatter):
        """Test formatting with tools on empty messages."""
        result = history_formatter.format_with_tools([], [])
        assert result.text == ""

    def test_format_with_tools(
        self,
        history_formatter: HistoryFormatter,
        sample_messages: list,
        sample_turn_summaries: list,
    ):
        """Test formatting with tool annotations."""
        result = history_formatter.format_with_tools(sample_messages, sample_turn_summaries)
        assert "Turn" in result.text
        assert "User:" in result.text
        # Tool annotations should be present
        assert "weaviate" in result.text or "→" in result.text

    def test_format_with_tools_dropped_summary(self, config: ContextConfig):
        """Test that dropped turns are summarized."""
        # Create formatter with max_turns=2
        config = ContextConfig(max_message_history_turns=2, include_dropped_summary=True)
        formatter = HistoryFormatter(config)
        
        # Create 4 turns worth of summaries
        summaries = [
            {"turn_id": f"t{i}", "turn_number": i, "tools_used": ["weaviate"]}
            for i in range(1, 5)
        ]
        
        messages = [
            HumanMessage(content="Q1"), AIMessage(content="A1"),
            HumanMessage(content="Q2"), AIMessage(content="A2"),
            HumanMessage(content="Q3"), AIMessage(content="A3"),
            HumanMessage(content="Q4"), AIMessage(content="A4"),
        ]
        
        result = formatter.format_with_tools(messages, summaries)
        # Should have "[Earlier: ...]" for dropped turns
        assert "Earlier" in result.text or result.turns_dropped > 0

    def test_format_compact(
        self,
        history_formatter: HistoryFormatter,
        sample_messages: list,
        sample_turn_summaries: list,
    ):
        """Test compact formatting."""
        result = history_formatter.format_compact(sample_messages, sample_turn_summaries)
        assert "conversation" in result.text.lower() or "turn" in result.text.lower()


# =============================================================================
# ResultManager Tests
# =============================================================================


class TestResultManager:
    """Tests for ResultManager."""

    def test_merge_results_deduplicates(self, result_manager: ResultManager):
        """Test that results are deduplicated by ID."""
        existing = [{"id": "r1", "content": "A"}, {"id": "r2", "content": "B"}]
        new = [{"id": "r2", "content": "B updated"}, {"id": "r3", "content": "C"}]
        
        merged = result_manager.merge_results(existing, new)
        
        ids = [r["id"] for r in merged]
        assert ids == ["r1", "r2", "r3"]  # r2 not duplicated

    def test_merge_results_respects_limit(self, result_manager: ResultManager):
        """Test that merge respects max_results limit."""
        existing = [{"id": f"e{i}", "content": f"E{i}"} for i in range(10)]
        new = [{"id": f"n{i}", "content": f"N{i}"} for i in range(10)]
        
        merged = result_manager.merge_results(existing, new, max_results=5)
        
        assert len(merged) == 5

    def test_format_for_context_empty(self, result_manager: ResultManager):
        """Test formatting empty results."""
        result = result_manager.format_for_context([])
        assert "No context available" in result.text
        assert result.result_count == 0

    def test_format_for_context(self, result_manager: ResultManager, sample_results: list):
        """Test formatting results for context."""
        result = result_manager.format_for_context(sample_results)
        
        assert "weaviate" in result.text
        assert "neo4j" in result.text
        assert result.result_count == 3

    def test_format_for_context_truncates(self, config: ContextConfig):
        """Test that long results are truncated."""
        manager = ResultManager(config)  # max_chars_per_result=200
        results = [{"id": "r1", "content": "x" * 500, "source": "test", "score": 0.9}]
        
        formatted = manager.format_for_context(results)
        
        assert "truncated" in formatted.text
        assert formatted.truncated_count > 0

    def test_format_for_context_respects_total_limit(self, config: ContextConfig):
        """Test that total context limit is respected."""
        manager = ResultManager(config)  # max_total_context_chars=1000
        results = [
            {"id": f"r{i}", "content": "x" * 100, "source": "test", "score": 0.9}
            for i in range(20)
        ]
        
        formatted = manager.format_for_context(results)
        
        # Should stop before hitting total limit
        assert formatted.total_chars <= 1100  # Some buffer for formatting

    def test_should_include_results(self, config: ContextConfig):
        """Test turn-based result inclusion logic."""
        manager = ResultManager(config)  # max_tool_results_turns=1
        
        assert manager.should_include_results(current_turn=5, result_turn=5) is True
        assert manager.should_include_results(current_turn=5, result_turn=4) is False

    def test_prune_by_turn(self, config: ContextConfig):
        """Test pruning results by turn."""
        manager = ResultManager(config)  # max_tool_results_turns=1
        
        results_by_turn = {
            3: [{"id": "old1"}],
            4: [{"id": "old2"}],
            5: [{"id": "current"}],
        }
        
        pruned = manager.prune_by_turn(results_by_turn, current_turn=5)
        
        # Only turn 5 results should remain
        assert len(pruned) == 1
        assert pruned[0]["id"] == "current"


# =============================================================================
# Singleton Tests
# =============================================================================


class TestSingletons:
    """Tests for singleton getters."""

    def test_get_context_config_returns_config(self):
        """Test that get_context_config returns a ContextConfig."""
        config = get_context_config()
        assert isinstance(config, ContextConfig)

    def test_reset_context_singletons(self):
        """Test that reset clears singletons."""
        from src.retrieval_agent.context import (
            get_history_formatter,
            get_result_manager,
            get_turn_tracker,
        )
        
        # Get instances
        tracker1 = get_turn_tracker()
        formatter1 = get_history_formatter()
        manager1 = get_result_manager()
        
        # Reset
        reset_context_singletons()
        
        # Get new instances
        tracker2 = get_turn_tracker()
        formatter2 = get_history_formatter()
        manager2 = get_result_manager()
        
        # Should be different instances
        assert tracker1 is not tracker2
        assert formatter1 is not formatter2
        assert manager1 is not manager2


# =============================================================================
# Edge Cases
# =============================================================================


class TestEdgeCases:
    """Tests for edge cases and error handling."""

    def test_turn_tracker_handles_ai_only_messages(self, turn_tracker: TurnTracker):
        """Test handling messages with no HumanMessage."""
        messages = [AIMessage(content="Hello")]
        turn_id = turn_tracker.compute_turn_id(messages)
        assert turn_id == ""

    def test_history_formatter_handles_mixed_content(self, history_formatter: HistoryFormatter):
        """Test handling mixed content types."""
        messages = [
            HumanMessage(content=[{"type": "text", "text": "Hello"}]),  # List content (multimodal)
            AIMessage(content="Response here"),  # String content
        ]
        result = history_formatter.format_basic(messages)
        assert result.text != ""

    def test_result_manager_handles_missing_fields(self, result_manager: ResultManager):
        """Test handling results with missing fields."""
        results = [
            {"id": "r1"},  # No content, source, score
            {"content": "test"},  # No id, source, score
        ]
        formatted = result_manager.format_for_context(results)
        assert formatted.result_count == 2

    def test_turn_tracker_with_empty_tools(self, turn_tracker: TurnTracker):
        """Test turn change with no tools called."""
        updates = turn_tracker.handle_turn_change(
            current_turn_id="old",
            new_turn_id="new",
            tools_called_history=[],  # Empty
            turn_tools_summary=[],
        )
        # Should still reset but not add empty summary
        assert updates["tools_called_history"] == []
        assert updates["accumulated_results"] == []
