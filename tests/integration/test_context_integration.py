"""Integration tests for context management with the graph.

These tests verify that context management works correctly within
the full LangGraph workflow.
"""

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from src.retrieval_agent.context import (
    ContextConfig,
    HistoryFormatter,
    ResultManager,
    TurnTracker,
    get_history_formatter,
    get_turn_tracker,
    reset_context_singletons,
)
from src.retrieval_agent.graph.state import RetrievalState, create_initial_state


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture(autouse=True)
def reset_singletons():
    """Reset singletons before and after each test."""
    reset_context_singletons()
    yield
    reset_context_singletons()


@pytest.fixture
def config() -> ContextConfig:
    """Create a test configuration."""
    return ContextConfig(
        max_tool_history_turns=3,
        max_tool_results_turns=1,
        max_message_history_turns=3,
    )


@pytest.fixture
def tracker(config: ContextConfig) -> TurnTracker:
    """Create a TurnTracker with test config."""
    return TurnTracker(config)


@pytest.fixture
def formatter(config: ContextConfig) -> HistoryFormatter:
    """Create a HistoryFormatter with test config."""
    return HistoryFormatter(config)


# =============================================================================
# State Integration Tests
# =============================================================================


class TestStateIntegration:
    """Tests for context management with RetrievalState."""

    def test_initial_state_has_core_fields(self):
        """Test that initial state includes the required RetrievalState fields."""
        state = create_initial_state(query="test")

        # Core fields that must be present
        assert "query" in state
        assert "messages" in state
        assert "errors" in state
        assert "user_context" in state
        assert "tools" in state
        assert "ag_ui" in state

        # Verify defaults
        assert state["query"] == "test"
        assert len(state["messages"]) == 1  # The HumanMessage for the query
        assert state["errors"] == []
        assert state["tools"] == []
        assert state["ag_ui"] == {}

    def test_turn_tracker_with_retrieval_state(self, tracker: TurnTracker):
        """Test TurnTracker works with RetrievalState structure."""
        state = create_initial_state(query="What is billing?")
        messages = state["messages"]
        
        # Process first turn
        updates = tracker.process_state(state, messages)
        
        assert "current_turn_id" in updates
        assert updates["current_turn_id"] != ""


# =============================================================================
# Multi-Turn Conversation Tests
# =============================================================================


class TestMultiTurnConversation:
    """Tests for multi-turn conversation handling."""

    def test_three_turn_conversation(self, tracker: TurnTracker, formatter: HistoryFormatter):
        """Test a complete 3-turn conversation flow."""
        # Turn 1: Initial question
        messages_t1 = [HumanMessage(content="What is billing?", id="turn-1")]
        state_t1 = {
            "current_turn_id": "",
            "tools_called_history": [],
            "turn_tools_summary": [],
            "accumulated_results": [],
        }
        
        updates_t1 = tracker.process_state(state_t1, messages_t1)
        assert updates_t1["current_turn_id"] == "turn-1"
        
        # Simulate tools being called in turn 1
        state_after_t1 = {
            **state_t1,
            **updates_t1,
            "tools_called_history": ["weaviate", "neo4j"],
            "accumulated_results": [{"id": "r1", "content": "billing info"}],
        }
        
        # Turn 2: Follow-up question
        messages_t2 = [
            HumanMessage(content="What is billing?", id="turn-1"),
            AIMessage(content="Billing is..."),
            HumanMessage(content="Tell me about pricing", id="turn-2"),
        ]
        
        updates_t2 = tracker.process_state(state_after_t1, messages_t2)
        
        # Should reset for new turn
        assert updates_t2["current_turn_id"] == "turn-2"
        assert updates_t2["tools_called_history"] == []
        assert updates_t2["accumulated_results"] == []
        # Should have saved turn 1 summary
        assert len(updates_t2["turn_tools_summary"]) == 1
        assert updates_t2["turn_tools_summary"][0]["tools_used"] == ["weaviate", "neo4j"]
        
        # Turn 3: Another follow-up
        state_after_t2 = {
            **state_after_t1,
            **updates_t2,
            "tools_called_history": ["tavily_deep"],
        }
        
        messages_t3 = [
            HumanMessage(content="What is billing?", id="turn-1"),
            AIMessage(content="Billing is..."),
            HumanMessage(content="Tell me about pricing", id="turn-2"),
            AIMessage(content="Pricing includes..."),
            HumanMessage(content="Compare with competitors", id="turn-3"),
        ]
        
        updates_t3 = tracker.process_state(state_after_t2, messages_t3)
        
        # Should have 2 turn summaries now
        assert len(updates_t3["turn_tools_summary"]) == 2
        
        # Format history should show tool annotations
        history = formatter.format_with_tools(messages_t3[:-1], updates_t3["turn_tools_summary"])
        assert history.turns_included > 0

    def test_turn_summary_pruning(self, config: ContextConfig):
        """Test that old turn summaries are pruned correctly."""
        # Use config with max 3 turns
        tracker = TurnTracker(config)
        
        # Build up 5 turns worth of summaries
        summaries = []
        for i in range(5):
            old_state = {
                "current_turn_id": f"turn-{i}" if i > 0 else "",
                "tools_called_history": [f"tool-{i}"] if i > 0 else [],
                "turn_tools_summary": summaries.copy(),
            }
            messages = [HumanMessage(content=f"Question {i+1}", id=f"turn-{i+1}")]
            
            updates = tracker.process_state(old_state, messages)
            if "turn_tools_summary" in updates:
                summaries = updates["turn_tools_summary"]
        
        # Should only keep last 3 summaries
        assert len(summaries) <= 3

    def test_history_formatting_with_dropped_turns(self, formatter: HistoryFormatter):
        """Test that dropped turns are summarized in history."""
        # Create 6 turns of messages
        messages = []
        for i in range(6):
            messages.extend([
                HumanMessage(content=f"Question {i+1}"),
                AIMessage(content=f"Answer {i+1}"),
            ])
        
        # Create 6 turn summaries
        summaries = [
            {"turn_id": f"t{i}", "turn_number": i, "tools_used": ["weaviate"]}
            for i in range(1, 7)
        ]
        
        # Formatter with max 3 turns should drop first 3
        result = formatter.format_with_tools(messages, summaries)
        
        # Should mention earlier turns were dropped
        assert result.turns_dropped > 0 or "Earlier" in result.text


# =============================================================================
# Result Management Tests
# =============================================================================


class TestResultManagement:
    """Tests for result accumulation and pruning."""

    def test_result_accumulation_within_turn(self, config: ContextConfig):
        """Test that results accumulate within a single turn."""
        manager = ResultManager(config)
        
        # First iteration results
        results_iter1 = [{"id": "r1", "content": "A"}]
        
        # Second iteration results (different tool)
        results_iter2 = [{"id": "r2", "content": "B"}]
        
        # Merge
        accumulated = manager.merge_results(results_iter1, results_iter2)
        
        assert len(accumulated) == 2
        assert {r["id"] for r in accumulated} == {"r1", "r2"}

    def test_result_pruning_across_turns(self, config: ContextConfig):
        """Test that results are pruned across turns."""
        manager = ResultManager(config)  # max_tool_results_turns=1
        
        results_by_turn = {
            1: [{"id": "old1"}],
            2: [{"id": "old2"}],
            3: [{"id": "current"}],
        }
        
        pruned = manager.prune_by_turn(results_by_turn, current_turn=3)
        
        # Only current turn's results
        assert len(pruned) == 1
        assert pruned[0]["id"] == "current"

    def test_context_formatting_with_limits(self, config: ContextConfig):
        """Test that context respects configured limits."""
        manager = ResultManager(config)
        
        # Create many large results
        results = [
            {"id": f"r{i}", "content": "x" * 500, "source": "test", "score": 0.9}
            for i in range(10)
        ]
        
        formatted = manager.format_for_context(
            results,
            max_chars_per_result=config.max_chars_per_result,
            max_total_chars=config.max_total_context_chars,
        )
        
        # Should respect limits
        assert formatted.total_chars <= config.max_total_context_chars + 100


# =============================================================================
# Singleton Integration Tests
# =============================================================================


class TestSingletonIntegration:
    """Tests for singleton behavior in the application."""

    def test_singletons_are_cached(self):
        """Test that singleton getters return same instance."""
        tracker1 = get_turn_tracker()
        tracker2 = get_turn_tracker()
        
        assert tracker1 is tracker2
        
        formatter1 = get_history_formatter()
        formatter2 = get_history_formatter()
        
        assert formatter1 is formatter2

    def test_reset_creates_new_instances(self):
        """Test that reset creates new instances."""
        tracker1 = get_turn_tracker()
        reset_context_singletons()
        tracker2 = get_turn_tracker()
        
        assert tracker1 is not tracker2


# =============================================================================
# Edge Case Integration Tests
# =============================================================================


class TestEdgeCaseIntegration:
    """Tests for edge cases in the full flow."""

    def test_empty_conversation(self, tracker: TurnTracker, formatter: HistoryFormatter):
        """Test handling empty conversation."""
        state = {
            "current_turn_id": "",
            "tools_called_history": [],
            "turn_tools_summary": [],
        }
        messages: list = []
        
        updates = tracker.process_state(state, messages)
        history = formatter.format_with_tools(messages, [])
        
        assert updates == {}
        assert history.text == ""

    def test_conversation_with_no_tools(self, tracker: TurnTracker):
        """Test conversation where no tools are used."""
        state = {
            "current_turn_id": "turn-1",
            "tools_called_history": [],  # No tools
            "turn_tools_summary": [],
        }
        messages = [
            HumanMessage(content="Hello", id="turn-1"),
            AIMessage(content="Hi there!"),
            HumanMessage(content="How are you?", id="turn-2"),
        ]
        
        updates = tracker.process_state(state, messages)
        
        # Should still reset, but no summary added (no tools used)
        assert updates["current_turn_id"] == "turn-2"
        assert updates["tools_called_history"] == []

    def test_very_long_conversation(self, config: ContextConfig):
        """Test handling a very long conversation."""
        tracker = TurnTracker(config)
        formatter = HistoryFormatter(config)
        
        # Build 20 turns
        messages = []
        summaries = []
        
        for i in range(20):
            messages.extend([
                HumanMessage(content=f"Question {i+1}", id=f"turn-{i+1}"),
                AIMessage(content=f"Answer {i+1}"),
            ])
            if i > 0:
                summaries.append({
                    "turn_id": f"turn-{i}",
                    "turn_number": i,
                    "tools_used": ["weaviate"],
                })
        
        # Format should handle gracefully
        result = formatter.format_with_tools(messages, summaries)
        
        # Should not exceed reasonable size
        assert result.turns_included <= config.max_message_history_turns
        assert result.turns_dropped >= 0
