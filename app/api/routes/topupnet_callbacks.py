import hashlib
import hmac
import json
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.integrations.billers.config import get_topupnet_callback_secret
from app.models.payment import Payment
from app.models.topupnet_callback import TopUpNetCallback
from app.services.payment_retry_service import apply_reconciliation_outcome

router = APIRouter(prefix="/api/v1/callbacks", tags=["Biller Callbacks"])


def _verify_signature(raw: bytes, timestamp: str | None, signature: str | None) -> bool:
    if not timestamp or not signature:
        return False
    try:
        sent_at = int(timestamp)
    except ValueError:
        return False
    if abs(int(time.time()) - sent_at) > 300:
        return False
    signed = timestamp.encode("ascii") + b"." + raw
    digest = hmac.new(get_topupnet_callback_secret().encode(), signed, hashlib.sha256).hexdigest()
    expected = f"sha256={digest}"
    return hmac.compare_digest(expected, signature)


@router.post("/topupnet", status_code=200)
async def receive_topupnet_callback(
    request: Request,
    db: Session = Depends(get_db),
    x_topupnet_timestamp: str | None = Header(default=None),
    x_topupnet_signature: str | None = Header(default=None),
):
    raw = await request.body()
    if not _verify_signature(raw, x_topupnet_timestamp, x_topupnet_signature):
        raise HTTPException(status_code=401, detail="Invalid or expired TopUpNet signature")
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid callback JSON") from exc
    required = ("callback_id", "payment_reference", "transaction_id", "status", "amount")
    if not isinstance(payload, dict) or any(not payload.get(key) for key in required):
        raise HTTPException(status_code=422, detail="Callback is missing required fields")
    status = str(payload["status"]).lower()
    if status not in {"success", "failed"}:
        raise HTTPException(status_code=422, detail="Unsupported callback status")

    existing = db.scalar(select(TopUpNetCallback).where(TopUpNetCallback.callback_id == str(payload["callback_id"])).with_for_update())
    if existing is not None:
        existing.duplicate_count += 1
        db.commit()
        return {"status": "duplicate_ignored", "callback_id": existing.callback_id, "duplicate_count": existing.duplicate_count}

    payment = db.scalar(select(Payment).where(Payment.reference == str(payload["payment_reference"])).with_for_update())
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment reference not found")
    try:
        callback_amount = Decimal(str(payload["amount"]))
    except InvalidOperation as exc:
        raise HTTPException(status_code=422, detail="Invalid callback amount") from exc
    if callback_amount != payment.amount:
        raise HTTPException(status_code=409, detail="Callback amount does not match payment")
    if payment.biller_reference and payment.biller_reference != str(payload["transaction_id"]):
        raise HTTPException(status_code=409, detail="Callback transaction does not match payment")

    try:
        callback = TopUpNetCallback(
            callback_id=str(payload["callback_id"]),
            payment_reference=payment.reference,
            payload=payload,
            processing_result="RECEIVED",
        )
        db.add(callback)
        db.flush()
        updated = apply_reconciliation_outcome(
            db,
            payment_id=payment.id,
            received=(status == "success"),
            evidence=(str(payload.get("transaction_id")) if status == "success" else str(payload.get("failure_reason") or "TopUpNet reported failure.")),
        )
        callback.processed_at = datetime.now(timezone.utc)
        callback.processing_result = updated.status.value.upper()
        db.commit()
        return {"status": "processed", "callback_id": callback.callback_id, "payment_status": updated.status.value}
    except IntegrityError:
        db.rollback()
        duplicate = db.scalar(select(TopUpNetCallback).where(TopUpNetCallback.callback_id == str(payload["callback_id"])))
        if duplicate is None:
            raise
        duplicate.duplicate_count += 1
        db.commit()
        return {"status": "duplicate_ignored", "callback_id": duplicate.callback_id, "duplicate_count": duplicate.duplicate_count}
    except Exception:
        db.rollback()
        raise
