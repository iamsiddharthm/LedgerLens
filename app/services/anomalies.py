"""Unusual spending spike & duplicate debit detector using PostgreSQL window functions.

Three complementary SQL anomaly detectors:
  1. Category Peer Outlier (algebraic leave-one-out z-score so a huge spike doesn't mask itself!)
  2. Merchant Historical Surge (current debit vs merchant's own prior rolling average)
  3. Potential Duplicate Debit (same merchant & exact amount within 1 day, >= ₹200)
Plus:
  4. Category Monthly Surge (month total vs trailing 3-month category average)
"""

from __future__ import annotations

from typing import Any

from app.db import display_sql, execute_write, fetch_all

# Leave-one-out algebraic mean & population stddev inside pure PostgreSQL SQL!
SQL_CATEGORY_SPIKES = """
WITH cat_window AS (
    SELECT
        t.id AS transaction_id,
        t.txn_date,
        t.merchant_name,
        t.raw_description,
        t.payment_mode,
        t.amount,
        t.category_id,
        c.name AS category_name,
        c.color_hex,
        COUNT(*) OVER (PARTITION BY t.category_id) AS cat_n,
        SUM(t.amount) OVER (PARTITION BY t.category_id)::double precision AS cat_sum,
        SUM(t.amount * t.amount) OVER (PARTITION BY t.category_id)::double precision AS cat_sum_sq,
        CASE WHEN ad.id IS NOT NULL THEN 1 ELSE 0 END AS is_dismissed,
        ad.reason AS dismiss_reason
    FROM transactions t
    INNER JOIN categories c ON c.id = t.category_id
    LEFT JOIN anomaly_dismissals ad ON ad.transaction_id = t.id
    WHERE t.direction = 'DEBIT'
      AND c.slug NOT IN ('rent-housing', 'salary-income')
),
loo_scored AS (
    SELECT
        *,
        (cat_sum - amount::double precision) / NULLIF(cat_n - 1, 0) AS loo_mean,
        SQRT(
            GREATEST(
                0::double precision,
                ((cat_sum_sq - POWER(amount::double precision, 2)) / NULLIF(cat_n - 1, 0))
                - POWER((cat_sum - amount::double precision) / NULLIF(cat_n - 1, 0), 2)
            )
        ) AS loo_std
    FROM cat_window
    WHERE cat_n >= 4
)
SELECT
    transaction_id,
    txn_date,
    merchant_name,
    raw_description,
    payment_mode,
    category_id,
    category_name,
    color_hex,
    amount,
    ROUND(loo_mean::numeric, 2) AS baseline_amount,
    ROUND(loo_std::numeric, 2) AS baseline_std,
    ROUND((amount::double precision / NULLIF(loo_mean, 0))::numeric, 2) AS multiplier,
    ROUND(((amount::double precision - loo_mean) / NULLIF(loo_std, 0))::numeric, 2) AS z_score,
    is_dismissed,
    dismiss_reason,
    'CATEGORY_OUTLIER' AS anomaly_type
FROM loo_scored
WHERE loo_mean > 0
  AND loo_std > 0
  AND ((amount::double precision - loo_mean) / loo_std) >= 2.2
  AND amount::double precision >= loo_mean * 1.8
  AND (amount::double precision - loo_mean) >= 500
ORDER BY txn_date DESC, z_score DESC
"""

SQL_MERCHANT_SURGES = """
WITH merchant_hist AS (
    SELECT
        t.id AS transaction_id,
        t.txn_date,
        t.merchant_name,
        t.raw_description,
        t.payment_mode,
        t.amount,
        t.category_id,
        c.name AS category_name,
        c.color_hex,
        COUNT(*) OVER (
            PARTITION BY t.merchant_name
            ORDER BY t.txn_date, t.id
            ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
        ) AS prior_count,
        AVG(t.amount) OVER (
            PARTITION BY t.merchant_name
            ORDER BY t.txn_date, t.id
            ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
        ) AS prior_avg,
        CASE WHEN ad.id IS NOT NULL THEN 1 ELSE 0 END AS is_dismissed,
        ad.reason AS dismiss_reason
    FROM transactions t
    INNER JOIN categories c ON c.id = t.category_id
    LEFT JOIN anomaly_dismissals ad ON ad.transaction_id = t.id
    WHERE t.direction = 'DEBIT'
)
SELECT
    transaction_id,
    txn_date,
    merchant_name,
    raw_description,
    payment_mode,
    category_id,
    category_name,
    color_hex,
    amount,
    ROUND(prior_avg::numeric, 2) AS baseline_amount,
    NULL::numeric AS baseline_std,
    ROUND((amount / NULLIF(prior_avg, 0))::numeric, 2) AS multiplier,
    NULL::numeric AS z_score,
    prior_count,
    is_dismissed,
    dismiss_reason,
    'MERCHANT_SURGE' AS anomaly_type
FROM merchant_hist
WHERE prior_count >= 2
  AND prior_avg > 0
  AND amount >= prior_avg * 2.0
  AND (amount - prior_avg) >= 400
ORDER BY txn_date DESC, multiplier DESC
"""

SQL_DUPLICATE_DEBITS = """
WITH dup_check AS (
    SELECT
        t.id AS transaction_id,
        t.txn_date,
        t.merchant_name,
        t.raw_description,
        t.payment_mode,
        t.amount,
        t.category_id,
        c.name AS category_name,
        c.color_hex,
        LAG(t.txn_date) OVER (
            PARTITION BY t.merchant_name, t.amount
            ORDER BY t.txn_date, t.id
        ) AS prev_date,
        LAG(t.id) OVER (
            PARTITION BY t.merchant_name, t.amount
            ORDER BY t.txn_date, t.id
        ) AS prev_txn_id,
        CASE WHEN ad.id IS NOT NULL THEN 1 ELSE 0 END AS is_dismissed,
        ad.reason AS dismiss_reason
    FROM transactions t
    INNER JOIN categories c ON c.id = t.category_id
    LEFT JOIN anomaly_dismissals ad ON ad.transaction_id = t.id
    WHERE t.direction = 'DEBIT'
      AND t.amount >= 200
)
SELECT
    transaction_id,
    prev_txn_id,
    txn_date,
    prev_date,
    (txn_date - prev_date) AS days_apart,
    merchant_name,
    raw_description,
    payment_mode,
    category_id,
    category_name,
    color_hex,
    amount,
    amount AS baseline_amount,
    NULL::numeric AS baseline_std,
    2.0::numeric AS multiplier,
    NULL::numeric AS z_score,
    is_dismissed,
    dismiss_reason,
    'DUPLICATE_DEBIT' AS anomaly_type
FROM dup_check
WHERE prev_date IS NOT NULL
  AND (txn_date - prev_date) <= 1
ORDER BY txn_date DESC, amount DESC
"""

SQL_CATEGORY_MONTH_SURGES = """
WITH cat_monthly AS (
    SELECT
        TO_CHAR(t.txn_date, 'YYYY-MM') AS month_key,
        t.category_id,
        c.name AS category_name,
        c.color_hex,
        SUM(t.amount) AS month_spend,
        COUNT(*) AS txn_count
    FROM transactions t
    INNER JOIN categories c ON c.id = t.category_id
    WHERE t.direction = 'DEBIT'
      AND c.slug NOT IN ('rent-housing', 'salary-income')
    GROUP BY TO_CHAR(t.txn_date, 'YYYY-MM'), t.category_id, c.name, c.color_hex
),
with_trailing AS (
    SELECT
        *,
        COUNT(*) OVER (
            PARTITION BY category_id
            ORDER BY month_key
            ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING
        ) AS prior_months,
        AVG(month_spend) OVER (
            PARTITION BY category_id
            ORDER BY month_key
            ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING
        ) AS trailing_3m_avg
    FROM cat_monthly
)
SELECT
    month_key,
    category_id,
    category_name,
    color_hex,
    month_spend,
    ROUND(trailing_3m_avg::numeric, 2) AS trailing_3m_avg,
    ROUND((month_spend / NULLIF(trailing_3m_avg, 0))::numeric, 2) AS multiplier,
    txn_count
FROM with_trailing
WHERE prior_months >= 2
  AND trailing_3m_avg > 0
  AND month_spend >= trailing_3m_avg * 1.5
  AND (month_spend - trailing_3m_avg) >= 1000
ORDER BY month_key DESC, multiplier DESC
"""


def _build_reason(item: dict[str, Any]) -> str:
    atype = item["anomaly_type"]
    amt = float(item["amount"])
    base = float(item["baseline_amount"] or 0)
    mult = item.get("multiplier")
    if atype == "CATEGORY_OUTLIER":
        z = item.get("z_score")
        return f"₹{amt:,.0f} is {mult}× your {item['category_name']} average (₹{base:,.0f}, z = {z})."
    if atype == "MERCHANT_SURGE":
        n = item.get("prior_count", 0)
        return f"₹{amt:,.0f} at {item['merchant_name']} is {mult}× your prior average across {n} visits (₹{base:,.0f})."
    if atype == "DUPLICATE_DEBIT":
        gap = int(item.get("days_apart") or 0)
        when = "same day" if gap == 0 else "1 day apart"
        return f"Exact repeat charge of ₹{amt:,.0f} at {item['merchant_name']} ({when}, prior txn #{item.get('prev_txn_id')})."
    return "Unusual spending pattern detected."


def get_anomalies(include_dismissed: bool = False, month: str | None = None) -> dict[str, Any]:
    cat_spikes, ms1 = fetch_all(SQL_CATEGORY_SPIKES)
    merch_surges, ms2 = fetch_all(SQL_MERCHANT_SURGES)
    dup_debits, ms3 = fetch_all(SQL_DUPLICATE_DEBITS)
    cat_month_surges, ms4 = fetch_all(SQL_CATEGORY_MONTH_SURGES)

    by_txn: dict[int, dict[str, Any]] = {}
    for bucket in (dup_debits, cat_spikes, merch_surges):
        for row in bucket:
            if month and not str(row["txn_date"]).startswith(month):
                continue
            if not include_dismissed and int(row.get("is_dismissed", 0)) == 1:
                continue
            tid = int(row["transaction_id"])
            if tid not in by_txn:
                entry = dict(row)
                entry["signals"] = [row["anomaly_type"]]
                entry["reason"] = _build_reason(row)
                entry["severity"] = (
                    "HIGH"
                    if (
                        row["anomaly_type"] == "DUPLICATE_DEBIT"
                        or (row.get("z_score") is not None and float(row["z_score"]) >= 3.2)
                        or (row.get("multiplier") is not None and float(row["multiplier"]) >= 3.5)
                    )
                    else "MEDIUM"
                )
                by_txn[tid] = entry
            else:
                if row["anomaly_type"] not in by_txn[tid]["signals"]:
                    by_txn[tid]["signals"].append(row["anomaly_type"])

    alerts = list(by_txn.values())
    alerts.sort(key=lambda x: str(x["txn_date"]), reverse=True)
    alerts.sort(key=lambda x: (0 if x["severity"] == "HIGH" else 1))

    if month:
        cat_month_surges = [s for s in cat_month_surges if s["month_key"] == month]

    return {
        "alerts": alerts,
        "category_month_surges": cat_month_surges,
        "summary": {
            "total_alerts": len(alerts),
            "high_severity": sum(1 for a in alerts if a["severity"] == "HIGH"),
            "category_outliers": sum(1 for a in alerts if "CATEGORY_OUTLIER" in a["signals"]),
            "merchant_surges": sum(1 for a in alerts if "MERCHANT_SURGE" in a["signals"]),
            "duplicate_debits": sum(1 for a in alerts if "DUPLICATE_DEBIT" in a["signals"]),
            "category_month_surges": len(cat_month_surges),
        },
        "query_ms": round(ms1 + ms2 + ms3 + ms4, 2),
        "sql": display_sql(SQL_CATEGORY_SPIKES),
    }


def dismiss_anomaly(transaction_id: int, reason: str | None = None) -> None:
    execute_write(
        """
        INSERT INTO anomaly_dismissals (transaction_id, reason)
        VALUES (%s, %s)
        ON CONFLICT (transaction_id) DO UPDATE SET
            reason = EXCLUDED.reason,
            dismissed_at = NOW()
        """,
        (transaction_id, reason or "Reviewed by user"),
    )


def restore_anomaly(transaction_id: int) -> int:
    affected, _ = execute_write(
        "DELETE FROM anomaly_dismissals WHERE transaction_id = %s",
        (transaction_id,),
    )
    return affected
