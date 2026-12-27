"""Recurring subscription detection powered by PostgreSQL LAG() + STDDEV_POP()."""

from __future__ import annotations

from typing import Any

from app.db import display_sql, execute_write, fetch_all, pool

SQL_DETECT_SUBSCRIPTIONS = """
WITH ordered_debits AS (
    SELECT
        t.id,
        t.merchant_name,
        t.category_id,
        t.txn_date,
        t.amount,
        LAG(t.txn_date) OVER (
            PARTITION BY t.merchant_name
            ORDER BY t.txn_date, t.id
        ) AS prev_date,
        (t.txn_date - LAG(t.txn_date) OVER (
            PARTITION BY t.merchant_name
            ORDER BY t.txn_date, t.id
        )) AS gap_days,
        ROW_NUMBER() OVER (
            PARTITION BY t.merchant_name
            ORDER BY t.txn_date DESC, t.id DESC
        ) AS rn_desc
    FROM transactions t
    WHERE t.direction = 'DEBIT'
),
merchant_stats AS (
    SELECT
        merchant_name,
        MAX(CASE WHEN rn_desc = 1 THEN category_id END) AS category_id,
        MAX(CASE WHEN rn_desc = 1 THEN amount END)      AS last_amount,
        COUNT(*)                                         AS occurrence_count,
        COUNT(gap_days)                                  AS interval_count,
        AVG(gap_days)::numeric                           AS avg_gap_days,
        COALESCE(STDDEV_POP(gap_days), 0)::numeric       AS std_gap_days,
        AVG(amount)::numeric                             AS avg_amount,
        COALESCE(STDDEV_POP(amount), 0)::numeric         AS std_amount,
        MIN(amount)                                      AS min_amount,
        MAX(amount)                                      AS max_amount,
        MIN(txn_date)                                    AS first_paid_date,
        MAX(txn_date)                                    AS last_paid_date
    FROM ordered_debits
    GROUP BY merchant_name
    HAVING COUNT(*) >= 2
)
SELECT
    ms.merchant_name,
    ms.category_id,
    c.name AS category_name,
    c.color_hex,
    CASE
        WHEN ms.avg_gap_days BETWEEN 5.5 AND 8.5   AND ms.occurrence_count >= 3 THEN 'WEEKLY'
        WHEN ms.avg_gap_days BETWEEN 25 AND 35     AND ms.occurrence_count >= 2 THEN 'MONTHLY'
        WHEN ms.avg_gap_days BETWEEN 82 AND 98     AND ms.occurrence_count >= 2 THEN 'QUARTERLY'
        WHEN ms.avg_gap_days BETWEEN 350 AND 380   AND ms.occurrence_count >= 2 THEN 'YEARLY'
    END AS cadence,
    ROUND(ms.avg_amount, 2)                                     AS avg_amount,
    ROUND(ms.last_amount, 2)                                    AS last_amount,
    ROUND(ms.min_amount, 2)                                     AS min_amount,
    ROUND(ms.max_amount, 2)                                     AS max_amount,
    ROUND(ms.avg_gap_days, 2)                                   AS avg_gap_days,
    ROUND(ms.std_gap_days, 2)                                   AS std_gap_days,
    ROUND(ms.std_amount / NULLIF(ms.avg_amount, 0), 4)          AS amount_cv,
    ms.occurrence_count,
    ms.first_paid_date,
    ms.last_paid_date,
    (ms.last_paid_date + ROUND(ms.avg_gap_days)::int)           AS next_expected_date,
    ROUND(LEAST(0.99::numeric, GREATEST(0.35::numeric,
        0.45::numeric
        + LEAST(0.25::numeric, (ms.occurrence_count * 0.04)::numeric)
        + (0.15::numeric * (1 - LEAST(1::numeric, ms.std_gap_days / 7)))
        + (0.15::numeric * (1 - LEAST(1::numeric, (ms.std_amount / NULLIF(ms.avg_amount, 0)) / 0.25)))
    )), 3) AS confidence_score
FROM merchant_stats ms
INNER JOIN categories c ON c.id = ms.category_id
WHERE (
        (ms.avg_gap_days BETWEEN 5.5 AND 8.5   AND ms.occurrence_count >= 3)
     OR (ms.avg_gap_days BETWEEN 25 AND 35     AND ms.occurrence_count >= 2)
     OR (ms.avg_gap_days BETWEEN 82 AND 98     AND ms.occurrence_count >= 2)
     OR (ms.avg_gap_days BETWEEN 350 AND 380   AND ms.occurrence_count >= 2)
  )
  AND (ms.std_amount / NULLIF(ms.avg_amount, 0)) <= 0.25
  AND ms.std_gap_days <= 6.0
ORDER BY ms.avg_amount DESC
"""

SQL_LIST_SUBSCRIPTIONS = """
SELECT
    s.id,
    s.merchant_name,
    s.category_id,
    c.name AS category_name,
    c.color_hex,
    s.cadence,
    s.avg_amount,
    s.last_amount,
    s.min_amount,
    s.max_amount,
    s.avg_gap_days,
    s.occurrence_count,
    s.first_paid_date,
    s.last_paid_date,
    s.next_expected_date,
    (s.next_expected_date - CURRENT_DATE) AS days_until_next,
    s.confidence_score,
    s.status,
    ROUND(
        (CASE s.cadence
            WHEN 'WEEKLY'    THEN s.avg_amount * 4.3333
            WHEN 'MONTHLY'   THEN s.avg_amount
            WHEN 'QUARTERLY' THEN s.avg_amount / 3
            WHEN 'YEARLY'    THEN s.avg_amount / 12
        END)::numeric, 2
    ) AS monthly_equivalent,
    ROUND(
        (CASE s.cadence
            WHEN 'WEEKLY'    THEN s.avg_amount * 52
            WHEN 'MONTHLY'   THEN s.avg_amount * 12
            WHEN 'QUARTERLY' THEN s.avg_amount * 4
            WHEN 'YEARLY'    THEN s.avg_amount
        END)::numeric, 2
    ) AS annual_projection
FROM subscriptions s
INNER JOIN categories c ON c.id = s.category_id
ORDER BY
    array_position(ARRAY['CONFIRMED', 'ACTIVE', 'MISSED', 'DISMISSED'], s.status),
    monthly_equivalent DESC
"""


def detect_and_sync_subscriptions() -> dict[str, Any]:
    """Run PostgreSQL window-function detection and upsert without clobbering user statuses."""
    candidates, elapsed_ms = fetch_all(SQL_DETECT_SUBSCRIPTIONS)

    if candidates:
        upsert_sql = """
        INSERT INTO subscriptions (
            merchant_name, category_id, cadence, avg_amount, last_amount,
            min_amount, max_amount, avg_gap_days, occurrence_count,
            first_paid_date, last_paid_date, next_expected_date, confidence_score, status
        ) VALUES (
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s, %s, 'ACTIVE'
        )
        ON CONFLICT (merchant_name, cadence) DO UPDATE SET
            category_id        = EXCLUDED.category_id,
            avg_amount         = EXCLUDED.avg_amount,
            last_amount        = EXCLUDED.last_amount,
            min_amount         = EXCLUDED.min_amount,
            max_amount         = EXCLUDED.max_amount,
            avg_gap_days       = EXCLUDED.avg_gap_days,
            occurrence_count   = EXCLUDED.occurrence_count,
            first_paid_date    = EXCLUDED.first_paid_date,
            last_paid_date     = EXCLUDED.last_paid_date,
            next_expected_date = EXCLUDED.next_expected_date,
            confidence_score   = EXCLUDED.confidence_score
        """
        with pool.connection() as conn:
            with conn.cursor() as cur:
                for cand in candidates:
                    cur.execute(
                        upsert_sql,
                        (
                            cand["merchant_name"],
                            cand["category_id"],
                            cand["cadence"],
                            cand["avg_amount"],
                            cand["last_amount"],
                            cand["min_amount"],
                            cand["max_amount"],
                            cand["avg_gap_days"],
                            cand["occurrence_count"],
                            cand["first_paid_date"],
                            cand["last_paid_date"],
                            cand["next_expected_date"],
                            cand["confidence_score"],
                        ),
                    )

    result = list_subscriptions()
    result["detected_count"] = len(candidates)
    result["detect_query_ms"] = elapsed_ms
    result["sql"] = display_sql(SQL_DETECT_SUBSCRIPTIONS)
    return result


def list_subscriptions() -> dict[str, Any]:
    rows, elapsed_ms = fetch_all(SQL_LIST_SUBSCRIPTIONS)
    active_rows = [r for r in rows if r["status"] in ("ACTIVE", "CONFIRMED")]
    monthly_total = round(sum(float(r["monthly_equivalent"]) for r in active_rows), 2)
    annual_total = round(sum(float(r["annual_projection"]) for r in active_rows), 2)
    upcoming_7d = [
        r for r in active_rows
        if r["days_until_next"] is not None and 0 <= int(r["days_until_next"]) <= 7
    ]
    return {
        "subscriptions": rows,
        "summary": {
            "total_detected": len(rows),
            "active_count": len(active_rows),
            "dismissed_count": sum(1 for r in rows if r["status"] == "DISMISSED"),
            "monthly_total": monthly_total,
            "annual_total": annual_total,
            "upcoming_7d_count": len(upcoming_7d),
        },
        "query_ms": elapsed_ms,
        "sql": display_sql(SQL_DETECT_SUBSCRIPTIONS),
    }


def update_subscription_status(sub_id: int, status: str) -> int:
    affected, _ = execute_write("UPDATE subscriptions SET status = %s WHERE id = %s", (status, sub_id))
    return affected
