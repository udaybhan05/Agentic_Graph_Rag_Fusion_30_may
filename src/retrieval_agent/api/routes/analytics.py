"""Analytics endpoints backed by conversation_metadata JSONB."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import structlog
from fastapi import APIRouter, Header, HTTPException, Query, status
from pydantic import BaseModel, Field

from ...core.config import get_settings
from ..metadata_pool import query_metadata

router = APIRouter(prefix="/internal/analytics", tags=["analytics"])
logger = structlog.get_logger()

_DEFAULT_HOURS = 24
_MAX_HOURS = 24 * 30
_DEFAULT_BUCKET_MINUTES = 60
_MAX_BUCKET_MINUTES = 24 * 60


class AnalyticsSummary(BaseModel):
    total_runs: int = 0
    active_conversations: int = 0
    active_users: int = 0
    success_rate: float = 0.0
    error_runs: int = 0
    avg_latency_ms: float = 0.0
    p95_latency_ms: float = 0.0
    avg_tokens: float = 0.0
    total_tokens: int = 0
    avg_confidence_score: float = 0.0
    avg_tool_rounds: float = 0.0
    avg_source_count: float = 0.0
    # Spec 022 — cost aggregates
    total_cost_usd: float = 0.0
    avg_cost_per_request_usd: float = 0.0
    cost_tracked_requests: int = 0


class AnalyticsBreakdownItem(BaseModel):
    key: str
    count: int
    percentage: float


class AnalyticsTimelinePoint(BaseModel):
    bucket_start: str
    runs: int
    avg_latency_ms: float
    p95_latency_ms: float
    avg_confidence_score: float
    total_tokens: int
    cost_usd: float = 0.0


class CostByDimension(BaseModel):
    """Cost aggregated by a single dimension (provider or model)."""

    label: str
    cost_usd: float = 0.0
    invocation_count: int = 0
    pct_of_total: float = 0.0


class AnalyticsResponse(BaseModel):
    hours: int
    bucket_minutes: int
    generated_at: str
    summary: AnalyticsSummary
    confidence_breakdown: list[AnalyticsBreakdownItem] = Field(default_factory=list)
    intent_breakdown: list[AnalyticsBreakdownItem] = Field(default_factory=list)
    model_breakdown: list[AnalyticsBreakdownItem] = Field(default_factory=list)
    timeline: list[AnalyticsTimelinePoint] = Field(default_factory=list)
    # Spec 022 — cost breakdowns
    cost_by_provider: list[CostByDimension] = Field(default_factory=list)
    cost_by_model: list[CostByDimension] = Field(default_factory=list)
    cost_by_node: list[CostByDimension] = Field(default_factory=list)


def _as_float(value: Any) -> float:
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _as_int(value: Any) -> int:
    if value is None:
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _runs_cte() -> str:
    return """
    WITH runs AS (
        SELECT
            cm.conversation_id,
            cm.user_id,
            (run->>'timestamp')::timestamptz AS ts,
            COALESCE((run->>'total_latency_ms')::double precision, 0) AS latency_ms,
            COALESCE((run->>'total_tokens')::double precision, 0) AS total_tokens,
            COALESCE((run->>'confidence_score')::double precision, 0) AS confidence_score,
            COALESCE((run->>'tool_rounds')::double precision, 0) AS tool_rounds,
            COALESCE((run->>'source_count')::double precision, 0) AS source_count,
            COALESCE((run->>'had_errors')::boolean, false) AS had_errors,
            COALESCE(NULLIF(run->>'confidence', ''), 'unknown') AS confidence,
            COALESCE(NULLIF(run->>'intent_type', ''), 'unknown') AS intent_type,
            COALESCE(NULLIF(run->>'model_id', ''), 'unknown') AS model_id
        FROM conversation_metadata cm
        CROSS JOIN LATERAL jsonb_array_elements(
            COALESCE(cm.metadata #> '{analytics,runs}', '[]'::jsonb)
        ) run
        WHERE (%s = '' OR cm.user_id = %s)
          AND (run->>'timestamp')::timestamptz >= NOW() - (%s || ' hours')::interval
    )
    """


def _normalize_breakdown_rows(
    rows: Any,
    key_field: str,
    total_runs: int,
) -> list[AnalyticsBreakdownItem]:
    if not isinstance(rows, list):
        return []

    total = max(total_runs, 1)
    items: list[AnalyticsBreakdownItem] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        count = _as_int(row.get("count"))
        items.append(
            AnalyticsBreakdownItem(
                key=str(row.get(key_field, "unknown")),
                count=count,
                percentage=(count / total) * 100.0,
            )
        )
    return items


def _normalize_timeline_rows(
    rows: Any,
    cost_by_bucket: dict[str, float] | None = None,
) -> list[AnalyticsTimelinePoint]:
    if not isinstance(rows, list):
        return []

    costs = cost_by_bucket or {}
    timeline: list[AnalyticsTimelinePoint] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        bucket = row.get("bucket_start")
        bucket_start = str(bucket) if bucket is not None else ""
        timeline.append(
            AnalyticsTimelinePoint(
                bucket_start=bucket_start,
                runs=_as_int(row.get("runs")),
                avg_latency_ms=_as_float(row.get("avg_latency_ms")),
                p95_latency_ms=_as_float(row.get("p95_latency_ms")),
                avg_confidence_score=_as_float(row.get("avg_confidence_score")),
                total_tokens=_as_int(row.get("total_tokens")),
                cost_usd=costs.get(bucket_start, 0.0),
            )
        )
    return timeline


@router.get("", response_model=AnalyticsResponse)
async def get_analytics(
    user_id: str = Query(default="", description="Optional user-id filter"),
    hours: int = Query(default=_DEFAULT_HOURS, ge=1, le=_MAX_HOURS),
    bucket_minutes: int = Query(
        default=_DEFAULT_BUCKET_MINUTES,
        ge=1,
        le=_MAX_BUCKET_MINUTES,
        description="Timeline bucket size in minutes",
    ),
    proxy_secret: str | None = Header(default=None, alias="X-Proxy-Secret"),
) -> AnalyticsResponse:
    """Aggregate agent analytics from persisted execution metadata."""
    settings = get_settings()
    configured_secret = settings.knowledge_base.proxy_secret.strip()
    if not user_id and configured_secret and proxy_secret != configured_secret:
        logger.warning(
            "analytics_global_scope_forbidden",
            reason="missing_or_invalid_proxy_secret",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Global analytics access requires a valid internal secret.",
        )

    base_params: tuple[Any, ...] = (user_id, user_id, str(hours))
    bucket_seconds = bucket_minutes * 60

    rows = await query_metadata(
        _runs_cte()
        + """
        , summary AS (
            SELECT
                COUNT(*) AS total_runs,
                COUNT(DISTINCT conversation_id) AS active_conversations,
                COUNT(DISTINCT user_id) AS active_users,
                AVG(latency_ms) AS avg_latency_ms,
                COALESCE(
                    PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY latency_ms),
                    0
                ) AS p95_latency_ms,
                AVG(total_tokens) AS avg_tokens,
                COALESCE(SUM(total_tokens), 0) AS total_tokens,
                AVG(confidence_score) AS avg_confidence_score,
                COALESCE(SUM(CASE WHEN had_errors THEN 1 ELSE 0 END), 0) AS error_runs,
                AVG(CASE WHEN had_errors THEN 0 ELSE 1 END) AS success_rate,
                AVG(tool_rounds) AS avg_tool_rounds,
                AVG(source_count) AS avg_source_count
            FROM runs
        ),
        confidence AS (
            SELECT confidence, COUNT(*) AS count
            FROM runs
            GROUP BY confidence
            ORDER BY count DESC
        ),
        intent AS (
            SELECT intent_type, COUNT(*) AS count
            FROM runs
            GROUP BY intent_type
            ORDER BY count DESC
        ),
        model AS (
            SELECT model_id, COUNT(*) AS count
            FROM runs
            GROUP BY model_id
            ORDER BY count DESC
            LIMIT 10
        ),
        timeline AS (
            SELECT
                to_timestamp(
                    floor(extract(epoch from ts) / %s) * %s
                ) AT TIME ZONE 'UTC' AS bucket_start,
                COUNT(*) AS runs,
                AVG(latency_ms) AS avg_latency_ms,
                COALESCE(
                    PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY latency_ms),
                    0
                ) AS p95_latency_ms,
                AVG(confidence_score) AS avg_confidence_score,
                COALESCE(SUM(total_tokens), 0) AS total_tokens
            FROM runs
            GROUP BY bucket_start
            ORDER BY bucket_start
        )
        SELECT
            COALESCE((SELECT row_to_json(summary)::jsonb FROM summary), '{}'::jsonb) AS summary,
            COALESCE(
                (
                    SELECT jsonb_agg(
                        jsonb_build_object('confidence', confidence, 'count', count)
                        ORDER BY count DESC
                    )
                    FROM confidence
                ),
                '[]'::jsonb
            ) AS confidence_rows,
            COALESCE(
                (
                    SELECT jsonb_agg(
                        jsonb_build_object('intent_type', intent_type, 'count', count)
                        ORDER BY count DESC
                    )
                    FROM intent
                ),
                '[]'::jsonb
            ) AS intent_rows,
            COALESCE(
                (
                    SELECT jsonb_agg(
                        jsonb_build_object('model_id', model_id, 'count', count)
                        ORDER BY count DESC
                    )
                    FROM model
                ),
                '[]'::jsonb
            ) AS model_rows,
            COALESCE(
                (
                    SELECT jsonb_agg(
                        jsonb_build_object(
                            'bucket_start', to_char(bucket_start, 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                            'runs', runs,
                            'avg_latency_ms', avg_latency_ms,
                            'p95_latency_ms', p95_latency_ms,
                            'avg_confidence_score', avg_confidence_score,
                            'total_tokens', total_tokens
                        )
                        ORDER BY bucket_start
                    )
                    FROM timeline
                ),
                '[]'::jsonb
            ) AS timeline_rows
        """,
        base_params + (bucket_seconds, bucket_seconds),
    )

    merged_row = rows[0] if rows else {}
    summary_row = merged_row.get("summary", {})
    if not isinstance(summary_row, dict):
        summary_row = {}

    summary = AnalyticsSummary(
        total_runs=_as_int(summary_row.get("total_runs")),
        active_conversations=_as_int(summary_row.get("active_conversations")),
        active_users=_as_int(summary_row.get("active_users")),
        success_rate=_as_float(summary_row.get("success_rate")),
        error_runs=_as_int(summary_row.get("error_runs")),
        avg_latency_ms=_as_float(summary_row.get("avg_latency_ms")),
        p95_latency_ms=_as_float(summary_row.get("p95_latency_ms")),
        avg_tokens=_as_float(summary_row.get("avg_tokens")),
        total_tokens=_as_int(summary_row.get("total_tokens")),
        avg_confidence_score=_as_float(summary_row.get("avg_confidence_score")),
        avg_tool_rounds=_as_float(summary_row.get("avg_tool_rounds")),
        avg_source_count=_as_float(summary_row.get("avg_source_count")),
    )

    confidence_rows = merged_row.get("confidence_rows", [])
    intent_rows = merged_row.get("intent_rows", [])
    model_rows = merged_row.get("model_rows", [])
    timeline_rows = merged_row.get("timeline_rows", [])

    # --- Spec 022: cost aggregates from cost_records (single CTE) ---
    cost_by_provider: list[CostByDimension] = []
    cost_by_model: list[CostByDimension] = []
    cost_by_node: list[CostByDimension] = []
    cost_timeline_map: dict[str, float] = {}
    try:
        cost_params = (user_id, user_id, str(hours), bucket_seconds, bucket_seconds)
        cost_rows = await query_metadata(
            """
            WITH cost_window AS (
                SELECT * FROM cost_records
                WHERE (%s = '' OR user_id = %s)
                  AND created_at >= NOW() - (%s || ' hours')::interval
            ),
            cs AS (
                SELECT COALESCE(SUM(cost_usd), 0)::float AS total_cost_usd,
                       COUNT(DISTINCT correlation_id) AS cost_tracked_requests
                FROM cost_window
            ),
            cp AS (
                SELECT provider AS label,
                       COALESCE(SUM(cost_usd), 0)::float AS cost_usd,
                       COUNT(*) AS invocation_count
                FROM cost_window GROUP BY provider ORDER BY cost_usd DESC
            ),
            cm AS (
                SELECT model AS label,
                       COALESCE(SUM(cost_usd), 0)::float AS cost_usd,
                       COUNT(*) AS invocation_count
                FROM cost_window GROUP BY model ORDER BY cost_usd DESC LIMIT 10
            ),
            cn AS (
                SELECT node_name AS label,
                       COALESCE(SUM(cost_usd), 0)::float AS cost_usd,
                       COUNT(*) AS invocation_count
                FROM cost_window GROUP BY node_name ORDER BY cost_usd DESC
            ),
            ct AS (
                SELECT to_timestamp(
                           floor(extract(epoch from created_at) / %s) * %s
                       ) AT TIME ZONE 'UTC' AS bucket_start,
                       COALESCE(SUM(cost_usd), 0)::float AS cost_usd
                FROM cost_window GROUP BY bucket_start ORDER BY bucket_start
            )
            SELECT
                COALESCE((SELECT row_to_json(cs)::jsonb FROM cs), '{}'::jsonb)
                    AS cost_summary,
                COALESCE((
                    SELECT jsonb_agg(jsonb_build_object(
                        'label', label, 'cost_usd', cost_usd,
                        'invocation_count', invocation_count
                    ) ORDER BY cost_usd DESC) FROM cp
                ), '[]'::jsonb) AS cost_provider_rows,
                COALESCE((
                    SELECT jsonb_agg(jsonb_build_object(
                        'label', label, 'cost_usd', cost_usd,
                        'invocation_count', invocation_count
                    ) ORDER BY cost_usd DESC) FROM cm
                ), '[]'::jsonb) AS cost_model_rows,
                COALESCE((
                    SELECT jsonb_agg(jsonb_build_object(
                        'label', label, 'cost_usd', cost_usd,
                        'invocation_count', invocation_count
                    ) ORDER BY cost_usd DESC) FROM cn
                ), '[]'::jsonb) AS cost_node_rows,
                COALESCE((
                    SELECT jsonb_agg(jsonb_build_object(
                        'bucket_start', to_char(bucket_start,
                            'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                        'cost_usd', cost_usd
                    ) ORDER BY bucket_start) FROM ct
                ), '[]'::jsonb) AS cost_timeline_rows
            """,
            cost_params,
        )
        cr = cost_rows[0] if cost_rows else {}
        cs = cr.get("cost_summary", {})
        if not isinstance(cs, dict):
            cs = {}
        total_cost = _as_float(cs.get("total_cost_usd"))
        cost_requests = _as_int(cs.get("cost_tracked_requests"))
        summary.total_cost_usd = total_cost
        summary.cost_tracked_requests = cost_requests
        summary.avg_cost_per_request_usd = total_cost / cost_requests if cost_requests > 0 else 0.0

        def _parse_cost_dimension(raw_rows: Any, total: float) -> list[CostByDimension]:
            items: list[CostByDimension] = []
            for r in raw_rows if isinstance(raw_rows, list) else []:
                if not isinstance(r, dict):
                    continue
                c = _as_float(r.get("cost_usd"))
                items.append(
                    CostByDimension(
                        label=str(r.get("label", "")),
                        cost_usd=c,
                        invocation_count=_as_int(r.get("invocation_count")),
                        pct_of_total=(c / total * 100) if total > 0 else 0.0,
                    )
                )
            return items

        cost_by_provider = _parse_cost_dimension(cr.get("cost_provider_rows", []), total_cost)
        cost_by_model = _parse_cost_dimension(cr.get("cost_model_rows", []), total_cost)
        cost_by_node = _parse_cost_dimension(cr.get("cost_node_rows", []), total_cost)

        for tr in cr.get("cost_timeline_rows", []) or []:
            if isinstance(tr, dict) and tr.get("bucket_start"):
                cost_timeline_map[str(tr["bucket_start"])] = _as_float(tr.get("cost_usd"))
    except Exception:
        logger.debug("analytics_cost_query_failed", exc_info=True)

    return AnalyticsResponse(
        hours=hours,
        bucket_minutes=bucket_minutes,
        generated_at=datetime.utcnow().isoformat() + "Z",
        summary=summary,
        confidence_breakdown=_normalize_breakdown_rows(
            confidence_rows,
            "confidence",
            summary.total_runs,
        ),
        intent_breakdown=_normalize_breakdown_rows(
            intent_rows,
            "intent_type",
            summary.total_runs,
        ),
        model_breakdown=_normalize_breakdown_rows(
            model_rows,
            "model_id",
            summary.total_runs,
        ),
        timeline=_normalize_timeline_rows(timeline_rows, cost_by_bucket=cost_timeline_map),
        cost_by_provider=cost_by_provider,
        cost_by_model=cost_by_model,
        cost_by_node=cost_by_node,
    )
