"""SQL retrieval tool – queries structured data via AKB's text-to-SQL pipeline.

Factory creates a ``StructuredTool`` that calls AKB's
``POST /api/v1/sql-retrieval/query`` endpoint.  The endpoint accepts a
natural-language question and returns SQL results through a tiered
resolution strategy (template → builder → LLM generator → unsupported).

The LLM provides only the ``query`` string via native function calling.
All routing parameters (``knowledge_base``, ``strategy_name``) are
closed over by the factory from configuration.

No internal LLM calls – this is a pure HTTP proxy.

Results are formatted as structured text so the agent LLM can
synthesize them into a conversational response.
"""

import json
import re
from typing import Any

import httpx
import structlog
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from ....core.correlation import CORRELATION_HEADER, get_correlation_id

logger = structlog.get_logger()


class SQLRetrievalInput(BaseModel):
    """Input schema for the SQL retrieval tool.

    The LLM fills ``query`` via native function calling.
    """

    query: str = Field(
        description="Natural language question about rates, talent pools, or market data"
    )


_SQL_LIKE_PATTERN = re.compile(
    r"\b(select|insert|update|delete|drop|truncate|create|alter|from|where|join|group\s+by|order\s+by|limit|match|return)\b|;",
    re.IGNORECASE,
)


def _format_tabular_results(rows: list[dict[str, Any]], max_rows: int = 50) -> str:
    """Format SQL result rows as a pipe-delimited table.

    Args:
        rows: List of result dictionaries from the SQL query
        max_rows: Safety cap on displayed rows

    Returns:
        Pipe-delimited table string, or empty string if no rows
    """
    if not rows:
        return ""

    display_rows = rows[:max_rows]
    columns = list(display_rows[0].keys())

    col_widths = {col: len(str(col)) for col in columns}
    for row in display_rows:
        for col in columns:
            col_widths[col] = max(col_widths[col], len(str(row.get(col, ""))))

    header = "| " + " | ".join(str(col).ljust(col_widths[col]) for col in columns) + " |"
    separator = "|-" + "-|-".join("-" * col_widths[col] for col in columns) + "-|"

    lines = [header, separator]
    for row in display_rows:
        line = (
            "| "
            + " | ".join(str(row.get(col, "")).ljust(col_widths[col]) for col in columns)
            + " |"
        )
        lines.append(line)

    if len(rows) > max_rows:
        lines.append(f"\n[… showing {max_rows} of {len(rows)} rows]")

    return "\n".join(lines)


def _format_response(data: dict[str, Any]) -> str:
    """Format the AKB SQL retrieval response as structured text.

    Args:
        data: Parsed JSON response from AKB's sql-retrieval endpoint

    Returns:
        Formatted string for the agent LLM to synthesize
    """
    parts: list[str] = []

    metadata = data.get("metadata", {}) if isinstance(data.get("metadata"), dict) else {}
    resolution = data.get(
        "resolution_method",
        data.get("method", metadata.get("resolution_path", "unknown")),
    )
    confidence = data.get("confidence", 0.0)
    sql_query = data.get("sql_query", metadata.get("query_executed", ""))
    answer = data.get("answer", "")
    results = data.get("results", [])
    row_count = data.get(
        "row_count",
        metadata.get("total_results", len(results) if isinstance(results, list) else 0),
    )

    if sql_query:
        parts.append(f"SQL Query: {sql_query}")
    parts.append(f"Resolution: {resolution}")
    parts.append(f"Confidence: {confidence}")
    parts.append(f"Row Count: {row_count}")

    if isinstance(results, list) and results:
        table = _format_tabular_results(results)
        if table:
            parts.append(f"\nResults:\n{table}")
    elif row_count == 0:
        parts.append(
            "\n⚠️ The query executed successfully but returned 0 rows. "
            "The knowledge base has no matching data for this specific query."
        )

    if answer:
        parts.append(f"\nAnswer: {answer}")

    return "\n".join(parts)


def _looks_like_sql(query: str) -> bool:
    """Best-effort guard to keep the tool in NL->SQL mode."""
    return bool(_SQL_LIKE_PATTERN.search(query or ""))


def create_sql_retrieval_tool(
    base_url: str,
    knowledge_base: str,
    strategy_name: str,
    description: str = "Query structured rate data using natural language.",
    tool_name: str = "rates_sql",
) -> BaseTool:
    """Create an SQL retrieval tool for a specific AKB knowledge base.

    Args:
        base_url: Base URL of the AKB instance (or proxy)
        knowledge_base: AKB knowledge base identifier (e.g. ``emagine_rates``)
        strategy_name: AKB strategy name (e.g. ``emagine_default``)
        description: Tool description for the agent LLM
        tool_name: Exposed function name for this tool instance

    Returns:
        A StructuredTool ready for registration
    """

    async def _query(query: str) -> str:
        """Send a natural-language question to AKB's SQL retrieval pipeline."""
        if _looks_like_sql(query):
            logger.info("sql_retrieval_rejected_sql_like_input", query=query[:120])
            return json.dumps(
                {
                    "status": "invalid_input",
                    "message": (
                        "This SQL search tool expects a natural-language question, not raw SQL. "
                        "Rewrite the request in plain English, for example: "
                        "'Show average market rate for Backend Java Developer in NL in 2025.'"
                    ),
                    "grounding_note": (
                        "NO DATA RETURNED. Reformulate as natural language; do not send SQL syntax."
                    ),
                }
            )

        logger.info(
            "sql_retrieval_call",
            query=query[:80],
            knowledge_base=knowledge_base,
            strategy_name=strategy_name,
        )

        primary_body = {"query": query}
        legacy_body = {
            "question": query,
            "knowledge_base": knowledge_base,
            "strategy_name": strategy_name,
        }

        headers: dict[str, str] = {}
        try:
            from ....core.config import get_settings

            settings = get_settings()
            sql_cfg = settings.tools.sql_retrieval
            timeout = sql_cfg.timeout_seconds

            proxy_secret = settings.knowledge_base.proxy_secret
            if proxy_secret:
                headers["X-Proxy-Secret"] = proxy_secret
                headers["X-DeepBE-Secret"] = proxy_secret
        except (ImportError, AttributeError):
            timeout = 30.0

        headers[CORRELATION_HEADER] = get_correlation_id()

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                primary_resp = await client.post(
                    f"{base_url}/api/v1/retrieval/sql-search",
                    json=primary_body,
                    headers=headers if headers else None,
                )

                # Prefer primary endpoint. Fall back to legacy only when missing.
                if primary_resp.status_code == 404:
                    legacy_resp = await client.post(
                        f"{base_url}/api/v1/sql-retrieval/query",
                        json=legacy_body,
                        headers=headers if headers else None,
                    )
                    legacy_resp.raise_for_status()
                    data = legacy_resp.json()
                else:
                    primary_resp.raise_for_status()
                    data = primary_resp.json()

        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            detail = exc.response.text[:200]

            if status in (400, 422):
                try:
                    err_data = exc.response.json()
                    msg = err_data.get("detail") or err_data.get("message") or detail
                except Exception:
                    msg = detail
                logger.info("sql_retrieval_unsupported", query=query[:80], message=msg)
                return json.dumps(
                    {
                        "status": "no_data",
                        "results": [],
                        "message": msg,
                        "grounding_note": (
                            "NO DATA RETURNED. The knowledge base has no matching data "
                            "or the question could not be translated to SQL. Do NOT "
                            "fabricate data — inform the user that no data was found."
                        ),
                    }
                )

            logger.error("sql_retrieval_http_error", status=status, detail=detail)
            return json.dumps({"error": f"SQL retrieval API error: {status}", "detail": detail})

        except httpx.RequestError as exc:
            logger.error("sql_retrieval_connection_error", error=str(exc))
            return json.dumps({"error": f"SQL retrieval connection error: {type(exc).__name__}"})

        if not isinstance(data, dict):
            logger.error("sql_retrieval_unexpected_response", type=type(data).__name__)
            return json.dumps({"error": "Unexpected response format from SQL retrieval API"})

        try:
            from ....graph.cost_tracking import capture_akb_usage

            capture_akb_usage(data, tool_name="sql_search")
        except Exception:  # noqa: BLE001
            logger.debug("akb_cost_capture_failed", tool="sql_search", exc_info=True)

        status_field = data.get("status", "")
        if status_field == "unsupported":
            msg = data.get("message", data.get("answer", "This question is not supported."))
            logger.info("sql_retrieval_unsupported", query=query[:80], message=msg)
            return json.dumps(
                {
                    "status": "no_data",
                    "results": [],
                    "message": msg,
                    "grounding_note": (
                        "NO DATA RETURNED. Do NOT fabricate data — inform the user "
                        "that no matching data was found in their knowledge base."
                    ),
                }
            )

        if status_field == "error":
            msg = data.get("message", data.get("error", "Unknown SQL retrieval error"))
            logger.warning("sql_retrieval_error_response", query=query[:80], message=msg)
            return json.dumps({"error": msg})

        formatted = _format_response(data)

        logger.info(
            "sql_retrieval_result",
            resolution=data.get("resolution_method", data.get("method", "unknown")),
            confidence=data.get("confidence", 0.0),
            row_count=data.get("row_count", 0),
        )

        return formatted

    return StructuredTool.from_function(
        coroutine=_query,
        name=tool_name,
        description=description,
        args_schema=SQLRetrievalInput,
    )
