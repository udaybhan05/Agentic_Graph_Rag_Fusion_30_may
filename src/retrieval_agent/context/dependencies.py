"""Context management singletons.

Singletons are separate from api/dependencies.py to avoid circular imports
(graph/nodes → api → graph). Context components don't need FastAPI infrastructure.
"""

from .config import get_context_config
from .history_formatter import HistoryFormatter
from .result_manager import ResultManager
from .turn_tracker import TurnTracker


class _Container:
    """Singleton container for context management resources."""

    turn_tracker: TurnTracker | None = None
    history_formatter: HistoryFormatter | None = None
    result_manager: ResultManager | None = None


_container = _Container()


def get_turn_tracker() -> TurnTracker:
    """Get or create TurnTracker singleton."""
    if _container.turn_tracker is None:
        _container.turn_tracker = TurnTracker(get_context_config())
    return _container.turn_tracker


def get_history_formatter() -> HistoryFormatter:
    """Get or create HistoryFormatter singleton."""
    if _container.history_formatter is None:
        _container.history_formatter = HistoryFormatter(get_context_config())
    return _container.history_formatter


def get_result_manager() -> ResultManager:
    """Get or create ResultManager singleton."""
    if _container.result_manager is None:
        _container.result_manager = ResultManager(get_context_config())
    return _container.result_manager


def reset_context_singletons() -> None:
    """Reset all context singletons. Useful for testing."""
    _container.turn_tracker = None
    _container.history_formatter = None
    _container.result_manager = None
