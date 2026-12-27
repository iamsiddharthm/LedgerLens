"""Recurring subscription detection & management endpoints."""

from fastapi import APIRouter, HTTPException

from app.schemas import SubscriptionStatusUpdate
from app.services import subscriptions as svc

router = APIRouter(prefix="/api/subscriptions", tags=["subscriptions"])


@router.get("")
def get_subscriptions():
    return svc.list_subscriptions()


@router.post("/detect")
def rescan_subscriptions():
    return svc.detect_and_sync_subscriptions()


@router.patch("/{sub_id}")
def update_subscription(sub_id: int, payload: SubscriptionStatusUpdate):
    affected = svc.update_subscription_status(sub_id, payload.status)
    if affected == 0:
        raise HTTPException(status_code=404, detail="Subscription not found.")
    return {"id": sub_id, "status": payload.status}
