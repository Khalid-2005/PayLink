from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from threading import Lock
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field


class TopUpResult(str, Enum):
    SUCCESS = "success"
    FAILED = "failed"


class TopUpRequest(BaseModel):
    phone_number: str = Field(min_length=6, max_length=30)
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    payment_reference: str = Field(min_length=1, max_length=100)
    callback_url: str | None = Field(default=None, max_length=500)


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


def create_topupnet_router(callback_url: str | None = None) -> APIRouter:
    """Create an isolated, deterministic TopUpNet mock API.

    The callback trigger returns the callback payload instead of posting it to
    PayLink. This keeps the mock independent until B confirms the callback
    endpoint, authentication and event contract.
    """
    router = APIRouter(prefix="/mock-billers/topupnet", tags=["Mock TopUpNet"])

    transactions: dict[UUID, TopUpTransaction] = {}
    callbacks: dict[UUID, dict] = {}
    lock = Lock()

    @router.post("/topups", status_code=202)
    def create_topup(payload: TopUpRequest):
        transaction = TopUpTransaction(
            transaction_id=uuid4(),
            phone_number=payload.phone_number,
            amount=payload.amount,
            payment_reference=payload.payment_reference,
            callback_url=payload.callback_url or callback_url,
            accepted_at=datetime.now(UTC),
        )

        with lock:
            transactions[transaction.transaction_id] = transaction

        return {
            "transaction_id": str(transaction.transaction_id),
            "status": "accepted",
            "payment_reference": transaction.payment_reference,
            "message": ("Top-up accepted; final result will arrive asynchronously."),
        }

    @router.post("/transactions/{transaction_id}/callback")
    def trigger_callback(
        transaction_id: UUID,
        payload: CallbackRequest,
    ):
        # The entire check-create-store operation must be atomic.
        with lock:
            transaction = transactions.get(transaction_id)

            if transaction is None:
                raise HTTPException(
                    status_code=404,
                    detail="Transaction not found",
                )

            existing_callback = callbacks.get(transaction_id)

            if existing_callback is not None:
                return {
                    "status": "callback_generated",
                    "callback": existing_callback,
                    "duplicate_delivery": True,
                }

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

            # Save callback and transaction state before releasing the lock.
            callbacks[transaction_id] = callback

            transactions[transaction_id] = transaction.model_copy(
                update={"callback_sent": True}
            )

            return {
                "status": "callback_generated",
                "callback": callback,
                "duplicate_delivery": False,
            }

    @router.get("/transactions/{transaction_id}")
    def get_transaction(transaction_id: UUID):
        with lock:
            transaction = transactions.get(transaction_id)

            if transaction is None:
                raise HTTPException(
                    status_code=404,
                    detail="Transaction not found",
                )

            return transaction

    return router
