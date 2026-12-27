"""FastAPI application entrypoint for LedgerLens."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import BASE_DIR, settings
from app.db import DatabaseUnavailableError, pool
from app.routes import analytics, anomalies, categories, health, subscriptions, transactions

STATIC_DIR = BASE_DIR / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    pool.close_all()


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description=(
        "Automated Expense & Subscription Analyzer built with FastAPI, Pandas, "
        "PostgreSQL window functions, and Chart.js."
    ),
    lifespan=lifespan,
)


@app.exception_handler(DatabaseUnavailableError)
async def db_unavailable_handler(_request: Request, exc: DatabaseUnavailableError):
    return JSONResponse(
        status_code=503,
        content={
            "detail": str(exc),
            "hint": "Ensure PostgreSQL is running, configure .env, and run: python scripts/init_db.py --load-sample",
        },
    )


app.include_router(health.router)
app.include_router(transactions.router)
app.include_router(analytics.router)
app.include_router(subscriptions.router)
app.include_router(anomalies.router)
app.include_router(categories.router)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_index():
    index_path = STATIC_DIR / "index.html"
    return FileResponse(index_path)
