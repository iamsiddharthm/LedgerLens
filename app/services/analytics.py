"""Real PostgreSQL analytical queries using CTEs, FILTER, Window Functions & generate_series."""

from __future__ import annotations

import calendar
from datetime import date
from typing import Any

from app.db import display_sql, fetch_all, fetch_one
from app.services.categorizer import MerchantCategorizer


def month_bounds(month_key: str) -> tuple[date, date]:
    """Return sargable [start_date, next_month_start_date) bounds so B-tree indexes stay active."""
    year_s, mon_s = month_key.split("-")
    year, mon = int(year_s), int(mon_s)
    start = date(year, mon, 1)
    end = date(year + 1, 1, 1) if mon == 12 else date(year, mon + 1, 1)
    return start, end


def prev_month_key(month_key: str) -> str:
    year_s, mon_s = month_key.split("-")
    year, mon = int(year_s), int(mon_s)
    return f"{year - 1}-12" if mon == 1 else f"{year}-{mon - 1:02d}"


def load_categorizer_from_db() -> MerchantCategorizer:
    cats, _ = fetch_all(
        "SELECT id, name, slug, color_hex, monthly_budget, is_income FROM categories ORDER BY id"
    )
    rules, _ = fetch_all(
        """
        SELECT r.id, r.category_id, r.pattern, r.match_type, r.priority, r.is_active,
               c.slug AS category_slug
        FROM category_rules r
        INNER JOIN categories c ON c.id = r.category_id
        WHERE r.is_active = TRUE
        ORDER BY r.priority ASC, r.id ASC
        """
    )
    return MerchantCategorizer(rules=rules, categories_by_id={int(c["id"]): c for c in cats})


# ---------------------------------------------------------------------------
# PostgreSQL Analytical Query Definitions (surfaced in UI SQL Inspector & EXPLAIN)
# ---------------------------------------------------------------------------

SQL_MONTHLY_SUMMARY = """
WITH monthly_base AS (
    SELECT
        TO_CHAR(txn_date, 'YYYY-MM')        AS month_key,
        DATE_TRUNC('month', txn_date)::date AS month_start,
        COALESCE(SUM(amount) FILTER (WHERE direction = 'DEBIT'),  0) AS total_spend,
        COALESCE(SUM(amount) FILTER (WHERE direction = 'CREDIT'), 0) AS total_income,
        COUNT(*) AS total_txns,
        COUNT(*) FILTER (WHERE direction = 'DEBIT') AS debit_count
    FROM transactions
    GROUP BY TO_CHAR(txn_date, 'YYYY-MM'), DATE_TRUNC('month', txn_date)::date
)
SELECT
    month_key,
    month_start,
    total_spend,
    total_income,
    (total_income - total_spend) AS net_cashflow,
    total_txns,
    debit_count,
    LAG(total_spend) OVER (ORDER BY month_start) AS prev_month_spend,
    ROUND(
        CASE
            WHEN LAG(total_spend) OVER (ORDER BY month_start) > 0
            THEN (((total_spend - LAG(total_spend) OVER (ORDER BY month_start))
                   / LAG(total_spend) OVER (ORDER BY month_start)) * 100)::numeric
            ELSE NULL
        END, 2
    ) AS mom_spend_pct,
    ROUND(
        AVG(total_spend) OVER (
            ORDER BY month_start
            ROWS BETWEEN 2 PRECEDING AND CURRENT ROW
        )::numeric, 2
    ) AS rolling_3m_avg_spend
FROM monthly_base
ORDER BY month_start ASC
"""

SQL_CATEGORY_BREAKDOWN_MONTH = """
WITH selected_cat AS (
    SELECT
        c.id AS category_id,
        c.name AS category_name,
        c.slug AS category_slug,
        c.color_hex,
        c.monthly_budget,
        c.is_essential,
        COALESCE(SUM(t.amount), 0) AS total_spend,
        COUNT(t.id) AS txn_count,
        ROUND(COALESCE(AVG(t.amount), 0)::numeric, 2) AS avg_txn
    FROM categories c
    LEFT JOIN transactions t
        ON t.category_id = c.id
       AND t.direction = 'DEBIT'
       AND t.txn_date >= %s
       AND t.txn_date < %s
    WHERE c.is_income = FALSE
    GROUP BY c.id, c.name, c.slug, c.color_hex, c.monthly_budget, c.is_essential
),
prev_cat AS (
    SELECT category_id, SUM(amount) AS prev_spend
    FROM transactions
    WHERE direction = 'DEBIT'
      AND txn_date >= %s
      AND txn_date < %s
    GROUP BY category_id
)
SELECT
    sc.category_id,
    sc.category_name,
    sc.category_slug,
    sc.color_hex,
    sc.monthly_budget,
    sc.is_essential,
    sc.total_spend,
    sc.txn_count,
    sc.avg_txn,
    ROUND(
        ((sc.total_spend / NULLIF(SUM(sc.total_spend) OVER (), 0)) * 100)::numeric,
        2
    ) AS share_pct,
    ROUND(
        CASE WHEN sc.monthly_budget > 0
             THEN ((sc.total_spend / sc.monthly_budget) * 100)::numeric
             ELSE NULL END,
        1
    ) AS budget_used_pct,
    COALESCE(pc.prev_spend, 0) AS prev_month_spend,
    ROUND(
        CASE WHEN COALESCE(pc.prev_spend, 0) > 0
             THEN (((sc.total_spend - pc.prev_spend) / pc.prev_spend) * 100)::numeric
             ELSE NULL END,
        1
    ) AS mom_pct
FROM selected_cat sc
LEFT JOIN prev_cat pc ON pc.category_id = sc.category_id
WHERE sc.total_spend > 0 OR sc.monthly_budget > 0
ORDER BY sc.total_spend DESC, sc.monthly_budget DESC
"""

SQL_CATEGORY_BREAKDOWN_ALL = """
WITH cat_totals AS (
    SELECT
        c.id AS category_id,
        c.name AS category_name,
        c.slug AS category_slug,
        c.color_hex,
        c.monthly_budget,
        c.is_essential,
        SUM(t.amount) AS total_spend,
        COUNT(t.id) AS txn_count,
        ROUND(AVG(t.amount)::numeric, 2) AS avg_txn
    FROM transactions t
    INNER JOIN categories c ON c.id = t.category_id
    WHERE t.direction = 'DEBIT'
    GROUP BY c.id, c.name, c.slug, c.color_hex, c.monthly_budget, c.is_essential
)
SELECT
    category_id, category_name, category_slug, color_hex, monthly_budget, is_essential,
    total_spend, txn_count, avg_txn,
    ROUND(((total_spend / NULLIF(SUM(total_spend) OVER (), 0)) * 100)::numeric, 2) AS share_pct,
    NULL::numeric AS budget_used_pct,
    NULL::numeric AS prev_month_spend,
    NULL::numeric AS mom_pct
FROM cat_totals
ORDER BY total_spend DESC
"""

SQL_DAILY_BURN = """
WITH calendar_days AS (
    SELECT generate_series(%s::date, %s::date, INTERVAL '1 day')::date AS cal_date
),
daily_totals AS (
    SELECT
        txn_date,
        SUM(amount) AS daily_spend,
        COUNT(*) AS txn_count
    FROM transactions
    WHERE direction = 'DEBIT'
      AND txn_date >= %s
      AND txn_date < %s
    GROUP BY txn_date
)
SELECT
    cd.cal_date,
    EXTRACT(DAY FROM cd.cal_date)::int AS day_num,
    COALESCE(dt.daily_spend, 0) AS daily_spend,
    COALESCE(dt.txn_count, 0) AS txn_count,
    SUM(COALESCE(dt.daily_spend, 0)) OVER (
        ORDER BY cd.cal_date
        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
    ) AS cumulative_spend
FROM calendar_days cd
LEFT JOIN daily_totals dt ON dt.txn_date = cd.cal_date
ORDER BY cd.cal_date ASC
"""

SQL_WEEKDAY_PATTERN = """
SELECT
    EXTRACT(ISODOW FROM txn_date)::int AS dow_num,
    TO_CHAR(txn_date, 'FMDay') AS day_name,
    SUM(amount) AS total_spend,
    COUNT(*) AS txn_count,
    ROUND(AVG(amount)::numeric, 2) AS avg_txn
FROM transactions
WHERE direction = 'DEBIT'
  {date_filter}
GROUP BY EXTRACT(ISODOW FROM txn_date), TO_CHAR(txn_date, 'FMDay')
ORDER BY dow_num ASC
"""

SQL_TOP_MERCHANTS = """
SELECT
    t.merchant_name,
    (ARRAY_AGG(c.name ORDER BY t.txn_date DESC, t.id DESC))[1] AS category_name,
    (ARRAY_AGG(c.color_hex ORDER BY t.txn_date DESC, t.id DESC))[1] AS color_hex,
    COUNT(*) AS txn_count,
    SUM(t.amount) AS total_spend,
    ROUND(AVG(t.amount)::numeric, 2) AS avg_spend,
    MAX(t.txn_date) AS last_paid_date,
    ROUND(
        ((SUM(t.amount) / NULLIF(SUM(SUM(t.amount)) OVER (), 0)) * 100)::numeric,
        2
    ) AS share_pct
FROM transactions t
INNER JOIN categories c ON c.id = t.category_id
WHERE t.direction = 'DEBIT'
  {date_filter}
GROUP BY t.merchant_name
ORDER BY total_spend DESC
LIMIT %s
"""

SQL_PAYMENT_MODE_MIX = """
SELECT
    payment_mode,
    COUNT(*) AS txn_count,
    SUM(amount) AS total_spend,
    ROUND(((SUM(amount) / NULLIF(SUM(SUM(amount)) OVER (), 0)) * 100)::numeric, 2) AS share_pct
FROM transactions
WHERE direction = 'DEBIT'
  {date_filter}
GROUP BY payment_mode
ORDER BY total_spend DESC
"""


def get_available_months() -> list[str]:
    rows, _ = fetch_all(
        """
        SELECT DISTINCT TO_CHAR(txn_date, 'YYYY-MM') AS month_key
        FROM transactions
        ORDER BY month_key DESC
        """
    )
    return [r["month_key"] for r in rows]


def get_monthly_summary() -> dict[str, Any]:
    rows, ms = fetch_all(SQL_MONTHLY_SUMMARY)
    return {"months": rows, "query_ms": ms, "sql": display_sql(SQL_MONTHLY_SUMMARY)}


def get_category_breakdown(month: str | None = None) -> dict[str, Any]:
    if month:
        start, end = month_bounds(month)
        p_start, p_end = month_bounds(prev_month_key(month))
        rows, ms = fetch_all(SQL_CATEGORY_BREAKDOWN_MONTH, (start, end, p_start, p_end))
        used_sql = SQL_CATEGORY_BREAKDOWN_MONTH
    else:
        rows, ms = fetch_all(SQL_CATEGORY_BREAKDOWN_ALL)
        used_sql = SQL_CATEGORY_BREAKDOWN_ALL
    return {"month": month, "categories": rows, "query_ms": ms, "sql": display_sql(used_sql)}


def get_daily_burn(month: str) -> dict[str, Any]:
    start, end = month_bounds(month)
    last_day = calendar.monthrange(start.year, start.month)[1]
    end_inclusive = date(start.year, start.month, last_day)
    rows, ms = fetch_all(SQL_DAILY_BURN, (start, end_inclusive, start, end))
    budget_row = fetch_one(
        "SELECT COALESCE(SUM(monthly_budget), 0) AS total_budget FROM categories WHERE is_income = FALSE"
    )
    total_budget = float(budget_row["total_budget"]) if budget_row else 0.0
    for r in rows:
        r["budget_pace"] = round(total_budget * (int(r["day_num"]) / last_day), 2)
    return {
        "month": month,
        "days_in_month": last_day,
        "monthly_budget_total": total_budget,
        "days": rows,
        "query_ms": ms,
        "sql": display_sql(SQL_DAILY_BURN),
    }


def get_weekday_pattern(month: str | None = None) -> dict[str, Any]:
    if month:
        start, end = month_bounds(month)
        sql = SQL_WEEKDAY_PATTERN.format(date_filter="AND txn_date >= %s AND txn_date < %s")
        rows, ms = fetch_all(sql, (start, end))
    else:
        sql = SQL_WEEKDAY_PATTERN.format(date_filter="")
        rows, ms = fetch_all(sql)
    return {"weekdays": rows, "query_ms": ms, "sql": display_sql(sql)}


def get_top_merchants(month: str | None = None, limit: int = 10) -> dict[str, Any]:
    if month:
        start, end = month_bounds(month)
        sql = SQL_TOP_MERCHANTS.format(date_filter="AND t.txn_date >= %s AND t.txn_date < %s")
        rows, ms = fetch_all(sql, (start, end, limit))
    else:
        sql = SQL_TOP_MERCHANTS.format(date_filter="")
        rows, ms = fetch_all(sql, (limit,))
    return {"merchants": rows, "query_ms": ms, "sql": display_sql(sql)}


def get_payment_modes(month: str | None = None) -> dict[str, Any]:
    if month:
        start, end = month_bounds(month)
        sql = SQL_PAYMENT_MODE_MIX.format(date_filter="AND txn_date >= %s AND txn_date < %s")
        rows, ms = fetch_all(sql, (start, end))
    else:
        sql = SQL_PAYMENT_MODE_MIX.format(date_filter="")
        rows, ms = fetch_all(sql)
    return {"modes": rows, "query_ms": ms, "sql": display_sql(sql)}


def get_kpi_overview(month: str | None = None) -> dict[str, Any]:
    monthly = get_monthly_summary()["months"]
    available_months = [m["month_key"] for m in reversed(monthly)]
    active_month = month if month else (available_months[0] if available_months else None)

    if month:
        selected = next((m for m in monthly if m["month_key"] == month), None)
        total_spend = float(selected["total_spend"]) if selected else 0.0
        total_income = float(selected["total_income"]) if selected else 0.0
        txns = int(selected["total_txns"]) if selected else 0
        mom_pct = selected["mom_spend_pct"] if selected else None
        prev_spend = selected["prev_month_spend"] if selected else None
    elif monthly:
        total_spend = round(sum(float(m["total_spend"]) for m in monthly), 2)
        total_income = round(sum(float(m["total_income"]) for m in monthly), 2)
        txns = sum(int(m["total_txns"]) for m in monthly)
        latest = monthly[-1]
        mom_pct = latest["mom_spend_pct"]
        prev_spend = latest["prev_month_spend"]
    else:
        total_spend = 0.0
        total_income = 0.0
        txns = 0
        mom_pct = None
        prev_spend = None

    budget_row = fetch_one(
        "SELECT COALESCE(SUM(monthly_budget), 0) AS total_budget FROM categories WHERE is_income = FALSE"
    )
    monthly_budget = float(budget_row["total_budget"]) if budget_row else 0.0

    sub_row = fetch_one(
        """
        SELECT
            COUNT(*) AS active_count,
            COALESCE(SUM(
                CASE cadence
                    WHEN 'WEEKLY'    THEN avg_amount * 4.3333
                    WHEN 'MONTHLY'   THEN avg_amount
                    WHEN 'QUARTERLY' THEN avg_amount / 3
                    WHEN 'YEARLY'    THEN avg_amount / 12
                END
            ), 0) AS monthly_recurring_cost
        FROM subscriptions
        WHERE status IN ('ACTIVE', 'CONFIRMED')
        """
    )

    savings_rate = round(((total_income - total_spend) / total_income) * 100, 1) if total_income > 0 else None

    return {
        "active_month": active_month,
        "scope": month or "all",
        "available_months": available_months,
        "total_spend": round(total_spend, 2),
        "total_income": round(total_income, 2),
        "net_cashflow": round(total_income - total_spend, 2),
        "savings_rate_pct": savings_rate,
        "txn_count": txns,
        "mom_spend_pct": mom_pct,
        "prev_month_spend": prev_spend,
        "monthly_budget": round(monthly_budget, 2),
        "budget_used_pct": round((total_spend / monthly_budget) * 100, 1) if (month and monthly_budget > 0) else None,
        "active_subscriptions": int(sub_row["active_count"]) if sub_row else 0,
        "monthly_recurring_cost": round(float(sub_row["monthly_recurring_cost"]), 2) if sub_row else 0.0,
    }


def get_explain_target(query_id: str, month: str | None = None) -> tuple[str, tuple[Any, ...]]:
    """Return (sql, params) for safe read-only EXPLAIN (FORMAT JSON) execution."""
    from app.services.anomalies import SQL_CATEGORY_SPIKES, SQL_DUPLICATE_DEBITS, SQL_MERCHANT_SURGES
    from app.services.subscriptions import SQL_DETECT_SUBSCRIPTIONS

    effective_month = month
    if not effective_month:
        months = get_available_months()
        effective_month = months[0] if months else date.today().strftime("%Y-%m")
    start, end = month_bounds(effective_month)
    p_start, p_end = month_bounds(prev_month_key(effective_month))
    last_day = calendar.monthrange(start.year, start.month)[1]
    end_inc = date(start.year, start.month, last_day)

    if query_id == "monthly_summary":
        return SQL_MONTHLY_SUMMARY, ()
    if query_id == "category_breakdown":
        return SQL_CATEGORY_BREAKDOWN_MONTH, (start, end, p_start, p_end)
    if query_id == "daily_burn":
        return SQL_DAILY_BURN, (start, end_inc, start, end)
    if query_id == "top_merchants":
        return SQL_TOP_MERCHANTS.format(date_filter="AND t.txn_date >= %s AND t.txn_date < %s"), (start, end, 10)
    if query_id == "recurring_candidates":
        return SQL_DETECT_SUBSCRIPTIONS, ()
    if query_id == "category_spikes":
        return SQL_CATEGORY_SPIKES, ()
    if query_id == "merchant_surges":
        return SQL_MERCHANT_SURGES, ()
    if query_id == "duplicate_debits":
        return SQL_DUPLICATE_DEBITS, ()
    raise ValueError(f"Unsupported query_id: {query_id}")
