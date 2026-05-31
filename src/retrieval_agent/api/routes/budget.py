"""Budget status endpoint — ``GET /api/glass-box/budget``.

Returns the calling user's monthly spend vs. their role-based budget
limit, with a per-provider-model cost breakdown.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

import structlog
from fastapi import APIRouter, HTTPException, Query

from ..models import BudgetStatusResponse, ModelCostBreakdown

logger = structlog.get_logger()

router = APIRouter(prefix="/glass-box", tags=["glass-box", "budget"])

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


@router.get("/budget", response_model=BudgetStatusResponse)
async def get_budget_status(
    user_id: str = Query(..., description="User ID (forwarded by GBBE from JWT)"),
    role: str = Query(..., description="User role (forwarded by GBBE from JWT)"),
    month: str | None = Query(
        None,
        description="Month to query (YYYY-MM). Defaults to current UTC month.",
    ),
) -> BudgetStatusResponse:
    """Return budget status for a user in a given month."""
    # Default to current UTC month
    if month is None:
        month = datetime.now(UTC).strftime("%Y-%m")

    if not _MONTH_RE.match(month):
        raise HTTPException(
            status_code=400, detail=f"Invalid month format: {month!r}. Use YYYY-MM."
        )

    # Resolve budget for role
    from ...graph.cost_tracking import resolve_budget_for_role

    budget_usd = resolve_budget_for_role(role)

    # Query spend from Postgres
    try:
        from ..cost_persistence import query_monthly_spend

        rows = await query_monthly_spend(user_id, month)
    except Exception as exc:
        logger.warning("budget_query_failed", error=str(exc)[:200], user_id=user_id)
        raise HTTPException(
            status_code=503,
            detail="Cost tracking database unavailable",
        ) from exc

    spent_usd = sum(r.get("cost_usd", 0.0) for r in rows)
    breakdown = [
        ModelCostBreakdown(
            provider=r.get("provider", ""),
            model=r.get("model", ""),
            cost_usd=r.get("cost_usd", 0.0),
            input_tokens=r.get("input_tokens", 0),
            output_tokens=r.get("output_tokens", 0),
            invocation_count=r.get("invocation_count", 0),
        )
        for r in rows
    ]

    remaining_usd = (budget_usd - spent_usd) if budget_usd is not None else None
    utilization = (
        (spent_usd / budget_usd * 100) if budget_usd is not None and budget_usd > 0 else None
    )

    return BudgetStatusResponse(
        user_id=user_id,
        role=role,
        month=month,
        spent_usd=round(spent_usd, 6),
        budget_usd=budget_usd,
        remaining_usd=round(remaining_usd, 6) if remaining_usd is not None else None,
        budget_utilization_pct=round(utilization, 2) if utilization is not None else None,
        breakdown=breakdown,
    )
