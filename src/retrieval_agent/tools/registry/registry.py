"""Tool Registry - Central registry for all available tools.

Provides singleton access to registered tools with filtering
by ID, category, and enabled status.

AG-UI Protocol Integration:
    The export_tools_for_agui() function exports tools in the AG-UI protocol
    format (ag_ui.core.Tool) for frontend consumption via CopilotKit.
"""

import threading
from typing import Any

import structlog
from langchain_core.tools import BaseTool

from .models import RegisteredTool, ToolCategory, ToolMetadata

logger = structlog.get_logger()

# Global singleton (thread-safe via _registry_lock)
_registry: "ToolRegistry | None" = None
_registry_lock = threading.Lock()


class ToolRegistry:
    """Central registry for all available tools.

    Manages tool registration, lookup, and filtering. Tools are registered
    at startup from configuration and can be queried by ID or category.

    Thread-safe for read operations after initialization.
    """

    def __init__(self) -> None:
        """Initialize an empty registry."""
        self._tools: dict[str, RegisteredTool] = {}
        self._initialized = False

    def register(self, tool: BaseTool, metadata: ToolMetadata) -> None:
        """Register a tool with its metadata.

        Args:
            tool: The LangChain BaseTool instance
            metadata: Display/config metadata for the frontend
        """
        existing = self._tools.get(metadata.id)
        if existing is not None:
            if existing.tool is None:
                # Upgrade metadata-only → real tool (e.g. config reload with key now set)
                self._tools[metadata.id] = RegisteredTool(tool=tool, metadata=metadata)
                logger.info("tool_upgraded_from_metadata_only", tool_id=metadata.id)
                return
            logger.warning("tool_already_registered", tool_id=metadata.id)
            return

        self._tools[metadata.id] = RegisteredTool(tool=tool, metadata=metadata)
        logger.debug("tool_registered", tool_id=metadata.id, category=metadata.category.value)

    def register_metadata_only(self, metadata: ToolMetadata) -> None:
        """Register metadata without a runnable tool.

        Used for tools that should be visible in the API listing (so the
        FE knows they exist) but are not executable on this deployment
        (e.g. Tavily tools when TAVILY_API_KEY is not set).

        Args:
            metadata: Display/config metadata for the frontend
        """
        existing = self._tools.get(metadata.id)
        if existing is not None:
            if existing.tool is not None:
                # Real tool already registered — don't downgrade to metadata-only
                logger.warning(
                    "tool_already_registered_with_instance",
                    tool_id=metadata.id,
                )
                return
            logger.warning("tool_already_registered", tool_id=metadata.id)
            return

        self._tools[metadata.id] = RegisteredTool(tool=None, metadata=metadata)
        logger.debug(
            "tool_metadata_registered",
            tool_id=metadata.id,
            category=metadata.category.value,
        )

    def get(self, tool_id: str) -> RegisteredTool | None:
        """Get a registered tool by ID.

        Args:
            tool_id: The unique tool identifier

        Returns:
            RegisteredTool if found, None otherwise
        """
        return self._tools.get(tool_id)

    def get_tool(self, tool_id: str) -> BaseTool | None:
        """Get just the BaseTool instance by ID.

        Args:
            tool_id: The unique tool identifier

        Returns:
            BaseTool if found, None otherwise
        """
        registered = self._tools.get(tool_id)
        return registered.tool if registered else None

    def get_tools(self, tool_ids: list[str]) -> list[BaseTool]:
        """Get BaseTool instances for given IDs (for execution).

        Skips unknown IDs and metadata-only entries (tool is None).

        Args:
            tool_ids: List of tool IDs to retrieve

        Returns:
            List of BaseTool instances
        """
        return [
            self._tools[tid].tool
            for tid in tool_ids
            if tid in self._tools and self._tools[tid].tool is not None
        ]

    def get_enabled(self, enabled_ids: list[str]) -> list[RegisteredTool]:
        """Get tools that are in the enabled list.

        Args:
            enabled_ids: List of tool IDs that are enabled

        Returns:
            List of RegisteredTool for enabled tools
        """
        return [self._tools[tid] for tid in enabled_ids if tid in self._tools]

    def get_enabled_metadata(self, enabled_ids: list[str]) -> list[ToolMetadata]:
        """Get metadata for enabled tools.

        Args:
            enabled_ids: List of tool IDs that are enabled

        Returns:
            List of ToolMetadata for enabled tools
        """
        return [self._tools[tid].metadata for tid in enabled_ids if tid in self._tools]

    def list_all(self) -> list[ToolMetadata]:
        """List all tool metadata (for frontend).

        Returns:
            List of all registered tool metadata
        """
        return [rt.metadata for rt in self._tools.values()]

    def list_by_category(self, category: ToolCategory) -> list[ToolMetadata]:
        """List tools in a category.

        Args:
            category: The category to filter by

        Returns:
            List of ToolMetadata in the category
        """
        return [rt.metadata for rt in self._tools.values() if rt.metadata.category == category]

    def list_ids(self) -> list[str]:
        """List all registered tool IDs.

        Returns:
            List of tool IDs
        """
        return list(self._tools.keys())

    def drop(self, tool_id: str) -> bool:
        """Remove a registered tool by id.

        Returns ``True`` if a tool was removed, ``False`` if the id was
        absent. Used by catalog-driven integrations (Thinky Actions) to
        unbind a tool when its source descriptor disappears at the next
        catalog refresh.

        Not exposed via the AG-UI tools endpoint — callers that add tools
        after ``mark_initialized()`` need to own their consistency story
        (e.g. logging the event, reacting to a listener).
        """
        return self._tools.pop(tool_id, None) is not None

    def is_registered(self, tool_id: str) -> bool:
        """Check if a tool is registered (including metadata-only).

        Args:
            tool_id: The tool ID to check

        Returns:
            True if registered, False otherwise
        """
        return tool_id in self._tools

    def is_executable(self, tool_id: str) -> bool:
        """Check if a tool is registered AND has a runnable BaseTool instance.

        Distinguishes "not registered" and "registered but metadata-only"
        from "fully executable".

        Args:
            tool_id: The tool ID to check

        Returns:
            True only if the tool has a non-None BaseTool
        """
        registered = self._tools.get(tool_id)
        return registered is not None and registered.tool is not None

    def validate_tool_ids(self, tool_ids: list[str]) -> tuple[list[str], list[str], list[str]]:
        """Validate a list of tool IDs against registered tools.

        Returns three buckets so callers can distinguish unknown IDs
        from tools that are registered but not executable (metadata-only).

        Args:
            tool_ids: List of tool IDs to validate

        Returns:
            Tuple of (executable_ids, unavailable_ids, unknown_ids)
        """
        executable: list[str] = []
        unavailable: list[str] = []
        unknown: list[str] = []

        for tid in tool_ids:
            entry = self._tools.get(tid)
            if entry is None:
                unknown.append(tid)
            elif entry.tool is None:
                unavailable.append(tid)
            else:
                executable.append(tid)

        return executable, unavailable, unknown

    def count(self) -> int:
        """Get the number of registered tools."""
        return len(self._tools)

    def mark_initialized(self) -> None:
        """Mark the registry as fully initialized."""
        self._initialized = True
        logger.info("tool_registry_initialized", tool_count=self.count())

    @property
    def is_initialized(self) -> bool:
        """Check if the registry has been initialized."""
        return self._initialized


def get_tool_registry() -> ToolRegistry:
    """Get the global tool registry singleton.

    The registry is lazily initialized on first access.
    Tools are loaded from configuration.  Thread-safe via double-checked
    locking.

    Returns:
        The global ToolRegistry instance
    """
    global _registry
    if _registry is not None:
        return _registry
    with _registry_lock:
        if _registry is None:  # double-check after acquiring lock
            reg = ToolRegistry()
            from .loader import load_tools

            load_tools(reg)
            reg.mark_initialized()
            _registry = reg
    return _registry


def reset_tool_registry() -> None:
    """Reset the global registry (for testing)."""
    global _registry
    _registry = None


def export_tools_for_agui(tool_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Export tools in AG-UI protocol format for frontend consumption.

    Converts registered tools to the AG-UI Tool format expected by CopilotKit
    and other AG-UI compatible frontends.

    AG-UI Tool Format:
        {
            "name": str,           # Tool identifier
            "description": str,    # When to use this tool
            "parameters": {        # JSON Schema for parameters
                "type": "object",
                "properties": {...},
                "required": [...]
            }
        }

    Args:
        tool_ids: Optional list of tool IDs to export. If None, exports all.

    Returns:
        List of tools in AG-UI format
    """
    registry = get_tool_registry()

    if tool_ids:
        metadata_list = registry.get_enabled_metadata(tool_ids)
        tools_to_export = [(meta.id, registry.get(meta.id)) for meta in metadata_list]
    else:
        tools_to_export = [(meta.id, registry.get(meta.id)) for meta in registry.list_all()]

    agui_tools: list[dict[str, Any]] = []
    for tool_id, registered in tools_to_export:
        if registered is None or registered.tool is None:
            continue

        # Get JSON schema from LangChain tool's args_schema
        parameters: dict[str, Any] = {"type": "object", "properties": {}}
        if hasattr(registered.tool, "args_schema") and registered.tool.args_schema:
            try:
                parameters = registered.tool.args_schema.model_json_schema()
            except Exception:
                pass

        agui_tools.append(
            {
                "name": tool_id,
                "description": registered.metadata.description,
                "parameters": parameters,
            }
        )

    return agui_tools
