"""Unusual spending spike & duplicate debit endpoints."""

from fastapi import APIRouter, HTTPException, Query

from app.schemas import AnomalyDismissRequest
from app.services import anomalies as svc

router = APIRouter(prefix="/api/anomalies", tags=["anomalies"])


@router.get("")
def list_anomalies(
    include_dismissed: bool = False,
    month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$"),
):
    return svc.get_anomalies(include_dismissed=include_dismissed, month=month)


@router.post("/{txn_id}/dismiss")
def dismiss(txn_id: int, payload: AnomalyDismissRequest):
    svc.dismiss_anomaly(txn_id, payload.reason)
    return {"transaction_id": txn_id, "dismissed": True}


@router.delete("/{txn_id}/dismiss")
def restore(txn_id: int):
    affected = svc.restore_anomaly(txn_id)
    if affected == 0:
        raise HTTPException(status_code=404, detail="Dismissal record not found.")
    return {"transaction_id": txn_id, "dismissed": False}
