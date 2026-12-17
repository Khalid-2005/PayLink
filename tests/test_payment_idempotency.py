
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models.bill_inquiry import BillInquiry, BillInquiryStatus
from app.models.payment import Payment, PaymentStatus
from app.models.user import UserAccount
from app.models.wallet_hold import WalletHold
from app.services import payment_service, wallet_service
from app.services.payment_service import (
    IdempotencyConflictError,
    InquiryConsumedError,
)
from app.services.payment_state import claim_payment_for_biller


def _inquiry(env):
    with env.SessionLocal() as db:
        customer = db.get(UserAccount, env.customer_id)
        return payment_service.create_bill_inquiry(
            db,
            customer=customer,
            service_id=env.service_id,
            input_values={"meter_number": "M-100"},
            gateway=env.gateway,
        )


def _pay(env, reference, key):
    with env.SessionLocal() as db:
        customer = db.get(UserAccount, env.customer_id)
        return payment_service.create_payment(
            db,
            customer=customer,
            inquiry_reference=reference,
            idempotency_key=key,
            gateway=env.gateway,
        )


def test_same_idempotency_key_returns_original_payment(payment_env):
    payment_env.fund(Decimal("500.00"))
    inquiry = _inquiry(payment_env)

    first = _pay(payment_env, inquiry["reference"], "same-key")
    second = _pay(payment_env, inquiry["reference"], "same-key")

    assert first["duplicate"] is False
    assert second["duplicate"] is True
    assert second["id"] == first["id"]
    assert second["status"] == first["status"]
    assert len(payment_env.adapter.pay_calls) == 1

    with payment_env.SessionLocal() as db:
        payments = db.scalars(select(Payment)).all()
        holds = db.scalars(select(WalletHold)).all()

        assert len(payments) == 1
        assert len(holds) == 1


def test_same_key_for_different_inquiry_conflicts(payment_env):
    payment_env.fund(Decimal("500.00"))
    first_inquiry = _inquiry(payment_env)
    _pay(payment_env, first_inquiry["reference"], "shared-key")

    second_inquiry = _inquiry(payment_env)

    with pytest.raises(IdempotencyConflictError):
        _pay(payment_env, second_inquiry["reference"], "shared-key")


def test_different_key_for_same_inquiry_conflicts(payment_env):
    payment_env.fund(Decimal("500.00"))
    inquiry = _inquiry(payment_env)
    _pay(payment_env, inquiry["reference"], "key-one")

    with pytest.raises(InquiryConsumedError):
        _pay(payment_env, inquiry["reference"], "key-two")

    assert len(payment_env.adapter.pay_calls) == 1


def test_duplicate_while_sent_to_biller_does_not_call_biller_again(
    payment_env,
):
    payment_env.fund(Decimal("500.00"))
    unique = uuid.uuid4().hex[:10]

    with payment_env.SessionLocal() as db:
        payment = Payment(
            reference=f"INFLIGHT-{unique}",
            idempotency_key="inflight-key",
            wallet_id=payment_env.wallet_id,
            customer_id=payment_env.customer_id,
            service_id=payment_env.service_id,
            amount=Decimal("100.00"),
            fee_amount=Decimal("0.00"),
            commission_amount=Decimal("0.00"),
            total_amount=Decimal("100.00"),
        )
        db.add(payment)
        db.commit()
        db.refresh(payment)

        wallet_service.create_wallet_hold(
            db=db,
            wallet_id=payment_env.wallet_id,
            payment_id=payment.id,
            actor_user_id=payment_env.customer_id,
            actor_role="CUSTOMER",
        )
        claim_payment_for_biller(db, payment.id)

        payment = db.get(Payment, payment.id)
        inquiry = payment_service.create_bill_inquiry(
            db,
            customer=db.get(UserAccount, payment_env.customer_id),
            service_id=payment_env.service_id,
            input_values={"meter_number": "M-100"},
            gateway=payment_env.gateway,
        )
        payment.inquiry_id = db.scalar(
            select(payment_service.BillInquiry.id).where(
                payment_service.BillInquiry.reference
                == inquiry["reference"]
            )
        )
        db.commit()

    result = _pay(payment_env, inquiry["reference"], "inflight-key")

    assert result["duplicate"] is True
    assert result["status"] == "SentToBiller"
    assert payment_env.adapter.pay_calls == []


def test_concurrent_same_key_returns_duplicate_not_consumed_conflict(
    payment_env,
):
    payment_env.fund(Decimal("500.00"))
    inquiry = _inquiry(payment_env)

    with payment_env.SessionLocal() as db:
        customer = db.get(UserAccount, payment_env.customer_id)
        original_scalar = db.scalar
        race = {"injected": False, "payment_id": None}

        def scalar_with_race(statement, *args, **kwargs):
            result = original_scalar(statement, *args, **kwargs)

            if not race["injected"]:
                race["injected"] = True
                inquiry_row = original_scalar(
                    select(BillInquiry).where(
                        BillInquiry.reference == inquiry["reference"]
                    )
                )
                racer = Payment(
                    reference=f"RACE-{uuid.uuid4().hex[:10]}",
                    idempotency_key="race-key",
                    wallet_id=payment_env.wallet_id,
                    customer_id=payment_env.customer_id,
                    service_id=payment_env.service_id,
                    inquiry_id=inquiry_row.id,
                    amount=Decimal("100.00"),
                    fee_amount=Decimal("0.00"),
                    commission_amount=Decimal("0.00"),
                    total_amount=Decimal("100.00"),
                    status=PaymentStatus.UNKNOWN,
                )
                db.add(racer)
                inquiry_row.status = BillInquiryStatus.CONSUMED
                inquiry_row.consumed_at = datetime.now(timezone.utc)
                db.commit()
                race["payment_id"] = racer.id

            return result

        db.scalar = scalar_with_race
        result = payment_service.create_payment(
            db,
            customer=customer,
            inquiry_reference=inquiry["reference"],
            idempotency_key="race-key",
            gateway=payment_env.gateway,
        )

    assert result["duplicate"] is True
    assert result["id"] == race["payment_id"]
    assert result["status"] == PaymentStatus.UNKNOWN.value
    assert payment_env.adapter.pay_calls == []

    with payment_env.SessionLocal() as db:
        payments = db.scalars(
            select(Payment).where(Payment.idempotency_key == "race-key")
        ).all()
        assert len(payments) == 1
