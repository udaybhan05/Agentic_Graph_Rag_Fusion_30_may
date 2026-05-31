"""AG-UI event wrapper for native ToolNode integration.

Hooks into LangGraph's ``ToolNode.awrap_tool_call`` to emit custom
events that ``ag-ui-langgraph`` converts to AG-UI protocol events.

Events emitted per tool call:
    - tool_call_start   → UI shows "executing…"
    - tool_call_args    → UI displays the arguments
    - tool_call_end     → UI closes the indicator
    - tool_call_result  → UI shows result preview

With native tool calling the ``tool_call_id`` always comes from the
LLM-generated ``AIMessage.tool_calls``, so no placeholder replacement
is needed.
"""

import json
import time
from collections.abc import Awaitable, Callable

import structlog
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command

from ...tools import get_tool_registry
from .constants import RESULT_PREVIEW_MAX_LENGTH

logger = structlog.get_logger()


async def agui_tool_wrapper(
    request: ToolCallRequest,
    execute: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
) -> ToolMessage | Command:
    """Emit AG-UI lifecycle events around tool execution.

    Passed to ``ToolNode(awrap_tool_call=agui_tool_wrapper)``.

    Args:
        request: Contains ``tool_call`` dict with ``id``, ``name``, ``args``
        execute: Callable that runs the actual tool (provided by ToolNode)

    Returns:
        ToolMessage or Command from the tool execution
    """
    tool_call_id = request.tool_call["id"]
    tool_name = request.tool_call["name"]
    tool_args = request.tool_call["args"]

    # TOOL_CALL_START
    await adispatch_custom_event(
        "tool_call_start",
        {
            "tool_call_id": tool_call_id,
            "tool_call_name": tool_name,
        },
    )

    # TOOL_CALL_ARGS
    await adispatch_custom_event(
        "tool_call_args",
        {
            "tool_call_id": tool_call_id,
            "delta": json.dumps(tool_args),
        },
    )

    # Log tool execution start with args
    args_preview = json.dumps(tool_args, default=str)
    if len(args_preview) > 300:
        args_preview = args_preview[:300] + "..."

    logger.info(
        "tool_executing",
        tool_name=tool_name,
        tool_call_id=tool_call_id[:16],
        args=args_preview,
    )

    # Execute with timing
    start_time = time.monotonic()
    result = await execute(request)
    elapsed_ms = round((time.monotonic() - start_time) * 1000)

    # TOOL_CALL_END
    await adispatch_custom_event(
        "tool_call_end",
        {"tool_call_id": tool_call_id},
    )

    # TOOL_CALL_RESULT
    content_preview = ""
    result_length = 0
    is_error = False

    if isinstance(result, ToolMessage):
        if result.content:
            result_length = len(result.content)
            content_preview = result.content[:RESULT_PREVIEW_MAX_LENGTH]
        # Check if the tool returned an error
        if hasattr(result, "status") and result.status == "error":
            is_error = True

    # Look up registry metadata for enriched event
    category = "unknown"
    display_name = tool_name
    try:
        registered = get_tool_registry().get(tool_name)
        if registered:
            category = registered.metadata.category.value
            display_name = registered.metadata.display_name
    except Exception:
        pass

    await adispatch_custom_event(
        "tool_call_result",
        {
            "tool_call_id": tool_call_id,
            "result": content_preview,
            "latency_ms": elapsed_ms,
            "result_length_chars": result_length,
            "category": category,
            "display_name": display_name,
        },
    )

    # Log tool execution result
    log_fn = logger.warning if is_error else logger.info
    log_fn(
        "tool_complete",
        tool_name=tool_name,
        tool_call_id=tool_call_id[:16],
        elapsed_ms=elapsed_ms,
        result_length=result_length,
        result_preview=content_preview[:200] if content_preview else "(empty)",
        is_error=is_error,
    )

    return result
