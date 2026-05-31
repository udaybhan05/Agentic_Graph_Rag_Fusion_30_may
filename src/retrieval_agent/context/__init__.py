"""Context management module for multi-turn conversation handling.

This module provides SoC-based context management:
- TurnTracker: Detects turn boundaries and manages turn state
- HistoryFormatter: Formats conversation history with tool annotations
- ResultManager: Manages accumulated results with configurable retention
- ContextConfig: Configuration for all context-related settings

Design Principles:
- Separation of Concerns: Each component handles one responsibility
- DRY: Common logic extracted into reusable functions
- Configurable: All limits are configurable via settings
- Scalable: Easy to extend with new formatting strategies or retention policies

Singletons:
- Use get_turn_tracker(), get_history_formatter(), get_result_manager()
- These are in context/dependencies.py to avoid circular imports
"""

from .config import ContextConfig, get_context_config
from .dependencies import (
    get_history_formatter,
    get_result_manager,
    get_turn_tracker,
    reset_context_singletons,
)
from .history_formatter import HistoryFormatter
from .result_manager import ResultManager
from .turn_tracker import TurnTracker

__all__ = [
    # Config
    "ContextConfig",
    "get_context_config",
    # Components
    "TurnTracker",
    "HistoryFormatter",
    "ResultManager",
    # Singletons
    "get_turn_tracker",
    "get_history_formatter",
    "get_result_manager",
    "reset_context_singletons",
]
