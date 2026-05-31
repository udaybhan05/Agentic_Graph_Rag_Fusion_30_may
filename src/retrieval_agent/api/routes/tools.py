"""Tools API routes.

Provides endpoints for listing and querying available tools.

AG-UI Protocol Integration:
    The /tools/agui endpoint exports tools in AG-UI protocol format
    for consumption by CopilotKit and other AG-UI compatible frontends.
"""

from typing import Any

import structlog
from fastapi import APIRouter, HTTPException

from ...tools import ToolCategory, get_tool_registry
from ...tools.registry.registry import export_tools_for_agui

logger = structlog.get_logger()

router = APIRouter(prefix="/glass-box/tools", tags=["tools"])


@router.get("")
async def list_tools() -> dict[str, Any]:
    """List all available tools for the frontend.

    Returns:
        Dictionary with tools list and categories
    """
    registry = get_tool_registry()
    tools = registry.list_all()

    visible = [t for t in tools if t.is_visible_to_frontend]
    categories = sorted({t.category.value for t in visible})

    return {
        "tools": [tool.to_dict() for tool in visible],
        "categories": categories,
        "count": len(visible),
    }


@router.get("/agui")
async def list_tools_agui_format() -> dict[str, Any]:
    """List all tools in AG-UI protocol format.

    Exports tools in the format expected by CopilotKit and other
    AG-UI compatible frontends.

    AG-UI Tool Format:
        Each tool includes:
        - name: Tool identifier
        - description: When to use this tool
        - parameters: JSON Schema for tool parameters

    Returns:
        Dictionary with tools in AG-UI format
    """
    agui_tools = export_tools_for_agui()

    return {
        "tools": agui_tools,
        "count": len(agui_tools),
        "format": "ag-ui-protocol",
    }


@router.get("/by-category/{category}")
async def list_tools_by_category(category: str) -> dict[str, Any]:
    """List tools in a specific category.

    Args:
        category: Category name (retrieval, web_search, utility)

    Returns:
        Dictionary with filtered tools list
    """
    registry = get_tool_registry()

    try:
        cat_enum = ToolCategory(category)
        tools = registry.list_by_category(cat_enum)
        return {
            "category": category,
            "tools": [tool.to_dict() for tool in tools],
            "count": len(tools),
        }
    except ValueError as e:
        raise HTTPException(status_code=404, detail=f"Unknown category: {category}") from e


@router.get("/{tool_id}")
async def get_tool_details(tool_id: str) -> dict[str, Any]:
    """Get details for a specific tool.

    Args:
        tool_id: The unique tool identifier

    Returns:
        Tool details or error if not found
    """
    registry = get_tool_registry()
    registered = registry.get(tool_id)

    if registered is None:
        raise HTTPException(status_code=404, detail=f"Tool not found: {tool_id}")

    schema = None
    if (
        registered.tool is not None
        and hasattr(registered.tool, "args_schema")
        and registered.tool.args_schema
    ):
        schema = registered.tool.args_schema.model_json_schema()

    return {
        "tool": registered.metadata.to_dict(),
        "schema": schema,
    }
