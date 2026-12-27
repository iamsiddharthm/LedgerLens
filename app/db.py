"""PostgreSQL connection pool (psycopg 3) & parameterized query helpers."""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from decimal import Decimal
from typing import Any, Generator, Sequence

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import settings


class DatabaseUnavailableError(RuntimeError):
    """Raised when PostgreSQL cannot be reached or is not yet configured."""


class PostgresPoolManager:
    """Lazy-initialized psycopg 3 ConnectionPool with dict_row & clean shutdown."""

    def __init__(self) -> None:
        self._pool: ConnectionPool | None = None
        self._lock = threading.Lock()

    def _get_pool(self) -> ConnectionPool:
        if self._pool is not None:
            return self._pool
        with self._lock:
            if self._pool is None:
                dsn = settings.build_dsn()
                try:
                    p = ConnectionPool(
                        conninfo=dsn,
                        min_size=settings.pg_pool_min,
                        max_size=max(2, settings.pg_pool_max),
                        timeout=settings.pg_connect_timeout,
                        kwargs={
                            "row_factory": dict_row,
                            "connect_timeout": settings.pg_connect_timeout,
                            "autocommit": False,
                        },
                        open=False,
                    )
                    p.open(wait=True, timeout=settings.pg_connect_timeout)
                    self._pool = p
                except Exception as exc:
                    raise DatabaseUnavailableError(
                        f"Cannot connect to PostgreSQL at {settings.pg_host}:{settings.pg_port}/"
                        f"{settings.pg_database}: {exc}"
                    ) from exc
            return self._pool

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[dict[str, Any]], None, None]:
        p = self._get_pool()
        try:
            with p.connection(timeout=settings.pg_connect_timeout) as conn:
                try:
                    yield conn
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
        except psycopg.OperationalError as exc:
            raise DatabaseUnavailableError(
                f"PostgreSQL connection error at {settings.pg_host}:{settings.pg_port}/"
                f"{settings.pg_database}: {exc}"
            ) from exc

    def close_all(self) -> None:
        with self._lock:
            if self._pool is not None:
                try:
                    self._pool.close()
                finally:
                    self._pool = None


pool = PostgresPoolManager()


def serialize_value(val: Any) -> Any:
    """Convert PostgreSQL Decimal/date/timestamp types cleanly for JSON responses."""
    if isinstance(val, Decimal):
        return float(val)
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return val


def serialize_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: serialize_value(v) for k, v in row.items()} for row in rows]


def display_sql(sql: str) -> str:
    """Trim SQL text for inspection drawer display."""
    return sql.strip()


def fetch_all(sql: str, params: Sequence[Any] | None = None) -> tuple[list[dict[str, Any]], float]:
    """Execute a parameterized SELECT/WITH query and return (rows, elapsed_ms)."""
    start = time.perf_counter()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, tuple(params) if params else None)
            rows = list(cur.fetchall())
    elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
    return serialize_rows(rows), elapsed_ms


def fetch_one(sql: str, params: Sequence[Any] | None = None) -> dict[str, Any] | None:
    rows, _ = fetch_all(sql, params)
    return rows[0] if rows else None


def execute_write(sql: str, params: Sequence[Any] | None = None) -> tuple[int, Any]:
    """Execute INSERT/UPDATE/DELETE and return (rowcount, optional RETURNING id)."""
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, tuple(params) if params else None)
            returned_id = None
            if cur.description is not None:
                row = cur.fetchone()
                if row:
                    returned_id = row.get("id")
            return int(cur.rowcount or 0), returned_id


def _flatten_pg_plan(node: dict[str, Any], out: list[dict[str, Any]], depth: int = 0) -> None:
    indent = "  " * depth
    detail_parts = []
    if node.get("Filter"):
        detail_parts.append(f"Filter: {node['Filter']}")
    if node.get("Index Cond"):
        detail_parts.append(f"Cond: {node['Index Cond']}")
    if node.get("Group Key"):
        detail_parts.append(f"Group: {', '.join(node['Group Key'])}")
    out.append({
        "table": f"{indent}{node.get('Relation Name') or node.get('CTE Name') or '—'}",
        "type": node.get("Node Type", "—"),
        "key": node.get("Index Name") or "—",
        "rows": node.get("Plan Rows"),
        "cost": node.get("Total Cost"),
        "Extra": " | ".join(detail_parts),
    })
    for child in node.get("Plans") or []:
        _flatten_pg_plan(child, out, depth + 1)


def explain_query(sql: str, params: Sequence[Any] | None = None) -> list[dict[str, Any]]:
    """Run PostgreSQL EXPLAIN (FORMAT JSON) on a read-only SELECT/WITH statement."""
    stripped = sql.strip().lstrip("(").upper()
    if not (stripped.startswith("SELECT") or stripped.startswith("WITH")):
        raise ValueError("EXPLAIN is restricted to read-only SELECT/WITH statements.")
    rows, _ = fetch_all(f"EXPLAIN (FORMAT JSON) {sql}", params)
    if not rows:
        return []
    plan_doc = rows[0].get("QUERY PLAN") or []
    flattened: list[dict[str, Any]] = []
    if isinstance(plan_doc, list) and plan_doc:
        top = plan_doc[0].get("Plan")
        if isinstance(top, dict):
            _flatten_pg_plan(top, flattened)
    return flattened


def check_health() -> dict[str, Any]:
    """Return PostgreSQL connectivity, server version, table counts, and pg_indexes."""
    try:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SHOW server_version")
                ver_row = cur.fetchone() or {}
                cur.execute("SELECT current_database() AS db_name")
                db_row = cur.fetchone() or {}
                cur.execute(
                    """
                    SELECT relname AS table_name, GREATEST(0, n_live_tup)::bigint AS table_rows
                    FROM pg_stat_user_tables
                    WHERE schemaname = 'public'
                    ORDER BY relname
                    """
                )
                tables = list(cur.fetchall())
                cur.execute(
                    """
                    SELECT
                        tablename AS table_name,
                        indexname AS index_name,
                        substring(indexdef FROM 'USING ([^ ]+)') AS index_type,
                        substring(indexdef FROM '(\\(.*)') AS columns
                    FROM pg_indexes
                    WHERE schemaname = 'public'
                    ORDER BY tablename, indexname
                    """
                )
                indexes = list(cur.fetchall())
        return {
            "status": "ok",
            "database": "connected",
            "engine": "PostgreSQL",
            "pg_version": ver_row.get("server_version"),
            "schema": db_row.get("db_name"),
            "tables": serialize_rows(tables),
            "indexes": serialize_rows(indexes),
        }
    except DatabaseUnavailableError as exc:
        return {
            "status": "degraded",
            "database": "disconnected",
            "engine": "PostgreSQL",
            "host": settings.pg_host,
            "port": settings.pg_port,
            "schema": settings.pg_database,
            "error": str(exc),
        }
