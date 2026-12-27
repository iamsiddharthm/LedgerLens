"""Categories, monthly budgets & DB-backed merchant rule endpoints."""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException

from app.db import execute_write, fetch_all, fetch_one, pool
from app.schemas import CategoryCreate, CategoryUpdate, RuleCreate
from app.services.analytics import load_categorizer_from_db

router = APIRouter(prefix="/api", tags=["categories-and-rules"])


@router.get("/categories")
def list_categories():
    rows, _ = fetch_all(
        """
        SELECT
            c.id, c.name, c.slug, c.color_hex, c.monthly_budget,
            c.is_essential, c.is_income,
            COUNT(DISTINCT r.id) AS rule_count,
            COUNT(DISTINCT t.id) AS txn_count,
            COALESCE(SUM(t.amount) FILTER (WHERE t.direction = 'DEBIT'), 0) AS total_debit_spend
        FROM categories c
        LEFT JOIN category_rules r ON r.category_id = c.id AND r.is_active = TRUE
        LEFT JOIN transactions t ON t.category_id = c.id
        GROUP BY c.id, c.name, c.slug, c.color_hex, c.monthly_budget, c.is_essential, c.is_income
        ORDER BY c.is_income ASC, c.name ASC
        """
    )
    return {"categories": rows}


@router.post("/categories", status_code=201)
def create_category(payload: CategoryCreate):
    slug = re.sub(r"[^a-z0-9]+", "-", payload.name.lower()).strip("-")[:64]
    if fetch_one("SELECT id FROM categories WHERE slug = %s OR name = %s", (slug, payload.name.strip())):
        raise HTTPException(status_code=409, detail="Category already exists.")
    _, new_id = execute_write(
        """
        INSERT INTO categories (name, slug, color_hex, monthly_budget, is_essential, is_income)
        VALUES (%s, %s, %s, %s, %s, FALSE)
        RETURNING id
        """,
        (payload.name.strip(), slug, payload.color_hex, payload.monthly_budget, payload.is_essential),
    )
    return fetch_one("SELECT * FROM categories WHERE id = %s", (new_id,))


@router.patch("/categories/{cat_id}")
def update_category(cat_id: int, payload: CategoryUpdate):
    if not fetch_one("SELECT id FROM categories WHERE id = %s", (cat_id,)):
        raise HTTPException(status_code=404, detail="Category not found.")
    if payload.color_hex:
        execute_write(
            "UPDATE categories SET monthly_budget = %s, color_hex = %s WHERE id = %s",
            (payload.monthly_budget, payload.color_hex, cat_id),
        )
    else:
        execute_write(
            "UPDATE categories SET monthly_budget = %s WHERE id = %s",
            (payload.monthly_budget, cat_id),
        )
    return fetch_one("SELECT * FROM categories WHERE id = %s", (cat_id,))


@router.get("/rules")
def list_rules():
    rows, _ = fetch_all(
        """
        SELECT r.id, r.category_id, c.name AS category_name, c.color_hex,
               r.pattern, r.match_type, r.priority, r.is_active, r.created_at
        FROM category_rules r
        INNER JOIN categories c ON c.id = r.category_id
        ORDER BY r.priority ASC, r.pattern ASC
        """
    )
    return {"rules": rows}


@router.post("/rules", status_code=201)
def create_rule(payload: RuleCreate):
    if not fetch_one("SELECT id FROM categories WHERE id = %s", (payload.category_id,)):
        raise HTTPException(status_code=400, detail="Invalid category_id.")
    if payload.match_type == "regex":
        try:
            re.compile(payload.pattern)
        except re.error as exc:
            raise HTTPException(status_code=400, detail=f"Invalid regex pattern: {exc}") from exc

    pat = payload.pattern.strip()
    execute_write(
        """
        INSERT INTO category_rules (category_id, pattern, match_type, priority, is_active)
        VALUES (%s, %s, %s, %s, TRUE)
        ON CONFLICT (pattern, match_type) DO UPDATE SET
            category_id = EXCLUDED.category_id,
            priority    = EXCLUDED.priority,
            is_active   = TRUE
        """,
        (payload.category_id, pat, payload.match_type, payload.priority),
    )
    return fetch_one(
        """
        SELECT r.id, r.category_id, c.name AS category_name, c.color_hex,
               r.pattern, r.match_type, r.priority, r.is_active
        FROM category_rules r
        INNER JOIN categories c ON c.id = r.category_id
        WHERE r.pattern = %s AND r.match_type = %s
        """,
        (pat, payload.match_type),
    )


@router.delete("/rules/{rule_id}")
def delete_rule(rule_id: int):
    affected, _ = execute_write("DELETE FROM category_rules WHERE id = %s", (rule_id,))
    if affected == 0:
        raise HTTPException(status_code=404, detail="Rule not found.")
    return {"deleted_id": rule_id}


@router.post("/rules/reapply")
def reapply_rules(include_all_non_manual: bool = False):
    """Re-run DB categorization rules against FALLBACK (or all non-MANUAL) transactions."""
    categorizer = load_categorizer_from_db()
    where = "category_source != 'MANUAL'" if include_all_non_manual else "category_source = 'FALLBACK'"
    rows, _ = fetch_all(
        f"SELECT id, raw_description, merchant_name, direction, category_id, category_source FROM transactions WHERE {where}"
    )
    updated = 0
    with pool.connection() as conn:
        with conn.cursor() as cur:
            for r in rows:
                res = categorizer.categorize(r["raw_description"], r["merchant_name"], r["direction"])
                if res.category_id and (res.category_id != r["category_id"] or res.source != r["category_source"]):
                    cur.execute(
                        "UPDATE transactions SET category_id = %s, category_source = %s WHERE id = %s",
                        (res.category_id, res.source, r["id"]),
                    )
                    updated += 1
    return {"checked": len(rows), "updated": updated}
