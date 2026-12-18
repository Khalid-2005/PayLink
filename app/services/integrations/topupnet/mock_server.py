import hashlib
import hmac
import os
import time
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from threading import Lock
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field


class TopUpResult(str, Enum):
    SUCCESS = "success"
    FAILED = "failed"


class TopUpRequest(BaseModel):
    phone_number: str = Field(min_length=6, max_length=30)
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    payment_reference: str = Field(min_length=1, max_length=100)
    invoice_reference: str | None = None


class InquiryRequest(BaseModel):
    phone_number: str = Field(min_length=6, max_length=30)
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    service_id: str


class CallbackRequest(BaseModel):
    result: TopUpResult
    failure_reason: str | None = Field(default=None, max_length=255)


class TopUpTransaction(BaseModel):
    transaction_id: UUID
    phone_number: str
    amount: Decimal
    payment_reference: str
    callback_url: str | None
    accepted_at: datetime
    callback_sent: bool = False
    status: str = "accepted"
    failure_reason: str | None = None


def create_topupnet_router(callback_url: str | None = None) -> APIRouter:
    """TopUpNet mock: accepts a top-up and POSTs a signed asynchronous callback."""
    router = APIRouter(prefix="/mock-billers/topupnet", tags=["Mock TopUpNet"])
    transactions: dict[UUID, TopUpTransaction] = {}
    callbacks: dict[UUID, dict] = {}
    lock = Lock()

    @router.post("/inquiries")
    def inquire(payload: InquiryRequest):
        return {
            "invoice_reference": f"TN-INV-{uuid4().hex[:12].upper()}",
            "phone_number": payload.phone_number,
            "amount": str(payload.amount),
            "status": "valid",
        }

    @router.post("/topups", status_code=202)
    def create_topup(payload: TopUpRequest):
        transaction = TopUpTransaction(
            transaction_id=uuid4(),
            phone_number=payload.phone_number,
            amount=payload.amount,
            payment_reference=payload.payment_reference,
            callback_url=callback_url or os.getenv("TOPUPNET_CALLBACK_URL"),
            accepted_at=datetime.now(UTC),
        )
        with lock:
            transactions[transaction.transaction_id] = transaction
        return {
            "transaction_id": str(transaction.transaction_id),
            "status": "accepted",
            "payment_reference": transaction.payment_reference,
            "message": "Top-up accepted; final result will arrive asynchronously.",
        }

    def deliver(callback: dict, target: str) -> dict:
        raw = __import__("json").dumps(callback, separators=(",", ":"), sort_keys=True).encode()
        timestamp = str(int(time.time()))
        secret = os.getenv("TOPUPNET_CALLBACK_SECRET", "local-topupnet-callback-secret-change-me").encode()
        digest = hmac.new(secret, timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
        try:
            response = httpx.post(
                target,
                content=raw,
                headers={
                    "Content-Type": "application/json",
                    "X-TopUpNet-Timestamp": timestamp,
                    "X-TopUpNet-Signature": f"sha256={digest}",
                },
                timeout=5.0,
            )
        except httpx.RequestError as exc:
            raise HTTPException(status_code=502, detail=f"Callback delivery failed: {exc}") from exc
        if response.status_code >= 400:
            raise HTTPException(status_code=502, detail=f"PayLink callback returned {response.status_code}: {response.text[:200]}")
        return response.json()

    @router.post("/transactions/{transaction_id}/callback")
    def trigger_callback(transaction_id: UUID, payload: CallbackRequest):
        with lock:
            transaction = transactions.get(transaction_id)
            if transaction is None:
                raise HTTPException(status_code=404, detail="Transaction not found")
            callback = callbacks.get(transaction_id)
            duplicate_delivery = callback is not None
            if callback is None:
                callback = {
                    "callback_id": str(uuid4()),
                    "transaction_id": str(transaction.transaction_id),
                    "payment_reference": transaction.payment_reference,
                    "phone_number": transaction.phone_number,
                    "amount": str(transaction.amount),
                    "status": payload.result.value,
                    "failure_reason": payload.failure_reason,
                    "occurred_at": datetime.now(UTC).isoformat(),
                }
                callbacks[transaction_id] = callback
                transactions[transaction_id] = transaction.model_copy(
                    update={"callback_sent": True, "status": payload.result.value, "failure_reason": payload.failure_reason}
                )
            target = transaction.callback_url
        if not target:
            raise HTTPException(status_code=503, detail="TopUpNet callback URL is not configured")
        receipt = deliver(callback, target)
        return {"status": "callback_delivered", "callback": callback, "paylink": receipt, "duplicate_delivery": duplicate_delivery}

    @router.get("/transactions/{transaction_id}")
    def get_transaction(transaction_id: UUID):
        with lock:
            transaction = transactions.get(transaction_id)
            if transaction is None:
                raise HTTPException(status_code=404, detail="Transaction not found")
            return transaction

    return router
