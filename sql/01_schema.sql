-- ============================================================================
-- LedgerLens: Automated Expense & Subscription Analyzer
-- PostgreSQL Schema (IDENTITY PKs, NUMERIC money, INCLUDE covering indexes,
-- partial indexes, generated TSVECTOR + GIN full-text search)
-- Note: scripts/init_db.py creates the database automatically before running this.
-- ============================================================================

-- Trigger helper to keep updated_at current on row modifications
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- 1. Spending & Income Categories
CREATE TABLE IF NOT EXISTS categories (
    id              INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name            VARCHAR(64) NOT NULL,
    slug            VARCHAR(64) NOT NULL,
    color_hex       CHAR(7) NOT NULL DEFAULT '#64748B',
    monthly_budget  NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    is_essential    BOOLEAN NOT NULL DEFAULT FALSE,
    is_income       BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_categories_name UNIQUE (name),
    CONSTRAINT uq_categories_slug UNIQUE (slug),
    CONSTRAINT chk_categories_budget CHECK (monthly_budget >= 0)
);

-- 2. Database-Driven Merchant Categorization Rules
-- Lower priority number = evaluated first. Users can extend these directly from the UI.
CREATE TABLE IF NOT EXISTS category_rules (
    id              INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    category_id     INT NOT NULL REFERENCES categories (id) ON DELETE CASCADE ON UPDATE CASCADE,
    pattern         VARCHAR(128) NOT NULL,
    match_type      VARCHAR(16) NOT NULL DEFAULT 'keyword',
    priority        SMALLINT NOT NULL DEFAULT 100,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_rules_pattern_type UNIQUE (pattern, match_type),
    CONSTRAINT chk_rules_match_type CHECK (match_type IN ('keyword', 'regex', 'vpa_prefix'))
);

-- Partial index: only index active rules evaluated during import
CREATE INDEX IF NOT EXISTS idx_rules_active_priority
    ON category_rules (priority, id)
    WHERE is_active = TRUE;

-- 3. CSV Import Audit Batches (enables traceability & one-click cascading rollback)
CREATE TABLE IF NOT EXISTS import_batches (
    id                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    filename            VARCHAR(255) NOT NULL,
    bank_format         VARCHAR(64) NOT NULL DEFAULT 'Generic CSV',
    total_rows          INT NOT NULL DEFAULT 0,
    inserted_rows       INT NOT NULL DEFAULT 0,
    skipped_duplicates  INT NOT NULL DEFAULT 0,
    error_rows          INT NOT NULL DEFAULT 0,
    uploaded_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_batches_uploaded_at
    ON import_batches (uploaded_at DESC);

-- 4. Core Transactions Ledger
CREATE TABLE IF NOT EXISTS transactions (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    import_batch_id   BIGINT NULL REFERENCES import_batches (id) ON DELETE CASCADE ON UPDATE CASCADE,
    txn_date          DATE NOT NULL,
    value_date        DATE NULL,
    raw_description   VARCHAR(500) NOT NULL,
    merchant_name     VARCHAR(160) NOT NULL,
    upi_ref           VARCHAR(64) NULL,
    payment_mode      VARCHAR(16) NOT NULL DEFAULT 'UPI',
    direction         VARCHAR(8) NOT NULL DEFAULT 'DEBIT',
    amount            NUMERIC(12, 2) NOT NULL,
    running_balance   NUMERIC(14, 2) NULL,
    category_id       INT NOT NULL REFERENCES categories (id) ON DELETE RESTRICT ON UPDATE CASCADE,
    category_source   VARCHAR(12) NOT NULL DEFAULT 'RULE',
    notes             VARCHAR(255) NULL,
    -- Canonical SHA-256 fingerprint guarantees idempotent CSV re-uploads
    dedup_hash        CHAR(64) NOT NULL,
    -- Generated tsvector using 'simple' dict so UPI/Indian brand names aren't over-stemmed
    search_tsv        TSVECTOR GENERATED ALWAYS AS (
        to_tsvector('simple', coalesce(raw_description, '') || ' ' || coalesce(merchant_name, ''))
    ) STORED,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_txn_dedup UNIQUE (dedup_hash),
    CONSTRAINT chk_txn_amount_positive CHECK (amount > 0),
    CONSTRAINT chk_txn_direction CHECK (direction IN ('DEBIT', 'CREDIT')),
    CONSTRAINT chk_txn_payment_mode CHECK (
        payment_mode IN ('UPI', 'CARD', 'NEFT', 'IMPS', 'ATM', 'AUTO_DEBIT', 'CASH', 'OTHER')
    ),
    CONSTRAINT chk_txn_category_source CHECK (category_source IN ('RULE', 'MANUAL', 'FALLBACK'))
);

DROP TRIGGER IF EXISTS trg_transactions_updated_at ON transactions;
CREATE TRIGGER trg_transactions_updated_at
    BEFORE UPDATE ON transactions
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Covering B-tree index (Index-Only Scans) for monthly rollups & category breakdowns
CREATE INDEX IF NOT EXISTS idx_txn_dir_date_cat_amt
    ON transactions (direction, txn_date, category_id)
    INCLUDE (amount);

-- Accelerates LAG() subscription detection partitioned by merchant
CREATE INDEX IF NOT EXISTS idx_txn_merchant_dir_date
    ON transactions (merchant_name, direction, txn_date)
    INCLUDE (amount);

-- Accelerates category-level leave-one-out z-score spike detection
CREATE INDEX IF NOT EXISTS idx_txn_cat_dir_date
    ON transactions (category_id, direction, txn_date)
    INCLUDE (amount);

-- Partial index for batch rollback & batch filtering
CREATE INDEX IF NOT EXISTS idx_txn_batch_id
    ON transactions (import_batch_id)
    WHERE import_batch_id IS NOT NULL;

-- Partial index for fast UTR / UPI reference lookups
CREATE INDEX IF NOT EXISTS idx_txn_upi_ref
    ON transactions (upi_ref)
    WHERE upi_ref IS NOT NULL;

-- Chronological ledger pagination
CREATE INDEX IF NOT EXISTS idx_txn_date_id
    ON transactions (txn_date DESC, id DESC);

-- GIN full-text search index over raw narration & cleaned merchant name
CREATE INDEX IF NOT EXISTS idx_txn_search_tsv
    ON transactions USING GIN (search_tsv);

-- 5. Detected & Confirmed Recurring Subscriptions
CREATE TABLE IF NOT EXISTS subscriptions (
    id                   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    merchant_name        VARCHAR(160) NOT NULL,
    category_id          INT NOT NULL REFERENCES categories (id) ON DELETE RESTRICT ON UPDATE CASCADE,
    cadence              VARCHAR(12) NOT NULL,
    avg_amount           NUMERIC(12, 2) NOT NULL,
    last_amount          NUMERIC(12, 2) NOT NULL,
    min_amount           NUMERIC(12, 2) NOT NULL,
    max_amount           NUMERIC(12, 2) NOT NULL,
    avg_gap_days         NUMERIC(6, 2) NOT NULL,
    occurrence_count     INT NOT NULL,
    first_paid_date      DATE NOT NULL,
    last_paid_date       DATE NOT NULL,
    next_expected_date   DATE NOT NULL,
    confidence_score     NUMERIC(4, 3) NOT NULL DEFAULT 0.500,
    status               VARCHAR(12) NOT NULL DEFAULT 'ACTIVE',
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_sub_merchant_cadence UNIQUE (merchant_name, cadence),
    CONSTRAINT chk_sub_cadence CHECK (cadence IN ('WEEKLY', 'MONTHLY', 'QUARTERLY', 'YEARLY')),
    CONSTRAINT chk_sub_status CHECK (status IN ('ACTIVE', 'CONFIRMED', 'DISMISSED', 'MISSED')),
    CONSTRAINT chk_sub_confidence CHECK (confidence_score >= 0 AND confidence_score <= 1)
);

DROP TRIGGER IF EXISTS trg_subscriptions_updated_at ON subscriptions;
CREATE TRIGGER trg_subscriptions_updated_at
    BEFORE UPDATE ON subscriptions
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE INDEX IF NOT EXISTS idx_sub_status_next
    ON subscriptions (status, next_expected_date);

-- 6. User Dismissals for Anomaly / Spike Alerts
-- Stored separately so core transaction facts remain immutable.
CREATE TABLE IF NOT EXISTS anomaly_dismissals (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transaction_id  BIGINT NOT NULL UNIQUE REFERENCES transactions (id) ON DELETE CASCADE ON UPDATE CASCADE,
    reason          VARCHAR(120) NULL,
    dismissed_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
