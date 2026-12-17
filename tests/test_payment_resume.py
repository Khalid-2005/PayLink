
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models.bill_inquiry import BillInquiry
from app.models.payment import Payment, PaymentStatus
from app.models.payment_status_history import PaymentStatusHistory
from app.models.user import UserAccount
from app.models.wallet_hold import HoldStatus, WalletHold
from app.services import payment_service, wallet_service
from app.services.payment_state import (
    claim_payment_for_biller,
    mark_payment_unknown,
)


def _create_linked_payment(
    env,
    *,
    key: str,
    status: PaymentStatus = PaymentStatus.INITIATED,
):
    with env.SessionLocal() as db:
        customer = db.get(UserAccount, env.customer_id)
        inquiry_data = payment_service.create_bill_inquiry(
            db,
            customer=customer,
            service_id=env.service_id,
            input_values={"meter_number": "M-100"},
            gateway=env.gateway,
        )
        inquiry = db.scalar(
            select(BillInquiry).where(
                BillInquiry.reference == inquiry_data["reference"]
            )
        )
        payment = Payment(
            reference=f"RESUME-{uuid.uuid4().hex[:10]}",
            idempotency_key=key,
            wallet_id=env.wallet_id,
            customer_id=env.customer_id,
            service_id=env.service_id,
            inquiry_id=inquiry.id,
            amount=Decimal("100.00"),
            fee_amount=Decimal("0.00"),
            commission_amount=Decimal("0.00"),
            total_amount=Decimal("100.00"),
            status=status,
        )
        db.add(payment)
        db.commit()
        db.refresh(payment)
        return payment.id, inquiry.reference


def _resume(env, payment_id, inquiry_reference):
    with env.SessionLocal() as db:
        payment = db.get(Payment, payment_id)
        customer = db.get(UserAccount, env.customer_id)
        return payment_service.resume_payment(
            db,
            payment,
            env.gateway,
            customer=customer,
            inquiry_reference=inquiry_reference,
        )


def _create_hold(env, payment_id):
    with env.SessionLocal() as db:
        wallet_service.create_wallet_hold(
            db=db,
            wallet_id=env.wallet_id,
            payment_id=payment_id,
            actor_user_id=env.customer_id,
            actor_role="CUSTOMER",
        )


def test_resume_payment_from_initiated_creates_hold_and_completes(
    payment_env,
):
    payment_env.fund(Decimal("500.00"))
    payment_id, reference = _create_linked_payment(
        payment_env,
        key="resume-initiated",
    )

    result = _resume(payment_env, payment_id, reference)

    assert result["duplicate"] is True
    assert result["status"] == PaymentStatus.COMPLETED.value
    assert len(payment_env.adapter.pay_calls) == 1

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, payment_id)
        hold = db.scalar(
            select(WalletHold).where(WalletHold.payment_id == payment_id)
        )
        history = db.scalars(
            select(PaymentStatusHistory)
            .where(PaymentStatusHistory.payment_id == payment_id)
            .order_by(PaymentStatusHistory.created_at)
        ).all()

        assert payment.status == PaymentStatus.COMPLETED
        assert hold.status == HoldStatus.CAPTURED
        assert [entry.to_status for entry in history] == [
            PaymentStatus.FUNDS_HELD,
            PaymentStatus.SENT_TO_BILLER,
            PaymentStatus.COMPLETED,
        ]


def test_resume_payment_from_funds_held_claims_and_completes(payment_env):
    payment_env.fund(Decimal("500.00"))
    payment_id, reference = _create_linked_payment(
        payment_env,
        key="resume-funds-held",
    )
    _create_hold(payment_env, payment_id)

    result = _resume(payment_env, payment_id, reference)

    assert result["duplicate"] is True
    assert result["status"] == PaymentStatus.COMPLETED.value
    assert len(payment_env.adapter.pay_calls) == 1

    with payment_env.SessionLocal() as db:
        hold = db.scalar(
            select(WalletHold).where(WalletHold.payment_id == payment_id)
        )
        assert hold.status == HoldStatus.CAPTURED


def test_resume_payment_from_sent_to_biller_with_reference_captures(
    payment_env,
):
    payment_env.fund(Decimal("500.00"))
    payment_id, reference = _create_linked_payment(
        payment_env,
        key="resume-sent-with-ref",
    )
    _create_hold(payment_env, payment_id)

    with payment_env.SessionLocal() as db:
        claim_payment_for_biller(db, payment_id)
        payment = db.get(Payment, payment_id)
        payment.biller_reference = "EXISTING-BILLER-REF"
        db.commit()

    result = _resume(payment_env, payment_id, reference)

    assert result["duplicate"] is True
    assert result["status"] == PaymentStatus.COMPLETED.value
    assert result["biller_reference"] == "EXISTING-BILLER-REF"
    assert payment_env.adapter.pay_calls == []

    with payment_env.SessionLocal() as db:
        hold = db.scalar(
            select(WalletHold).where(WalletHold.payment_id == payment_id)
        )
        assert hold.status == HoldStatus.CAPTURED


def test_resume_payment_from_inflight_sent_to_biller_does_not_call_biller(
    payment_env,
):
    payment_env.fund(Decimal("500.00"))
    payment_id, reference = _create_linked_payment(
        payment_env,
        key="resume-sent-no-ref",
    )
    _create_hold(payment_env, payment_id)

    with payment_env.SessionLocal() as db:
        claim_payment_for_biller(db, payment_id)

    result = _resume(payment_env, payment_id, reference)

    assert result["duplicate"] is True
    assert result["status"] == PaymentStatus.SENT_TO_BILLER.value
    assert payment_env.adapter.pay_calls == []


def test_resume_payment_from_unknown_returns_unchanged_duplicate(payment_env):
    payment_env.fund(Decimal("500.00"))
    payment_id, reference = _create_linked_payment(
        payment_env,
        key="resume-unknown",
    )
    _create_hold(payment_env, payment_id)

    with payment_env.SessionLocal() as db:
        claim_payment_for_biller(db, payment_id)
        mark_payment_unknown(db, payment_id, "Biller timed out.")

    result = _resume(payment_env, payment_id, reference)

    assert result["duplicate"] is True
    assert result["status"] == PaymentStatus.UNKNOWN.value
    assert payment_env.adapter.pay_calls == []

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, payment_id)
        hold = db.scalar(
            select(WalletHold).where(WalletHold.payment_id == payment_id)
        )
        assert payment.status == PaymentStatus.UNKNOWN
        assert payment.retry_count == 0
        assert hold.status == HoldStatus.ACTIVE


@pytest.mark.parametrize(
    "terminal_status",
    [
        PaymentStatus.COMPLETED,
        PaymentStatus.REJECTED,
        PaymentStatus.REFUNDED,
    ],
)
def test_resume_payment_terminal_state_returns_duplicate(
    payment_env,
    terminal_status,
):
    payment_id, reference = _create_linked_payment(
        payment_env,
        key=f"resume-{terminal_status.value.lower()}",
        status=terminal_status,
    )

    result = _resume(payment_env, payment_id, reference)

    assert result["duplicate"] is True
    assert result["id"] == payment_id
    assert result["status"] == terminal_status.value
    assert payment_env.adapter.pay_calls == []
