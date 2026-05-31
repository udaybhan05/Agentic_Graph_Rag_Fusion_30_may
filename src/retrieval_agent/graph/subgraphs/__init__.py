"""Subgraph modules for modular graph composition.

Available:
    - agui_wrapper: AG-UI event emission hook for ToolNode

Constants:
    - RESULT_PREVIEW_MAX_LENGTH: Max chars for result preview in events
"""

from .agui_wrapper import agui_tool_wrapper
from .constants import RESULT_PREVIEW_MAX_LENGTH

__all__ = [
    "agui_tool_wrapper",
    "RESULT_PREVIEW_MAX_LENGTH",
]
