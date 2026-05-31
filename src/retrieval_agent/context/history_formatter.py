"""History formatting for LLM prompts.

Formats conversation history with inline tool annotations:
"Turn 5: User: ... → Used: weaviate, neo4j"

Also handles dropped turn aggregation and message truncation.
"""

from dataclasses import dataclass
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from .config import ContextConfig, get_context_config


@dataclass
class FormattedHistory:
    """Result of history formatting.

    Attributes:
        text: The formatted history string
        turns_included: Number of turns included in detail
        turns_dropped: Number of turns summarized/dropped
        total_chars: Total character count
    """

    text: str
    turns_included: int
    turns_dropped: int
    total_chars: int


class HistoryFormatter:
    """Formats conversation history for LLM prompts.

    Provides multiple formatting strategies:
    - format_basic: Simple Q+A without tool info
    - format_with_tools: Q+A with inline tool annotations
    - format_compact: Summarized format for very long histories
    """

    def __init__(self, config: ContextConfig | None = None):
        """Initialize with optional config override."""
        self.config = config or get_context_config()

    def _truncate(self, text: str, max_chars: int) -> str:
        """Truncate text with ellipsis if needed."""
        if len(text) <= max_chars:
            return text
        return text[:max_chars] + "..."

    def _extract_content(self, msg: BaseMessage) -> str:
        """Extract string content from a message."""
        if not hasattr(msg, "content"):
            return ""
        raw = msg.content
        if isinstance(raw, str):
            return raw
        if isinstance(raw, list):
            # Handle multimodal content
            parts = [item.get("text", "") if isinstance(item, dict) else str(item) for item in raw]
            return " ".join(parts)
        return str(raw) if raw else ""

    def _get_role(self, msg: BaseMessage) -> str:
        """Get the role label for a message."""
        if isinstance(msg, HumanMessage):
            return "User"
        if isinstance(msg, AIMessage):
            return "Assistant"
        if hasattr(msg, "type"):
            msg_type = getattr(msg, "type", "")
            if msg_type == "human":
                return "User"
            if msg_type in ("ai", "assistant"):
                return "Assistant"
        return "Unknown"

    def _aggregate_tools(self, summaries: list[dict[str, Any]]) -> str:
        """Aggregate tool usage from multiple turn summaries."""
        tool_counts: dict[str, int] = {}
        for summary in summaries:
            for tool in summary.get("tools_used", []):
                tool_counts[tool] = tool_counts.get(tool, 0) + 1
        if not tool_counts:
            return ""
        return ", ".join(f"{t}({c}x)" for t, c in sorted(tool_counts.items()))

    def format_basic(
        self,
        messages: list[BaseMessage],
        max_turns: int | None = None,
    ) -> FormattedHistory:
        """Format history as simple Q+A pairs.

        Args:
            messages: List of conversation messages
            max_turns: Override max turns (uses config default if None)

        Returns:
            FormattedHistory with the formatted text
        """
        max_turns = max_turns or self.config.max_message_history_turns

        if not messages:
            return FormattedHistory(text="", turns_included=0, turns_dropped=0, total_chars=0)

        # Take last N message pairs
        recent = messages[-(max_turns * 2) :]
        dropped = max(0, (len(messages) - len(recent)) // 2)

        parts = []
        for msg in recent:
            content = self._extract_content(msg)
            if content.strip():
                content = self._truncate(content, self.config.max_chars_per_message)
                role = self._get_role(msg)
                parts.append(f"{role}: {content}")

        text = "\n".join(parts)
        return FormattedHistory(
            text=text,
            turns_included=len(recent) // 2,
            turns_dropped=dropped,
            total_chars=len(text),
        )

    def format_with_tools(
        self,
        messages: list[BaseMessage],
        turn_tools_summary: list[dict[str, Any]] | None = None,
        max_turns: int | None = None,
    ) -> FormattedHistory:
        """Format history with inline tool annotations.

        Output format:
        ```
        [Earlier: Turns 1-4 - used weaviate(3x), neo4j(2x)]

        Turn 5: User: tell me about billing → Used: weaviate, neo4j
          Assistant: Based on the billing docs...

        Turn 6: User: enrich with web → Used: tavily_deep
          Assistant: Web search found...
        ```

        Args:
            messages: List of conversation messages
            turn_tools_summary: List of {"turn_number": N, "tools_used": [...]} dicts
            max_turns: Override max turns (uses config default if None)

        Returns:
            FormattedHistory with the formatted text
        """
        max_turns = max_turns or self.config.max_message_history_turns
        turn_tools_summary = turn_tools_summary or []

        if not messages:
            return FormattedHistory(text="", turns_included=0, turns_dropped=0, total_chars=0)

        formatted_parts = []
        dropped_count = 0

        # Handle dropped turns summary
        if self.config.include_dropped_summary and len(turn_tools_summary) > max_turns:
            dropped_summaries = turn_tools_summary[:-max_turns]
            dropped_count = len(dropped_summaries)
            aggregated = self._aggregate_tools(dropped_summaries)

            if aggregated and dropped_summaries:
                first_turn = dropped_summaries[0].get("turn_number", 1)
                last_turn = dropped_summaries[-1].get("turn_number", dropped_count)
                formatted_parts.append(
                    f"[Earlier: Turns {first_turn}-{last_turn} - used {aggregated}]"
                )

        # Get recent messages and summaries
        recent_messages = messages[-(max_turns * 2) :]
        recent_summaries = turn_tools_summary[-max_turns:] if turn_tools_summary else []

        # Pair messages into turns (Human, AI pairs)
        turn_pairs: list[tuple[HumanMessage, AIMessage | None]] = []
        i = 0
        while i < len(recent_messages):
            msg = recent_messages[i]
            if isinstance(msg, HumanMessage):
                ai_msg = None
                if i + 1 < len(recent_messages) and isinstance(recent_messages[i + 1], AIMessage):
                    ai_msg = recent_messages[i + 1]
                    i += 2
                else:
                    i += 1
                turn_pairs.append((msg, ai_msg))
            else:
                i += 1

        # Format each turn with tool info
        for idx, (human_msg, ai_msg) in enumerate(turn_pairs):
            # Get turn metadata
            if idx < len(recent_summaries):
                turn_num = recent_summaries[idx].get("turn_number", dropped_count + idx + 1)
                tools_used = recent_summaries[idx].get("tools_used", [])
            else:
                turn_num = dropped_count + idx + 1
                tools_used = []

            # Format human message
            human_content = self._truncate(
                self._extract_content(human_msg),
                self.config.max_chars_per_message,
            )

            # Format AI message if present
            ai_content = ""
            if ai_msg:
                ai_content = self._truncate(
                    self._extract_content(ai_msg),
                    self.config.max_chars_per_message,
                )

            # Build turn text
            tool_info = f" → Used: {', '.join(tools_used)}" if tools_used else ""
            turn_text = f"Turn {turn_num}: User: {human_content}{tool_info}"
            if ai_content:
                turn_text += f"\n  Assistant: {ai_content}"

            formatted_parts.append(turn_text)

        text = "\n\n".join(formatted_parts)
        return FormattedHistory(
            text=text,
            turns_included=len(turn_pairs),
            turns_dropped=dropped_count,
            total_chars=len(text),
        )

    def format_compact(
        self,
        messages: list[BaseMessage],
        turn_tools_summary: list[dict[str, Any]] | None = None,
        max_chars: int | None = None,
    ) -> FormattedHistory:
        """Format history in a compact format for limited context.

        Output format:
        ```
        Recent conversation (5 turns, tools: weaviate, neo4j, tavily_deep):
        - User asked about billing → got pricing info
        - User asked to enrich → got web results
        - User asked to compare → got comparison
        ```

        Args:
            messages: List of conversation messages
            turn_tools_summary: List of turn summaries
            max_chars: Maximum total characters (uses config default if None)

        Returns:
            FormattedHistory with the compact formatted text
        """
        max_chars = max_chars or self.config.max_total_context_chars // 2
        turn_tools_summary = turn_tools_summary or []

        if not messages:
            return FormattedHistory(text="", turns_included=0, turns_dropped=0, total_chars=0)

        # Aggregate all tools
        all_tools = set()
        for summary in turn_tools_summary:
            all_tools.update(summary.get("tools_used", []))

        # Count turns
        human_count = sum(1 for m in messages if isinstance(m, HumanMessage))

        # Build compact summary
        tools_str = ", ".join(sorted(all_tools)) if all_tools else "none"
        header = f"Recent conversation ({human_count} turns, tools: {tools_str}):"

        # Add abbreviated turn summaries
        lines = [header]
        for summary in turn_tools_summary[-5:]:
            preview = summary.get("query_preview", "")[:50]
            tools = summary.get("tools_used", [])
            tool_str = f" → {', '.join(tools)}" if tools else ""
            lines.append(f"- {preview}...{tool_str}")

        text = "\n".join(lines)

        # Truncate if needed
        if len(text) > max_chars:
            text = text[:max_chars] + "..."

        return FormattedHistory(
            text=text,
            turns_included=min(5, len(turn_tools_summary)),
            turns_dropped=max(0, len(turn_tools_summary) - 5),
            total_chars=len(text),
        )
