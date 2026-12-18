
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.billers.base import (
    BillerError,
)
from app.integrations.billers.config import get_biller_timeout
from app.integrations.billers.registry import (
    BillerGateway,
    UnsupportedBiller,
)
from app.models.biller import Biller
from app.models.biller_service import BillerService
from app.models.payment import Payment, PaymentStatus
from app.models.wallet_hold import HoldStatus, WalletHold
from app.services import commission_service, wallet_service
from app.services.payment_state import (
    RETRY_SCHEDULE_MINUTES,
    mark_payment_unknown,
    next_retry_time,
    transition_payment,
)


def _normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def process_due_requeries(
    db: Session,
    *,
    now: datetime,
    gateway: BillerGateway,
    limit: int = 50,
) -> int:
    """
    Re-query Unknown payments that are due for a status check.

    Returns the number of payments processed.
    """
    now_utc = _normalize_utc(now)

    candidates = db.scalars(
        select(Payment)
        .where(
            Payment.status == PaymentStatus.UNKNOWN,
            Payment.retry_count < len(RETRY_SCHEDULE_MINUTES),
            Payment.next_retry_at.is_not(None),
            Payment.next_retry_at <= now_utc,
        )
        .order_by(Payment.next_retry_at, Payment.created_at)
        .with_for_update()
        .limit(limit)
    ).all()

    processed = 0

    for payment in candidates:
        service = db.get(BillerService, payment.service_id)

        if service is None:
            _schedule_next_retry(
                db,
                payment,
                reason="Re-query skipped: the payment service no longer exists.",
            )
            db.commit()
            processed += 1
            continue

        biller = db.get(Biller, service.biller_id)

        if biller is None:
            _schedule_next_retry(
                db,
                payment,
                reason="Re-query skipped: the biller no longer exists.",
            )
            db.commit()
            processed += 1
            continue

        hold = db.scalar(
            select(WalletHold).where(
                WalletHold.payment_id == payment.id,
                WalletHold.status == HoldStatus.ACTIVE,
            )
        )

        try:
            adapter = gateway.get_adapter(biller)
            result = adapter.query_status(payment.reference)
        except (BillerError, UnsupportedBiller) as exc:
            _schedule_next_retry(
                db,
                payment,
                reason=f"Re-query failed: {exc}",
            )
            db.commit()
            processed += 1
            continue

        if result.outcome == "COMPLETED":
            if hold is not None:
                wallet_service.capture_wallet_hold(
                    db=db,
                    wallet_id=payment.wallet_id,
                    hold_id=hold.id,
                    actor_user_id=payment.customer_id,
                    actor_role="SYSTEM",
                    biller_reference=result.biller_reference,
                )
            else:
                payment.biller_reference = result.biller_reference
                transition_payment(
                    db,
                    payment,
                    PaymentStatus.COMPLETED,
                    reason="A re-query confirmed the payment completed.",
                    actor_role="SYSTEM",
                )
                commission_service.credit_agent_commission(db, payment)
            db.commit()
        elif result.outcome == "FAILED":
            if hold is not None:
                wallet_service.release_wallet_hold(
                    db=db,
                    wallet_id=payment.wallet_id,
                    hold_id=hold.id,
                    actor_user_id=payment.customer_id,
                    actor_role="SYSTEM",
                    failure_code=result.failure_code or "BILLER_REJECTED",
                    failure_reason=(
                        result.failure_message
                        or "A re-query confirmed the payment failed."
                    ),
                )
            else:
                transition_payment(
                    db,
                    payment,
                    PaymentStatus.FAILED,
                    reason=(
                        result.failure_message
                        or "A re-query confirmed the payment failed."
                    ),
                    actor_role="SYSTEM",
                )
                transition_payment(
                    db,
                    payment,
                    PaymentStatus.REFUNDED,
                    reason="No active hold remained for the failed payment.",
                    actor_role="SYSTEM",
                )
            db.commit()
        else:
            _schedule_next_retry(
                db,
                payment,
                reason="The biller reported the payment is still pending.",
            )
            db.commit()

        processed += 1

    return processed


def _schedule_next_retry(
    db: Session,
    payment: Payment,
    *,
    reason: str,
) -> None:
    payment.retry_count += 1
    payment.next_retry_at = next_retry_time(payment)

    transition_payment(
        db,
        payment,
        PaymentStatus.UNKNOWN,
        reason=reason,
        actor_role="SYSTEM",
        details={
            "retry_count": payment.retry_count,
            "next_retry_at": (
                payment.next_retry_at.isoformat()
                if payment.next_retry_at is not None
                else None
            ),
        },
    )
    db.flush()


def recover_stale_sent_to_biller(
    db: Session,
    *,
    now: datetime,
    timeout_seconds: float | None = None,
) -> int:
    """
    Move SentToBiller payments that never received a biller response
    and are past the biller timeout to Unknown.
    """
    timeout = (
        timeout_seconds
        if timeout_seconds is not None
        else get_biller_timeout()
    )
    cutoff = _normalize_utc(now) - timedelta(seconds=timeout)

    candidates = db.scalars(
        select(Payment).where(
            Payment.status == PaymentStatus.SENT_TO_BILLER,
            Payment.biller_reference.is_(None),
        )
    ).all()

    recovered = 0

    for payment in candidates:
        reference_time = payment.updated_at or payment.created_at

        if reference_time is None:
            continue

        if _normalize_utc(reference_time) > cutoff:
            continue

        mark_payment_unknown(
            db,
            payment.id,
            (
                "No response was received from the biller within "
                f"{timeout:g} seconds."
            ),
            now=_normalize_utc(now),
            actor_user_id=None,
            actor_role="SYSTEM",
        )
        recovered += 1

    return recovered


def apply_reconciliation_outcome(
    db: Session,
    *,
    payment_id: uuid.UUID,
    received: bool,
    evidence: str = "",
) -> Payment:
    payment = db.scalar(
        select(Payment)
        .where(Payment.id == payment_id)
        .with_for_update()
    )

    if payment is None:
        raise LookupError("Payment not found.")

    if payment.status != PaymentStatus.UNKNOWN:
        return payment

    hold = db.scalar(
        select(WalletHold).where(
            WalletHold.payment_id == payment.id
        )
    )

    if hold is None:
        raise LookupError("Wallet hold not found for this payment.")

    if received:
        wallet_service.capture_wallet_hold(
            db=db,
            wallet_id=payment.wallet_id,
            hold_id=hold.id,
            actor_user_id=payment.customer_id,
            actor_role="SYSTEM",
            biller_reference=evidence or payment.biller_reference,
        )
    else:
        wallet_service.release_wallet_hold(
            db=db,
            wallet_id=payment.wallet_id,
            hold_id=hold.id,
            actor_user_id=payment.customer_id,
            actor_role="SYSTEM",
            failure_code="RECONCILIATION_NOT_RECEIVED",
            failure_reason=(
                evidence
                or "Reconciliation confirmed the biller did not receive "
                "the payment."
            ),
        )

    return db.get(Payment, payment.id)
