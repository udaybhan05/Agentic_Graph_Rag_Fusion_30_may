"""Result management for multi-turn context.

Manages accumulated results across iterations, prunes old results based on
max_tool_results_turns config, and formats results for LLM context.
"""

from dataclasses import dataclass
from typing import Any

import structlog

from .config import ContextConfig, get_context_config

logger = structlog.get_logger()


@dataclass
class FormattedResults:
    """Result of formatting accumulated results.

    Attributes:
        text: The formatted results string
        result_count: Number of results included
        truncated_count: Number of results truncated
        total_chars: Total character count
    """

    text: str
    result_count: int
    truncated_count: int
    total_chars: int


class ResultManager:
    """Manages accumulated results for LLM context.

    Provides methods to:
    - Add results from current iteration
    - Prune results based on retention policy
    - Format results for LLM prompts
    """

    def __init__(self, config: ContextConfig | None = None):
        """Initialize with optional config override."""
        self.config = config or get_context_config()

    def _extract_content(self, result: dict[str, Any]) -> str:
        """Extract content string from a result dict."""
        # Try common content fields
        for field in ("content", "text", "raw_content", "answer"):
            if field in result and result[field]:
                content = result[field]
                return content if isinstance(content, str) else str(content)
        return ""

    def _extract_source(self, result: dict[str, Any]) -> str:
        """Extract source identifier from a result dict."""
        # Try common source fields
        for field in ("source", "source_tool", "tool", "type"):
            if field in result and result[field]:
                return str(result[field])
        return "unknown"

    def _extract_score(self, result: dict[str, Any]) -> float:
        """Extract relevance score from a result dict."""
        for field in ("score", "relevance", "relevance_score", "rrf_score"):
            if field in result:
                try:
                    return float(result[field])
                except (ValueError, TypeError):
                    pass
        return 0.0

    def merge_results(
        self,
        existing: list[dict[str, Any]],
        new_results: list[dict[str, Any]],
        max_results: int = 20,
    ) -> list[dict[str, Any]]:
        """Merge new results into existing accumulated results.

        Deduplicates by ID and limits total count.

        Args:
            existing: Previously accumulated results
            new_results: New results to add
            max_results: Maximum results to keep

        Returns:
            Merged and deduplicated results list
        """
        # Build ID set for deduplication
        seen_ids: set[str] = set()
        merged = []

        # Add existing first (preserves order)
        for result in existing:
            result_id = result.get("id", "")
            if result_id and result_id not in seen_ids:
                seen_ids.add(result_id)
                merged.append(result)
            elif not result_id:
                # No ID - add anyway
                merged.append(result)

        # Add new results
        for result in new_results:
            result_id = result.get("id", "")
            if result_id and result_id not in seen_ids:
                seen_ids.add(result_id)
                merged.append(result)
            elif not result_id:
                merged.append(result)

        # Limit total
        if len(merged) > max_results:
            merged = merged[:max_results]

        return merged

    def format_for_context(
        self,
        results: list[dict[str, Any]],
        max_chars_per_result: int | None = None,
        max_total_chars: int | None = None,
    ) -> FormattedResults:
        """Format results for inclusion in LLM context.

        Args:
            results: List of result dicts
            max_chars_per_result: Override per-result limit
            max_total_chars: Override total limit

        Returns:
            FormattedResults with the formatted text
        """
        max_per = max_chars_per_result or self.config.max_chars_per_result
        max_total = max_total_chars or self.config.max_total_context_chars

        if not results:
            return FormattedResults(
                text="[No context available]",
                result_count=0,
                truncated_count=0,
                total_chars=21,
            )

        items = []
        total_chars = 0
        truncated = 0

        for i, result in enumerate(results, 1):
            source = self._extract_source(result)
            score = self._extract_score(result)
            content = self._extract_content(result)

            # Truncate individual result
            if len(content) > max_per:
                content = content[:max_per] + "... [truncated]"
                truncated += 1

            # Format the item
            formatted = f"[{i}] Source: {source} (relevance: {score:.2f})\n{content}"

            # Check total limit
            if total_chars + len(formatted) > max_total:
                remaining = len(results) - i + 1
                items.append(f"[{i}+] ... {remaining} more results truncated for context limit")
                truncated += remaining
                break

            items.append(formatted)
            total_chars += len(formatted) + 2  # +2 for separator

        text = "\n\n".join(items)
        return FormattedResults(
            text=text,
            result_count=len(results),
            truncated_count=truncated,
            total_chars=len(text),
        )

    def should_include_results(
        self,
        current_turn: int,
        result_turn: int,
    ) -> bool:
        """Check if results from a given turn should be included.

        Based on max_tool_results_turns configuration.

        Args:
            current_turn: The current turn number
            result_turn: The turn the results are from

        Returns:
            True if results should be included, False otherwise
        """
        turns_back = current_turn - result_turn
        return turns_back < self.config.max_tool_results_turns

    def prune_by_turn(
        self,
        results_by_turn: dict[int, list[dict[str, Any]]],
        current_turn: int,
    ) -> list[dict[str, Any]]:
        """Prune results to only include recent turns.

        Args:
            results_by_turn: Results grouped by turn number
            current_turn: The current turn number

        Returns:
            Flattened list of results from recent turns only
        """
        retained = []
        for turn_num, turn_results in sorted(results_by_turn.items()):
            if self.should_include_results(current_turn, turn_num):
                retained.extend(turn_results)
            else:
                logger.debug(
                    "result_manager_pruned",
                    turn_num=turn_num,
                    result_count=len(turn_results),
                    reason="exceeds_max_tool_results_turns",
                )
        return retained
