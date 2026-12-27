-- ============================================================================
-- Reusable PostgreSQL Analytical Views
-- Demonstrates: CTEs, FILTER (WHERE ...), GROUP BY, LAG(), Window Frames,
--               STDDEV_POP(), and native date subtraction.
-- ============================================================================

-- 1. Monthly Cashflow Summary with MoM Spend Change & 3-Month Rolling Average
CREATE OR REPLACE VIEW vw_monthly_summary AS
WITH monthly_base AS (
    SELECT
        DATE_TRUNC('month', txn_date)::date AS month_start,
        TO_CHAR(txn_date, 'YYYY-MM')        AS month_key,
        COALESCE(SUM(amount) FILTER (WHERE direction = 'DEBIT'),  0) AS total_spend,
        COALESCE(SUM(amount) FILTER (WHERE direction = 'CREDIT'), 0) AS total_income,
        COUNT(*) AS total_txns,
        COUNT(*) FILTER (WHERE direction = 'DEBIT') AS debit_count
    FROM transactions
    GROUP BY DATE_TRUNC('month', txn_date)::date, TO_CHAR(txn_date, 'YYYY-MM')
)
SELECT
    month_start,
    month_key,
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
FROM monthly_base;

-- 2. Monthly Category Spend with Share of Month, Budget Utilization & Trailing Avg
CREATE OR REPLACE VIEW vw_monthly_category_spend AS
WITH cat_monthly AS (
    SELECT
        TO_CHAR(t.txn_date, 'YYYY-MM') AS month_key,
        c.id AS category_id,
        c.name AS category_name,
        c.slug AS category_slug,
        c.color_hex,
        c.monthly_budget,
        SUM(t.amount) AS total_spend,
        COUNT(*) AS txn_count,
        ROUND(AVG(t.amount)::numeric, 2) AS avg_txn_amount
    FROM transactions t
    INNER JOIN categories c ON c.id = t.category_id
    WHERE t.direction = 'DEBIT'
    GROUP BY
        TO_CHAR(t.txn_date, 'YYYY-MM'),
        c.id, c.name, c.slug, c.color_hex, c.monthly_budget
)
SELECT
    month_key,
    category_id,
    category_name,
    category_slug,
    color_hex,
    monthly_budget,
    total_spend,
    txn_count,
    avg_txn_amount,
    ROUND(
        ((total_spend / NULLIF(SUM(total_spend) OVER (PARTITION BY month_key), 0)) * 100)::numeric,
        2
    ) AS share_pct,
    ROUND(
        CASE WHEN monthly_budget > 0 THEN ((total_spend / monthly_budget) * 100)::numeric ELSE NULL END,
        2
    ) AS budget_used_pct,
    LAG(total_spend) OVER (PARTITION BY category_id ORDER BY month_key) AS prev_month_spend,
    ROUND(
        AVG(total_spend) OVER (
            PARTITION BY category_id
            ORDER BY month_key
            ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING
        )::numeric, 2
    ) AS trailing_3m_avg
FROM cat_monthly;

-- 3. Candidate Recurring Subscriptions via Window Functions (LAG + STDDEV_POP)
CREATE OR REPLACE VIEW vw_recurring_candidates AS
WITH ordered_debits AS (
    SELECT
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
merchant_gaps AS (
    SELECT
        merchant_name,
        MAX(CASE WHEN rn_desc = 1 THEN category_id END) AS category_id,
        COUNT(*) AS occurrence_count,
        COUNT(gap_days) AS interval_count,
        AVG(gap_days)::numeric AS avg_gap_days,
        COALESCE(STDDEV_POP(gap_days), 0)::numeric AS std_gap_days,
        AVG(amount)::numeric AS avg_amount,
        COALESCE(STDDEV_POP(amount), 0)::numeric AS std_amount,
        MIN(amount) AS min_amount,
        MAX(amount) AS max_amount,
        MIN(txn_date) AS first_paid_date,
        MAX(txn_date) AS last_paid_date
    FROM ordered_debits
    GROUP BY merchant_name
    HAVING COUNT(*) >= 2
)
SELECT
    merchant_name,
    category_id,
    CASE
        WHEN avg_gap_days BETWEEN 5.5 AND 8.5   AND occurrence_count >= 3 THEN 'WEEKLY'
        WHEN avg_gap_days BETWEEN 25 AND 35     AND occurrence_count >= 2 THEN 'MONTHLY'
        WHEN avg_gap_days BETWEEN 82 AND 98     AND occurrence_count >= 2 THEN 'QUARTERLY'
        WHEN avg_gap_days BETWEEN 350 AND 380   AND occurrence_count >= 2 THEN 'YEARLY'
        ELSE NULL
    END AS cadence,
    ROUND(avg_amount, 2) AS avg_amount,
    ROUND(min_amount, 2) AS min_amount,
    ROUND(max_amount, 2) AS max_amount,
    ROUND(avg_gap_days, 2) AS avg_gap_days,
    ROUND(std_gap_days, 2) AS std_gap_days,
    ROUND((std_amount / NULLIF(avg_amount, 0)), 4) AS amount_cv,
    occurrence_count,
    first_paid_date,
    last_paid_date,
    (last_paid_date + ROUND(avg_gap_days)::int) AS next_expected_date
FROM merchant_gaps
WHERE (
        (avg_gap_days BETWEEN 5.5 AND 8.5   AND occurrence_count >= 3)
     OR (avg_gap_days BETWEEN 25 AND 35     AND occurrence_count >= 2)
     OR (avg_gap_days BETWEEN 82 AND 98     AND occurrence_count >= 2)
     OR (avg_gap_days BETWEEN 350 AND 380   AND occurrence_count >= 2)
  )
  AND (std_amount / NULLIF(avg_amount, 0)) <= 0.25
  AND std_gap_days <= 6.0;
