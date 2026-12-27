"""Analytics endpoints serving real PostgreSQL aggregations, window functions & EXPLAIN."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException, Query

from app.db import display_sql, explain_query
from app.schemas import ExplainRequest
from app.services import analytics as svc

router = APIRouter(prefix="/api/analytics", tags=["analytics"])


@router.get("/overview")
def overview(month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$")):
    return svc.get_kpi_overview(month)


@router.get("/monthly")
def monthly_summary():
    return svc.get_monthly_summary()


@router.get("/categories")
def category_breakdown(month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$")):
    return svc.get_category_breakdown(month)


@router.get("/daily-burn")
def daily_burn(month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$")):
    target = month
    if not target:
        months = svc.get_available_months()
        target = months[0] if months else date.today().strftime("%Y-%m")
    return svc.get_daily_burn(target)


@router.get("/weekdays")
def weekday_pattern(month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$")):
    return svc.get_weekday_pattern(month)


@router.get("/top-merchants")
def top_merchants(
    month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$"),
    limit: int = Query(10, ge=3, le=30),
):
    return svc.get_top_merchants(month, limit=limit)


@router.get("/payment-modes")
def payment_modes(month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$")):
    return svc.get_payment_modes(month)


@router.post("/explain")
def explain_sql(payload: ExplainRequest):
    try:
        sql, params = svc.get_explain_target(payload.query_id, payload.month)
        plan = explain_query(sql, params)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "query_id": payload.query_id,
        "sql": display_sql(sql),
        "plan": plan,
    }
