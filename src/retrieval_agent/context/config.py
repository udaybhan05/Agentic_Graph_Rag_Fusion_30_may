"""Context management configuration.

Provides configurable limits for:
- Tool history retention (which tools were used in previous turns)
- Tool results retention (actual retrieval content from previous turns)
- Message history formatting

Tool history is cheap (just names) so we keep more turns.
Tool results are expensive (full content) so we keep fewer turns.
"""

from dataclasses import dataclass
from functools import lru_cache

from ..core.config import get_settings


@dataclass(frozen=True)
class ContextConfig:
    """Configuration for context management.

    Attributes:
        max_tool_history_turns: How many turns of tool usage to remember
            (just the tool names, not results). Default: 10
        max_tool_results_turns: How many turns of full tool results to keep.
            Only the most recent N turns keep full results. Default: 1 (current only)
        max_message_history_turns: How many turns of Q+A to include in prompts.
            Default: 5
        max_chars_per_message: Truncate individual messages beyond this.
            Default: 300
        max_chars_per_result: Truncate individual tool results beyond this.
            Default: 1000
        max_total_context_chars: Total context limit for LLM.
            Default: 15000
        include_dropped_summary: Whether to show "[Earlier: Turns 1-N...]" for dropped turns.
            Default: True
    """

    # Tool history (cheap - just tool names)
    max_tool_history_turns: int = 10

    # Tool results (expensive - full content)
    max_tool_results_turns: int = 1  # Only current turn by default

    # Message history
    max_message_history_turns: int = 5
    max_chars_per_message: int = 300

    # Result content limits
    max_chars_per_result: int = 1000
    max_total_context_chars: int = 15000

    # Formatting options
    include_dropped_summary: bool = True


@lru_cache(maxsize=1)
def get_context_config() -> ContextConfig:
    """Get context configuration from settings.

    Reads from configs/settings.yaml under the 'context' key.
    Falls back to defaults if not configured.

    Returns:
        ContextConfig with values from settings or defaults
    """
    settings = get_settings()

    # Try to get context-specific settings, fall back to generation settings
    gen_settings = settings.generation

    return ContextConfig(
        max_tool_history_turns=getattr(gen_settings, "max_tool_history_turns", 10),
        max_tool_results_turns=getattr(gen_settings, "max_tool_results_turns", 1),
        max_message_history_turns=getattr(gen_settings, "generate_max_turns", 5),
        max_chars_per_message=300,
        max_chars_per_result=getattr(gen_settings, "max_chars_per_result", 1000),
        max_total_context_chars=getattr(gen_settings, "max_total_context", 15000),
        include_dropped_summary=True,
    )


def clear_context_config_cache() -> None:
    """Clear the cached context config. Useful for testing."""
    get_context_config.cache_clear()
