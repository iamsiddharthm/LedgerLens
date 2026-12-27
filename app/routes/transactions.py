"""Transactions CRUD, messy CSV preview/import, batch rollback, export & sample loader."""

from __future__ import annotations

import csv
import io
import re
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse

from app.config import BASE_DIR, settings
from app.db import execute_write, fetch_all, fetch_one, pool
from app.schemas import TransactionCreate, TransactionUpdate
from app.services.analytics import load_categorizer_from_db, month_bounds
from app.services.categorizer import extract_merchant_name
from app.services.csv_parser import compute_dedup_hash, parse_bank_csv
from app.services.subscriptions import detect_and_sync_subscriptions

router = APIRouter(prefix="/api/transactions", tags=["transactions"])
SAMPLE_DIR = BASE_DIR / "sample_data"
ALLOWED_SAMPLES = {
    "hdfc_upi_messy_sample.csv": "HDFC Messy UPI Statement (7 months, Jun–Dec 2026)",
    "sbi_statement_sample.csv": "SBI Statement CSV (DD-MMM-YYYY + duplicate row)",
    "phonepe_upi_sample.csv": "PhonePe / Wallet CSV (₹ symbols + single Amount)",
}


def _check_existing_hashes(hashes: list[str]) -> set[str]:
    if not hashes:
        return set()
    existing: set[str] = set()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT dedup_hash FROM transactions WHERE dedup_hash = ANY(%s)",
                (hashes,),
            )
            for row in cur.fetchall():
                existing.add(str(row["dedup_hash"]).strip())
    return existing


def _read_upload_bytes(file: UploadFile) -> tuple[bytes, str]:
    filename = Path(file.filename or "statement.csv").name
    if not filename.lower().endswith((".csv", ".txt")):
        raise HTTPException(status_code=400, detail="Please upload a .csv file.")
    raw = file.file.read(settings.max_upload_bytes + 1)
    if len(raw) > settings.max_upload_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds {settings.max_upload_mb} MB limit.",
        )
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded CSV file is empty.")
    return raw, filename


def _commit_parsed_csv(raw_bytes: bytes, filename: str) -> dict[str, Any]:
    categorizer = load_categorizer_from_db()
    try:
        parsed = parse_bank_csv(raw_bytes, categorizer=categorizer)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if not parsed.transactions:
        raise HTTPException(
            status_code=422,
            detail="No valid transactions found in CSV. Check preview errors for details.",
        )

    uncat = fetch_one("SELECT id FROM categories WHERE slug = 'uncategorized'")
    income = fetch_one("SELECT id FROM categories WHERE slug = 'salary-income'")
    fallback_debit_id = int(uncat["id"]) if uncat else 1
    fallback_credit_id = int(income["id"]) if income else fallback_debit_id

    inserted = 0
    skipped_db_dups = 0

    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO import_batches (filename, bank_format, total_rows, error_rows)
                VALUES (%s, %s, %s, %s)
                RETURNING id
                """,
                (filename[:255], parsed.bank_format[:64], parsed.total_data_rows, len(parsed.row_errors)),
            )
            batch_row = cur.fetchone()
            batch_id = int(batch_row["id"])

            insert_sql = """
            INSERT INTO transactions (
                import_batch_id, txn_date, value_date, raw_description, merchant_name,
                upi_ref, payment_mode, direction, amount, running_balance,
                category_id, category_source, dedup_hash
            ) VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s
            )
            ON CONFLICT (dedup_hash) DO NOTHING
            """
            for t in parsed.transactions:
                cat_id = t.category_id or (fallback_credit_id if t.direction == "CREDIT" else fallback_debit_id)
                cur.execute(
                    insert_sql,
                    (
                        batch_id,
                        t.txn_date,
                        t.value_date,
                        t.raw_description,
                        t.merchant_name,
                        t.upi_ref,
                        t.payment_mode,
                        t.direction,
                        t.amount,
                        t.running_balance,
                        cat_id,
                        t.category_source,
                        t.dedup_hash,
                    ),
                )
                if cur.rowcount == 1:
                    inserted += 1
                else:
                    skipped_db_dups += 1

            total_dups = skipped_db_dups + parsed.intra_file_duplicates
            cur.execute(
                """
                UPDATE import_batches
                SET inserted_rows = %s, skipped_duplicates = %s
                WHERE id = %s
                """,
                (inserted, total_dups, batch_id),
            )

    sub_sync = detect_and_sync_subscriptions()

    return {
        "batch_id": batch_id,
        "filename": filename,
        "bank_format": parsed.bank_format,
        "encoding": parsed.encoding,
        "skipped_preamble_lines": parsed.skipped_preamble_lines,
        "skipped_footer_lines": parsed.skipped_footer_lines,
        "total_data_rows": parsed.total_data_rows,
        "inserted_rows": inserted,
        "skipped_duplicates": skipped_db_dups + parsed.intra_file_duplicates,
        "intra_file_duplicates": parsed.intra_file_duplicates,
        "already_in_db": skipped_db_dups,
        "error_rows": len(parsed.row_errors),
        "errors_sample": parsed.row_errors[:10],
        "subscriptions_detected": sub_sync["summary"]["active_count"],
    }


@router.get("/samples")
def list_samples():
    items = []
    for fname, label in ALLOWED_SAMPLES.items():
        path = SAMPLE_DIR / fname
        items.append({
            "filename": fname,
            "label": label,
            "exists": path.exists(),
            "size_bytes": path.stat().st_size if path.exists() else 0,
        })
    return {"samples": items}


@router.get("/samples/{filename}")
def download_sample(filename: str):
    if filename not in ALLOWED_SAMPLES:
        raise HTTPException(status_code=404, detail="Sample file not found.")
    path = SAMPLE_DIR / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail="Sample file missing on disk.")
    return FileResponse(path, media_type="text/csv", filename=filename)


@router.post("/samples/{filename}/load")
def load_sample_into_db(filename: str):
    if filename not in ALLOWED_SAMPLES:
        raise HTTPException(status_code=404, detail="Sample file not found.")
    path = SAMPLE_DIR / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail="Sample file missing on disk.")
    return _commit_parsed_csv(path.read_bytes(), filename)


@router.get("/batches")
def list_import_batches():
    rows, _ = fetch_all(
        """
        SELECT id, filename, bank_format, total_rows, inserted_rows,
               skipped_duplicates, error_rows, uploaded_at
        FROM import_batches
        ORDER BY uploaded_at DESC, id DESC
        LIMIT 50
        """
    )
    return {"batches": rows}


@router.delete("/batches/{batch_id}")
def delete_import_batch(batch_id: int):
    affected, _ = execute_write("DELETE FROM import_batches WHERE id = %s", (batch_id,))
    if affected == 0:
        raise HTTPException(status_code=404, detail="Import batch not found.")
    execute_write("DELETE FROM subscriptions WHERE status = 'ACTIVE'")
    sub_sync = detect_and_sync_subscriptions()
    return {"deleted_batch_id": batch_id, "subscriptions_active": sub_sync["summary"]["active_count"]}


@router.post("/upload/preview")
def preview_csv_upload(file: UploadFile = File(...)):
    raw_bytes, filename = _read_upload_bytes(file)
    categorizer = load_categorizer_from_db()
    try:
        parsed = parse_bank_csv(raw_bytes, categorizer=categorizer)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    existing = _check_existing_hashes([t.dedup_hash for t in parsed.transactions])
    preview_rows = []
    cat_counts: dict[str, int] = {}
    for t in parsed.transactions:
        cat_counts[t.category_name] = cat_counts.get(t.category_name, 0) + 1
    for t in parsed.transactions[:30]:
        item = t.to_preview_dict()
        item["is_duplicate"] = t.dedup_hash in existing
        preview_rows.append(item)

    return {
        "filename": filename,
        "bank_format": parsed.bank_format,
        "encoding": parsed.encoding,
        "delimiter": "TAB" if parsed.delimiter == "\t" else parsed.delimiter,
        "header_row_index": parsed.header_row_index,
        "skipped_preamble_lines": parsed.skipped_preamble_lines,
        "skipped_footer_lines": parsed.skipped_footer_lines,
        "column_mapping": parsed.column_mapping,
        "total_data_rows": parsed.total_data_rows,
        "parsed_count": len(parsed.transactions),
        "new_count": len(parsed.transactions) - len(existing),
        "already_in_db": len(existing),
        "intra_file_duplicates": parsed.intra_file_duplicates,
        "error_count": len(parsed.row_errors),
        "row_errors": parsed.row_errors[:15],
        "category_preview": sorted(cat_counts.items(), key=lambda x: x[1], reverse=True),
        "preview_rows": preview_rows,
    }


@router.post("/upload")
def upload_csv(file: UploadFile = File(...)):
    raw_bytes, filename = _read_upload_bytes(file)
    return _commit_parsed_csv(raw_bytes, filename)


def _build_filter_clause(
    month: str | None,
    category_id: int | None,
    direction: str | None,
    payment_mode: str | None,
    batch_id: int | None,
    search: str | None,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []

    if month:
        start, end = month_bounds(month)
        clauses.append("t.txn_date >= %s AND t.txn_date < %s")
        params.extend([start, end])
    if category_id is not None:
        clauses.append("t.category_id = %s")
        params.append(category_id)
    if direction in ("DEBIT", "CREDIT"):
        clauses.append("t.direction = %s")
        params.append(direction)
    if payment_mode:
        clauses.append("t.payment_mode = %s")
        params.append(payment_mode)
    if batch_id is not None:
        clauses.append("t.import_batch_id = %s")
        params.append(batch_id)
    if search and search.strip():
        q = search.strip()
        if len(q) >= 3 and re.match(r"^[A-Za-z0-9\s]+$", q):
            # Prefix tsquery uses the stored GIN index idx_txn_search_tsv!
            ts_terms = " & ".join(f"{tok.lower()}:*" for tok in q.split() if tok)
            clauses.append("t.search_tsv @@ to_tsquery('simple', %s)")
            params.append(ts_terms)
        else:
            clauses.append("(t.raw_description ILIKE %s OR t.merchant_name ILIKE %s OR t.upi_ref ILIKE %s)")
            like = f"%{q}%"
            params.extend([like, like, like])

    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where_sql, params


@router.get("")
def list_transactions(
    month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$"),
    category_id: int | None = None,
    direction: str | None = None,
    payment_mode: str | None = None,
    batch_id: int | None = None,
    search: str | None = None,
    sort_by: str = Query("date_desc"),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=5, le=100),
):
    where_sql, params = _build_filter_clause(month, category_id, direction, payment_mode, batch_id, search)
    sort_map = {
        "date_desc": "t.txn_date DESC, t.id DESC",
        "date_asc": "t.txn_date ASC, t.id ASC",
        "amount_desc": "t.amount DESC, t.txn_date DESC",
        "amount_asc": "t.amount ASC, t.txn_date DESC",
        "merchant_asc": "t.merchant_name ASC, t.txn_date DESC",
    }
    order_sql = sort_map.get(sort_by, sort_map["date_desc"])
    offset = (page - 1) * page_size

    count_row = fetch_one(f"SELECT COUNT(*) AS total FROM transactions t {where_sql}", params)
    total = int(count_row["total"]) if count_row else 0

    rows, ms = fetch_all(
        f"""
        SELECT
            t.id, t.import_batch_id, t.txn_date, t.value_date,
            t.raw_description, t.merchant_name, t.upi_ref,
            t.payment_mode, t.direction, t.amount, t.running_balance,
            t.category_id, c.name AS category_name, c.slug AS category_slug, c.color_hex,
            t.category_source, t.notes,
            CASE WHEN ad.id IS NOT NULL THEN 1 ELSE 0 END AS anomaly_dismissed
        FROM transactions t
        INNER JOIN categories c ON c.id = t.category_id
        LEFT JOIN anomaly_dismissals ad ON ad.transaction_id = t.id
        {where_sql}
        ORDER BY {order_sql}
        LIMIT %s OFFSET %s
        """,
        [*params, page_size, offset],
    )
    return {
        "items": rows,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max(1, (total + page_size - 1) // page_size),
        "query_ms": ms,
    }


@router.get("/export")
def export_transactions_csv(
    month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$"),
    category_id: int | None = None,
    direction: str | None = None,
    payment_mode: str | None = None,
    search: str | None = None,
):
    where_sql, params = _build_filter_clause(month, category_id, direction, payment_mode, None, search)
    rows, _ = fetch_all(
        f"""
        SELECT t.txn_date, t.merchant_name, t.raw_description, c.name AS category,
               t.direction, t.payment_mode, t.amount, t.upi_ref, t.notes
        FROM transactions t
        INNER JOIN categories c ON c.id = t.category_id
        {where_sql}
        ORDER BY t.txn_date DESC, t.id DESC
        """,
        params,
    )
    buf = io.StringIO()
    writer = csv.DictWriter(
        buf,
        fieldnames=[
            "txn_date", "merchant_name", "raw_description", "category",
            "direction", "payment_mode", "amount", "upi_ref", "notes",
        ],
    )
    writer.writeheader()
    writer.writerows(rows)
    buf.seek(0)
    fname = f"ledgerlens_export_{month or 'all'}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.post("", status_code=201)
def create_transaction(payload: TransactionCreate):
    merchant = (payload.merchant_name or extract_merchant_name(payload.raw_description)).strip()[:160]
    cat_source = "MANUAL"
    cat_id = payload.category_id

    if cat_id is None:
        categorizer = load_categorizer_from_db()
        res = categorizer.categorize(payload.raw_description, merchant, payload.direction)
        cat_id = res.category_id
        cat_source = res.source
        if cat_id is None:
            fb = fetch_one(
                "SELECT id FROM categories WHERE slug = %s",
                ("salary-income" if payload.direction == "CREDIT" else "uncategorized",),
            )
            cat_id = int(fb["id"]) if fb else 1

    amt = Decimal(str(round(payload.amount, 2)))
    unique_seed = f"{payload.raw_description}|{payload.notes or ''}"
    dedup_hash = compute_dedup_hash(
        payload.txn_date, payload.direction, amt, payload.upi_ref, unique_seed, occurrence_index=0
    )
    if fetch_one("SELECT id FROM transactions WHERE dedup_hash = %s", (dedup_hash,)):
        dedup_hash = compute_dedup_hash(
            payload.txn_date,
            payload.direction,
            amt,
            None,
            f"{unique_seed}|{time.time_ns()}",
            occurrence_index=0,
        )

    _, new_id = execute_write(
        """
        INSERT INTO transactions (
            txn_date, raw_description, merchant_name, upi_ref,
            payment_mode, direction, amount, category_id, category_source, notes, dedup_hash
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            payload.txn_date,
            payload.raw_description.strip(),
            merchant,
            payload.upi_ref.strip() if payload.upi_ref else None,
            payload.payment_mode,
            payload.direction,
            amt,
            cat_id,
            cat_source,
            payload.notes.strip() if payload.notes else None,
            dedup_hash,
        ),
    )
    detect_and_sync_subscriptions()
    return fetch_one(
        """
        SELECT t.id, t.import_batch_id, t.txn_date, t.value_date, t.raw_description,
               t.merchant_name, t.upi_ref, t.payment_mode, t.direction, t.amount,
               t.running_balance, t.category_id, t.category_source, t.notes,
               c.name AS category_name, c.slug AS category_slug, c.color_hex
        FROM transactions t
        INNER JOIN categories c ON c.id = t.category_id
        WHERE t.id = %s
        """,
        (new_id,),
    )


@router.patch("/{txn_id}")
def update_transaction(txn_id: int, payload: TransactionUpdate):
    existing = fetch_one("SELECT id, merchant_name FROM transactions WHERE id = %s", (txn_id,))
    if not existing:
        raise HTTPException(status_code=404, detail="Transaction not found.")

    updates: list[str] = []
    params: list[Any] = []
    if payload.category_id is not None:
        cat = fetch_one("SELECT id FROM categories WHERE id = %s", (payload.category_id,))
        if not cat:
            raise HTTPException(status_code=400, detail="Invalid category_id.")
        updates.extend(["category_id = %s", "category_source = 'MANUAL'"])
        params.append(payload.category_id)
    if payload.merchant_name is not None:
        updates.append("merchant_name = %s")
        params.append(payload.merchant_name.strip())
    if payload.notes is not None:
        updates.append("notes = %s")
        params.append(payload.notes.strip() or None)

    if updates:
        params.append(txn_id)
        execute_write(f"UPDATE transactions SET {', '.join(updates)} WHERE id = %s", params)

    rule_created = False
    retro_updated = 0
    if payload.create_rule and payload.category_id is not None:
        pattern = (payload.rule_pattern or payload.merchant_name or existing["merchant_name"]).strip().lower()
        if len(pattern) >= 2:
            execute_write(
                """
                INSERT INTO category_rules (category_id, pattern, match_type, priority, is_active)
                VALUES (%s, %s, 'keyword', 25, TRUE)
                ON CONFLICT (pattern, match_type) DO UPDATE SET
                    category_id = EXCLUDED.category_id,
                    is_active   = TRUE
                """,
                (payload.category_id, pattern),
            )
            rule_created = True
            like = f"%{pattern}%"
            retro_updated, _ = execute_write(
                """
                UPDATE transactions
                SET category_id = %s, category_source = 'RULE'
                WHERE category_source != 'MANUAL'
                  AND (merchant_name ILIKE %s OR raw_description ILIKE %s)
                """,
                (payload.category_id, like, like),
            )

    updated = fetch_one(
        """
        SELECT t.id, t.import_batch_id, t.txn_date, t.value_date, t.raw_description,
               t.merchant_name, t.upi_ref, t.payment_mode, t.direction, t.amount,
               t.running_balance, t.category_id, t.category_source, t.notes,
               c.name AS category_name, c.slug AS category_slug, c.color_hex
        FROM transactions t
        INNER JOIN categories c ON c.id = t.category_id
        WHERE t.id = %s
        """,
        (txn_id,),
    )
    return {
        "transaction": updated,
        "rule_created": rule_created,
        "retro_updated": retro_updated,
    }


@router.delete("/{txn_id}")
def delete_transaction(txn_id: int):
    affected, _ = execute_write("DELETE FROM transactions WHERE id = %s", (txn_id,))
    if affected == 0:
        raise HTTPException(status_code=404, detail="Transaction not found.")
    return {"deleted_id": txn_id}
