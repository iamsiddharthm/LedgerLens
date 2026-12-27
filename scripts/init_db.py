"""Initialize PostgreSQL database, schema, views, seed rules, and optional sample CSV.

Usage:
    python scripts/init_db.py
    python scripts/init_db.py --load-sample
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psycopg
from psycopg import sql as pg_sql

from app.config import settings
from app.db import fetch_one, pool
from app.services.analytics import load_categorizer_from_db
from app.services.csv_parser import parse_bank_csv
from app.services.subscriptions import detect_and_sync_subscriptions


def ensure_database_exists() -> None:
    if settings.database_url:
        # When a full DATABASE_URL is supplied (e.g., Supabase/Neon/managed PG), assume DB exists.
        return
    print(f"Checking database '{settings.pg_database}' on {settings.pg_host}:{settings.pg_port}...")
    maint_dsn = settings.build_dsn(dbname="postgres")
    with psycopg.connect(maint_dsn, autocommit=True, connect_timeout=settings.pg_connect_timeout) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (settings.pg_database,))
            if cur.fetchone() is None:
                print(f"Creating database '{settings.pg_database}'...")
                cur.execute(
                    pg_sql.SQL("CREATE DATABASE {} ENCODING 'UTF8'").format(
                        pg_sql.Identifier(settings.pg_database)
                    )
                )
            else:
                print(f"Database '{settings.pg_database}' already exists.")


def run_sql_file(conn: psycopg.Connection, path: Path) -> None:
    print(f"Running {path.name}...")
    sql_text = path.read_text(encoding="utf-8")
    with conn.cursor() as cur:
        cur.execute(sql_text)
    conn.commit()


def load_sample_csv(sample_path: Path) -> None:
    print(f"Loading sample statement: {sample_path.name}...")
    categorizer = load_categorizer_from_db()
    parsed = parse_bank_csv(sample_path.read_bytes(), categorizer=categorizer)
    uncat = fetch_one("SELECT id FROM categories WHERE slug = 'uncategorized'")
    income = fetch_one("SELECT id FROM categories WHERE slug = 'salary-income'")
    fb_dr = int(uncat["id"]) if uncat else 1
    fb_cr = int(income["id"]) if income else fb_dr

    inserted = 0
    skipped = 0
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO import_batches (filename, bank_format, total_rows, error_rows)
                VALUES (%s, %s, %s, %s)
                RETURNING id
                """,
                (sample_path.name, parsed.bank_format, parsed.total_data_rows, len(parsed.row_errors)),
            )
            batch_id = int(cur.fetchone()["id"])
            for t in parsed.transactions:
                cat_id = t.category_id or (fb_cr if t.direction == "CREDIT" else fb_dr)
                cur.execute(
                    """
                    INSERT INTO transactions (
                        import_batch_id, txn_date, value_date, raw_description, merchant_name,
                        upi_ref, payment_mode, direction, amount, running_balance,
                        category_id, category_source, dedup_hash
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (dedup_hash) DO NOTHING
                    """,
                    (
                        batch_id, t.txn_date, t.value_date, t.raw_description, t.merchant_name,
                        t.upi_ref, t.payment_mode, t.direction, t.amount, t.running_balance,
                        cat_id, t.category_source, t.dedup_hash,
                    ),
                )
                if cur.rowcount == 1:
                    inserted += 1
                else:
                    skipped += 1
            cur.execute(
                "UPDATE import_batches SET inserted_rows = %s, skipped_duplicates = %s WHERE id = %s",
                (inserted, skipped + parsed.intra_file_duplicates, batch_id),
            )
    subs = detect_and_sync_subscriptions()
    print(
        f"  Inserted {inserted} transactions ({skipped} skipped as duplicates), "
        f"detected {subs['summary']['active_count']} active recurring subscriptions."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Initialize LedgerLens PostgreSQL database.")
    parser.add_argument("--load-sample", action="store_true", help="Import sample_data/hdfc_upi_messy_sample.csv")
    args = parser.parse_args()

    ensure_database_exists()
    print(f"Applying schema & views to '{settings.pg_database}'...")
    with psycopg.connect(
        settings.build_dsn(), autocommit=False, connect_timeout=settings.pg_connect_timeout
    ) as conn:
        sql_dir = ROOT / "sql"
        for filename in ("01_schema.sql", "02_seed_categories.sql", "03_analytics_views.sql"):
            run_sql_file(conn, sql_dir / filename)
    print("Schema, seed rules, and PostgreSQL analytical views created successfully.")

    if args.load_sample:
        sample = ROOT / "sample_data" / "hdfc_upi_messy_sample.csv"
        if not sample.exists():
            print("Sample CSV not found; run scripts/generate_samples.py first.")
            sys.exit(1)
        try:
            load_sample_csv(sample)
        finally:
            pool.close_all()


if __name__ == "__main__":
    main()
