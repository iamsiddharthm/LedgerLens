"""Application configuration loaded from environment variables / .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote_plus

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    app_name: str = os.getenv("APP_NAME", "LedgerLens - Automated Expense & Subscription Analyzer")
    app_env: str = os.getenv("APP_ENV", "development")
    app_host: str = os.getenv("APP_HOST", "127.0.0.1")
    app_port: int = int(os.getenv("APP_PORT", "8000"))

    database_url: str = os.getenv("DATABASE_URL", "").strip()
    pg_host: str = os.getenv("PGHOST", "127.0.0.1")
    pg_port: int = int(os.getenv("PGPORT", "5432"))
    pg_user: str = os.getenv("PGUSER", "postgres")
    pg_password: str = os.getenv("PGPASSWORD", "")
    pg_database: str = os.getenv("PGDATABASE", "expense_analyzer")
    pg_pool_min: int = int(os.getenv("PG_POOL_MIN", "1"))
    pg_pool_max: int = int(os.getenv("PG_POOL_MAX", "8"))
    pg_connect_timeout: int = int(os.getenv("PG_CONNECT_TIMEOUT", "5"))

    max_upload_mb: int = int(os.getenv("MAX_UPLOAD_MB", "10"))

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    def build_dsn(self, dbname: str | None = None) -> str:
        if self.database_url and dbname is None:
            return self.database_url
        target_db = dbname or self.pg_database
        user = quote_plus(self.pg_user)
        pwd = quote_plus(self.pg_password)
        return f"postgresql://{user}:{pwd}@{self.pg_host}:{self.pg_port}/{quote_plus(target_db)}"


settings = Settings()
