"""Health & PostgreSQL metadata endpoints."""

from fastapi import APIRouter

from app.db import check_health

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health")
def health_check():
    return check_health()
