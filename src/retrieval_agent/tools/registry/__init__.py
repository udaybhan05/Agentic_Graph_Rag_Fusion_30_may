"""Tool Registry - Central registry for all available tools.

Provides:
- ToolMetadata: Display/config metadata for frontend
- ToolCategory: Categorization enum (retrieval, web_search, utility)
- ToolRegistry: Central registry mapping tool IDs to BaseTool instances
- get_tool_registry(): Global singleton accessor
"""

from .models import RegisteredTool, ToolCategory, ToolMetadata
from .registry import ToolRegistry, get_tool_registry, reset_tool_registry

__all__ = [
    "ToolCategory",
    "ToolMetadata",
    "RegisteredTool",
    "ToolRegistry",
    "get_tool_registry",
    "reset_tool_registry",
]
