"""Turn tracking for multi-turn conversations.

Detects when a new turn starts (via HumanMessage ID), saves turn summaries,
and resets iteration-specific state (accumulated_results, tools_called_history).
"""

import hashlib
from dataclasses import dataclass, field
from typing import Any

import structlog
from langchain_core.messages import BaseMessage, HumanMessage

from .config import ContextConfig, get_context_config

logger = structlog.get_logger()


@dataclass
class TurnSummary:
    """Summary of a single conversation turn.

    Attributes:
        turn_id: Unique identifier for this turn
        turn_number: Human-readable turn number (1-indexed)
        tools_used: List of tool IDs used in this turn
        query_preview: First N chars of the user's question (for context)
    """

    turn_id: str
    turn_number: int
    tools_used: list[str] = field(default_factory=list)
    query_preview: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Convert to dict for state storage."""
        return {
            "turn_id": self.turn_id,
            "turn_number": self.turn_number,
            "tools_used": self.tools_used,
            "query_preview": self.query_preview,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TurnSummary":
        """Create from dict (from state)."""
        return cls(
            turn_id=data.get("turn_id", ""),
            turn_number=data.get("turn_number", 0),
            tools_used=data.get("tools_used", []),
            query_preview=data.get("query_preview", ""),
        )


class TurnTracker:
    """Tracks conversation turns and manages turn-based state.

    Usage:
        tracker = TurnTracker()
        updates = tracker.handle_turn(state, messages)
        # updates contains state changes to apply (e.g., reset accumulated_results)
    """

    def __init__(self, config: ContextConfig | None = None):
        """Initialize with optional config override."""
        self.config = config or get_context_config()

    def compute_turn_id(self, messages: list[BaseMessage]) -> str:
        """Compute unique ID for the current turn.

        Uses the last HumanMessage's ID, or a hash of its content as fallback.

        Args:
            messages: List of conversation messages

        Returns:
            Short string identifying the current turn
        """
        for msg in reversed(messages):
            if isinstance(msg, HumanMessage):
                # Prefer message ID if available
                msg_id = getattr(msg, "id", None)
                if msg_id:
                    return str(msg_id)[:16]
                # Fallback: hash the content
                content = msg.content if isinstance(msg.content, str) else str(msg.content)
                return hashlib.md5(content.encode()).hexdigest()[:16]
        return ""

    def extract_query(self, messages: list[BaseMessage]) -> str:
        """Extract the query from the last HumanMessage.

        Args:
            messages: List of conversation messages

        Returns:
            The user's question, or empty string if not found
        """
        for msg in reversed(messages):
            if isinstance(msg, HumanMessage):
                content = msg.content
                if isinstance(content, str):
                    return content
                if isinstance(content, list):
                    # Handle multimodal content
                    text_parts = [
                        item.get("text", "") if isinstance(item, dict) else str(item)
                        for item in content
                    ]
                    return " ".join(text_parts)
                return str(content) if content else ""
        return ""

    def handle_turn_change(
        self,
        current_turn_id: str,
        new_turn_id: str,
        tools_called_history: list[str],
        turn_tools_summary: list[dict[str, Any]],
        query: str = "",
    ) -> dict[str, Any]:
        """Handle a turn change: save summary and return reset updates.

        Args:
            current_turn_id: ID of the previous turn (from state)
            new_turn_id: ID of the new turn (computed from messages)
            tools_called_history: Tools called in the previous turn
            turn_tools_summary: List of previous turn summaries
            query: The previous turn's query (for preview)

        Returns:
            State updates to apply for the new turn
        """
        # Not a turn change - nothing to do
        if not current_turn_id or current_turn_id == new_turn_id:
            if not current_turn_id:
                # First turn - just set the turn ID
                return {"current_turn_id": new_turn_id}
            return {}

        # No tools were used in previous turn - just reset
        if not tools_called_history:
            return {
                "current_turn_id": new_turn_id,
                "tools_called_history": [],
                "accumulated_results": [],
                "iteration_count": 0,
            }

        # Create summary for the previous turn
        turn_number = len(turn_tools_summary) + 1
        new_summary = TurnSummary(
            turn_id=current_turn_id,
            turn_number=turn_number,
            tools_used=tools_called_history.copy(),
            query_preview=query[:100] if query else "",
        )

        # Add to summaries
        updated_summaries = list(turn_tools_summary) + [new_summary.to_dict()]

        # Prune to max history turns
        if len(updated_summaries) > self.config.max_tool_history_turns:
            updated_summaries = updated_summaries[-self.config.max_tool_history_turns :]

        logger.debug(
            "turn_tracker_change",
            previous_turn_id=current_turn_id,
            new_turn_id=new_turn_id,
            previous_tools=tools_called_history,
            summary_count=len(updated_summaries),
        )

        return {
            "current_turn_id": new_turn_id,
            "turn_tools_summary": updated_summaries,
            "tools_called_history": [],  # Reset for new turn
            "accumulated_results": [],  # Reset for new turn
            "iteration_count": 0,
        }

    def process_state(
        self,
        state: Any,  # Accepts RetrievalState (TypedDict) or dict
        messages: list[BaseMessage],
    ) -> dict[str, Any]:
        """Process state for a new invocation, handling turn changes.

        This is the main entry point for turn tracking. Call this at the
        start of orchestration to detect and handle turn changes.

        Args:
            state: Current graph state
            messages: Current message list

        Returns:
            State updates to apply (may be empty if no turn change)
        """
        new_turn_id = self.compute_turn_id(messages)
        if not new_turn_id:
            return {}

        return self.handle_turn_change(
            current_turn_id=state.get("current_turn_id", ""),
            new_turn_id=new_turn_id,
            tools_called_history=state.get("tools_called_history", []),
            turn_tools_summary=state.get("turn_tools_summary", []),
            query=self.extract_query(messages[:-1]) if len(messages) > 1 else "",
        )
