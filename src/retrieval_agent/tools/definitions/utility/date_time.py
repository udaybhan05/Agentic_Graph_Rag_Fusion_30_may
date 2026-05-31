"""Date and time tool — structured parameters, no internal LLM call.

The agent provides the IANA timezone directly via native function calling.
No internal LLM extraction needed — the agent LLM is already excellent at
resolving "time in Tokyo" → timezone="Asia/Tokyo" or "Eiffel Tower" →
timezone="Europe/Paris" when given the right parameter schema.

Previous design used an internal LLM call to parse a natural language query
into a timezone string, which added ~1-2s latency and redundant cost.
"""

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import structlog
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

logger = structlog.get_logger()


class DateTimeInput(BaseModel):
    """Input schema for the date/time tool.

    The agent fills these fields via native function calling.
    The field descriptions guide the agent on expected values.
    """

    timezone: str = Field(
        default="UTC",
        description=(
            "IANA timezone identifier (e.g. 'America/New_York', 'Asia/Tokyo', "
            "'Europe/Paris', 'UTC'). Common mappings: EST → America/New_York, "
            "PST → America/Los_Angeles, IST → Asia/Kolkata, GMT → Europe/London. "
            "For landmarks, use the city's timezone (e.g. Eiffel Tower → Europe/Paris)."
        ),
    )


async def _get_datetime(timezone: str = "UTC") -> dict[str, Any]:
    """Get current date, time, and day of week in the specified timezone.

    Args:
        timezone: IANA timezone identifier (e.g. 'Asia/Tokyo', 'UTC')

    Returns:
        Current datetime information including date, time, day, timezone
    """
    try:
        tz = ZoneInfo(timezone)
        now = datetime.now(tz)

        logger.debug("datetime_tool_success", timezone=timezone)

        return {
            "datetime": now.isoformat(),
            "date": now.strftime("%Y-%m-%d"),
            "time": now.strftime("%H:%M:%S"),
            "day_of_week": now.strftime("%A"),
            "timezone": timezone,
            "utc_offset": now.strftime("%z"),
        }

    except Exception as e:
        logger.warning("datetime_tool_error", error=str(e), timezone=timezone)
        return {
            "error": f"Invalid timezone '{timezone}'. Use IANA format like 'America/New_York'.",
            "timezone": timezone,
        }


get_current_datetime_tool = StructuredTool.from_function(
    coroutine=_get_datetime,
    name="date_time",
    description=(
        "Get the current date, time, day of week, and UTC offset for any timezone. "
        "WHEN TO USE: any question about current date, time, day of week, or "
        "timezone conversions. Also call proactively when you need today's date "
        "before another tool call (e.g. searching for 'news from today'). "
        "Provide the IANA timezone directly (e.g. 'Asia/Tokyo', 'America/New_York')."
    ),
    args_schema=DateTimeInput,
)
