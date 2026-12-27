"""API smoke & PostgreSQL SQL structure tests (runs against FastAPI TestClient)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from app.services.anomalies import (
    SQL_CATEGORY_MONTH_SURGES,
    SQL_CATEGORY_SPIKES,
    SQL_DUPLICATE_DEBITS,
    SQL_MERCHANT_SURGES,
)
from app.services.analytics import (
    SQL_CATEGORY_BREAKDOWN_MONTH,
    SQL_DAILY_BURN,
    SQL_MONTHLY_SUMMARY,
)
from app.services.subscriptions import SQL_DETECT_SUBSCRIPTIONS

client = TestClient(app)


def test_serves_frontend_index():
    resp = client.get("/")
    assert resp.status_code == 200
    assert "LedgerLens" in resp.text
    assert "PostgreSQL" in resp.text
    assert "chart.umd.min.js" in resp.text


def test_list_and_download_samples():
    resp = client.get("/api/transactions/samples")
    assert resp.status_code == 200
    samples = resp.json()["samples"]
    assert len(samples) == 3
    assert all(s["exists"] for s in samples)

    dl = client.get("/api/transactions/samples/hdfc_upi_messy_sample.csv")
    assert dl.status_code == 200
    assert "HDFC BANK LTD" in dl.text


def test_health_endpoint_shape():
    resp = client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["engine"] == "PostgreSQL"
    assert data["status"] in ("ok", "degraded")
    assert data["database"] in ("connected", "disconnected")


def test_explain_rejects_unknown_query_id():
    resp = client.post("/api/analytics/explain", json={"query_id": "DROP TABLE transactions"})
    assert resp.status_code == 422


def test_sql_queries_use_postgresql_idioms_and_sargable_bounds():
    assert "FILTER (WHERE direction = 'DEBIT')" in SQL_MONTHLY_SUMMARY
    assert "LAG(" in SQL_MONTHLY_SUMMARY
    assert "ROWS BETWEEN 2 PRECEDING AND CURRENT ROW" in SQL_MONTHLY_SUMMARY
    assert "SUM(sc.total_spend) OVER ()" in SQL_CATEGORY_BREAKDOWN_MONTH
    assert "t.txn_date >= %s" in SQL_CATEGORY_BREAKDOWN_MONTH
    assert "TO_CHAR(t.txn_date" not in SQL_CATEGORY_BREAKDOWN_MONTH.split("WHERE")[1]
    assert "generate_series(" in SQL_DAILY_BURN
    assert "STDDEV_POP(" in SQL_DETECT_SUBSCRIPTIONS
    assert "t.txn_date - LAG(" in SQL_DETECT_SUBSCRIPTIONS
    assert "OVER (PARTITION BY t.category_id)::double precision" in SQL_CATEGORY_SPIKES
    assert "GREATEST(" in SQL_CATEGORY_SPIKES
    assert "ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING" in SQL_MERCHANT_SURGES
    assert "(txn_date - prev_date) <= 1" in SQL_DUPLICATE_DEBITS
    assert "ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING" in SQL_CATEGORY_MONTH_SURGES
