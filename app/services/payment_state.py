import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.outbox_event import OutboxEvent
from app.models.payment import Payment, PaymentStatus
from app.models.payment_status_history import PaymentStatusHistory


class InvalidPaymentTransition(Exception):
    pass


ALLOWED_TRANSITIONS: dict[PaymentStatus, set[PaymentStatus]] = {
    PaymentStatus.INITIATED: {
        PaymentStatus.FUNDS_HELD,
        PaymentStatus.REJECTED,
    },
    PaymentStatus.FUNDS_HELD: {
        PaymentStatus.SENT_TO_BILLER,
        # Direct capture/release are internal wallet-service recovery paths.
        PaymentStatus.COMPLETED,
        PaymentStatus.FAILED,
    },
    PaymentStatus.SENT_TO_BILLER: {
        PaymentStatus.COMPLETED,
        PaymentStatus.FAILED,
        PaymentStatus.UNKNOWN,
    },
    PaymentStatus.UNKNOWN: {
        PaymentStatus.COMPLETED,
        PaymentStatus.FAILED,
        PaymentStatus.UNKNOWN,
    },
    PaymentStatus.FAILED: {
        PaymentStatus.REFUNDED,
    },
    PaymentStatus.COMPLETED: set(),
    PaymentStatus.REJECTED: set(),
    PaymentStatus.REFUNDED: set(),
}

TERMINAL_STATUSES = {
    PaymentStatus.COMPLETED,
    PaymentStatus.REJECTED,
    PaymentStatus.REFUNDED,
}

RETRY_SCHEDULE_MINUTES = (1, 5, 15)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def transition_payment(
    db: Session,
    payment: Payment,
    to_status: PaymentStatus,
    *,
    reason: str,
    actor_user_id: uuid.UUID | None = None,
    actor_role: str = "SYSTEM",
    # Deliberate deviation: "details" rather than "metadata" because
    # SQLAlchemy Declarative reserves the "metadata" attribute.
    details: dict | None = None,
) -> PaymentStatusHistory:
    from_status = payment.status

    if from_status == to_status:
        if to_status != PaymentStatus.UNKNOWN:
            raise InvalidPaymentTransition(
                f"Payment is already in the {to_status.value} state."
            )
    elif to_status not in ALLOWED_TRANSITIONS.get(from_status, set()):
        raise InvalidPaymentTransition(
            f"Cannot change payment status from "
            f"{from_status.value} to {to_status.value}."
        )

    payment.status = to_status

    if to_status == PaymentStatus.COMPLETED:
        payment.completed_at = utcnow()
        payment.next_retry_at = None
        # A confirmed completion supersedes any earlier timeout/reconciliation
        # failure details. Keep unknown_at for audit history.
        payment.failure_code = None
        payment.failure_reason = None
    elif to_status == PaymentStatus.UNKNOWN:
        if payment.unknown_at is None:
            payment.unknown_at = utcnow()
    elif to_status in TERMINAL_STATUSES or to_status == PaymentStatus.FAILED:
        payment.next_retry_at = None

    history = PaymentStatusHistory(
        payment_id=payment.id,
        from_status=from_status,
        to_status=to_status,
        reason=reason,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        details=details,
    )

    db.add(history)
    db.flush()

    if from_status != to_status and to_status in {
        PaymentStatus.COMPLETED,
        PaymentStatus.FAILED,
    }:
        event_status = to_status.value.lower()
        db.add(
            OutboxEvent(
                event_key=f"payment:{payment.id}:{event_status}",
                event_type=f"payment.{event_status}",
                aggregate_type="payment",
                aggregate_id=payment.id,
                payload={
                    "event_version": 1,
                    "payment_id": str(payment.id),
                    "payment_reference": payment.reference,
                    "customer_id": str(payment.customer_id),
                    "agent_id": str(payment.agent_id) if payment.agent_id else None,
                    "status": to_status.value,
                    "amount": str(payment.amount),
                    "fee_amount": str(payment.fee_amount),
                    "commission_amount": str(payment.commission_amount),
                    "failure_code": payment.failure_code,
                    "failure_reason": payment.failure_reason,
                    "occurred_at": utcnow().isoformat(),
                },
            )
        )
        db.flush()

    return history


def claim_payment_for_biller(
    db: Session,
    payment_id: uuid.UUID,
) -> tuple[Payment, bool]:
    """
    Atomically move a payment from FundsHeld to SentToBiller.

    Only the caller that wins this transition may call the biller.
    """
    payment = db.scalar(
        select(Payment).where(Payment.id == payment_id).with_for_update()
    )

    if payment is None:
        raise LookupError("Payment not found.")

    if payment.status != PaymentStatus.FUNDS_HELD:
        return payment, False

    actor_user_id = payment.agent_id or payment.customer_id
    actor_role = "AGENT" if payment.agent_id is not None else "CUSTOMER"

    transition_payment(
        db,
        payment,
        PaymentStatus.SENT_TO_BILLER,
        reason="Payment request sent to the biller.",
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )

    db.commit()
    db.refresh(payment)

    return payment, True


def mark_payment_unknown(
    db: Session,
    payment_id: uuid.UUID,
    reason: str,
    failure_code: str = "BILLER_TIMEOUT",
    now: datetime | None = None,
    actor_user_id: uuid.UUID | None = None,
    actor_role: str | None = None,
) -> Payment:
    payment = db.scalar(
        select(Payment).where(Payment.id == payment_id).with_for_update()
    )

    if payment is None:
        raise LookupError("Payment not found.")

    if payment.status == PaymentStatus.UNKNOWN:
        return payment

    if payment.status != PaymentStatus.SENT_TO_BILLER:
        raise InvalidPaymentTransition(
            "Only a SentToBiller payment can become Unknown."
        )

    current = now or utcnow()
    payment.failure_code = failure_code
    payment.failure_reason = reason
    payment.unknown_at = current
    payment.retry_count = 0
    payment.next_retry_at = current + timedelta(minutes=RETRY_SCHEDULE_MINUTES[0])

    if actor_role is None:
        resolved_actor_role = "AGENT" if payment.agent_id is not None else "CUSTOMER"
        resolved_actor_user_id = (
            actor_user_id
            if actor_user_id is not None
            else (payment.agent_id or payment.customer_id)
        )
    else:
        resolved_actor_role = actor_role
        resolved_actor_user_id = actor_user_id

    transition_payment(
        db,
        payment,
        PaymentStatus.UNKNOWN,
        reason=reason,
        actor_user_id=resolved_actor_user_id,
        actor_role=resolved_actor_role,
    )

    db.commit()
    db.refresh(payment)

    return payment


def next_retry_time(payment: Payment) -> datetime | None:
    """Return the next scheduled retry time for an Unknown payment."""
    if payment.retry_count >= len(RETRY_SCHEDULE_MINUTES):
        return None

    base = payment.unknown_at or payment.updated_at
    return base + timedelta(minutes=RETRY_SCHEDULE_MINUTES[payment.retry_count])
