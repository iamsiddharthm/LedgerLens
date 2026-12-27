# LedgerLens — Automated Expense & Subscription Analyzer

A practical full-stack personal finance analyzer built with **Python (FastAPI + Pandas + psycopg 3)**, **PostgreSQL**, and **HTML/CSS/JS (Chart.js)** — showcasing real relational database design, `INCLUDE` covering indexes, partial & GIN full-text indexes, CTEs, window functions, and resilient parsing of messy Indian bank/UPI CSV statements.

---

## Key Features

- **Messy Bank & UPI CSV Parser (`app/services/csv_parser.py`)**
  - Handles UTF-8 BOM, `cp1252`, semicolon/tab/pipe/comma delimiters, and multi-line bank preamble/footer junk rows.
  - Supports **separate Debit/Credit columns** (HDFC, SBI, ICICI), **single Amount + Cr/Dr Type columns** (PhonePe/wallets), and **signed/currency-prefixed values** (`₹ 1,249.00`, `(450.50)`, `1,250.00 Dr`).
  - Indian-first date parsing (`DD/MM/YY`, `DD-MMM-YYYY`, `YYYY-MM-DD`), dry-run preview before committing, and **SHA-256 `dedup_hash`** via `ON CONFLICT (dedup_hash) DO NOTHING` for idempotent re-uploads (while still preserving two legitimate identical unreferenced cash payments on the same day).
  - Tracked `import_batches` table with one-click **cascading rollback**.

- **Automatic Categorization & DB Rules (`app/services/categorizer.py`)**
  - Cleans cryptic UPI narrations (`UPI/DR/431298765432/SWIGGY/YESB/swiggy.pay@yesbank/Order` → `Swiggy`) and extracts 12-digit UTR/UPI refs and payment modes (`UPI`, `CARD`, `AUTO_DEBIT`, `NEFT`, `IMPS`, `ATM`).
  - Prioritized rules stored in PostgreSQL (`category_rules`) supporting `keyword`, `regex`, and `vpa_prefix` matching.
  - Recategorizing any transaction optionally saves a rule and retroactively updates past non-manual rows.

- **Recurring Subscription Detection (`app/services/subscriptions.py`)**
  - Pure PostgreSQL query using `LAG(txn_date)`, native date subtraction, `ROW_NUMBER()`, `AVG()`, and `STDDEV_POP()` partitioned by normalized merchant.
  - Detects **weekly** (e.g., metro top-ups), **monthly** (PG rent, Netflix, Spotify, bus pass, Wi-Fi), **quarterly**, and **yearly** cycles with confidence scoring and annual cost projections.
  - Safe `INSERT ... ON CONFLICT (merchant_name, cadence) DO UPDATE` preserves user `CONFIRMED` / `DISMISSED` overrides.

- **Unusual Spending Spike Alerts (`app/services/anomalies.py`)**
  - **Category Peer Outliers** — algebraic leave-one-out z-score inside SQL so a massive outlier does not mask itself.
  - **Merchant Surges** — compares each debit against the merchant's own prior rolling `AVG() OVER (ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)`.
  - **Possible Duplicate Debits** — detects identical `merchant + amount` charges within 1 day (e.g., accidental UPI retry).
  - **Category Monthly Surges** — flags months exceeding `1.5×` a category's trailing 3-month average.

- **Interactive Dashboard & Live SQL Inspector (`static/`)**
  - Monthly Spend vs Income + 3M Rolling Average (Chart.js bar/line), Category Share Donut, Cumulative Daily Burn vs Budget Pace (`generate_series()` calendar), Weekday Pattern, Budget Utilization bars, Top Merchants.
  - Click **`</> SQL`** on any widget to inspect the exact parameterized PostgreSQL query, runtime latency (ms), and run live **`EXPLAIN (FORMAT JSON)`** plans to inspect `Index Only Scan` / `WindowAgg` / `HashAggregate` nodes.

---

## Database Schema & Indexes (`sql/01_schema.sql`)

```mermaid
erDiagram
    categories ||--o{ category_rules : "has rules"
    categories ||--o{ transactions : "classifies"
    categories ||--o{ subscriptions : "groups"
    import_batches ||--o{ transactions : "contains (CASCADE)"
    transactions ||--o| anomaly_dismissals : "dismissed by"
```

Notable PostgreSQL indexes:
- `idx_txn_dir_date_cat_amt (direction, txn_date, category_id) INCLUDE (amount)` — covering index enabling Index-Only Scans
- `idx_txn_merchant_dir_date (merchant_name, direction, txn_date) INCLUDE (amount)` — accelerates `LAG()` subscription detection
- `idx_txn_cat_dir_date (category_id, direction, txn_date) INCLUDE (amount)` — accelerates category z-score window scans
- `idx_txn_upi_ref (upi_ref) WHERE upi_ref IS NOT NULL` — partial index for fast UTR/UPI ref lookups
- `idx_rules_active_priority (priority, id) WHERE is_active = TRUE` — partial index for active categorization rules
- `uq_txn_dedup (dedup_hash)` — unique SHA-256 fingerprint enforcing idempotent imports
- `idx_txn_search_tsv USING GIN (search_tsv)` — stored generated `TSVECTOR` (`simple` dictionary) for prefix full-text search

---

## Quick Start (Windows PowerShell)

1. **Create `.env` from `.env.example`** and set `PGPASSWORD` (and `PGPORT` — your machine currently has PostgreSQL running on both `5432` and `5433`, or set `DATABASE_URL` directly):
   ```powershell
   Copy-Item .env.example .env
   ```

2. **Initialize database, schema, seed rules, views & load the 7-month sample statement**:
   ```powershell
   .venv\Scripts\python.exe scripts\init_db.py --load-sample
   ```
   *(Automatically creates the `expense_analyzer` database if it does not exist yet.)*

3. **Run the FastAPI server**:
   ```powershell
   .venv\Scripts\uvicorn.exe app.main:app --reload
   ```
   Open <http://127.0.0.1:8000> (API docs at <http://127.0.0.1:8000/docs>).

---

## Running Tests

```powershell
.venv\Scripts\pytest.exe -v
```
