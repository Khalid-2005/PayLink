
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models.payment import Payment, PaymentStatus
from app.models.payment_status_history import PaymentStatusHistory
from app.services import wallet_service
from app.services.payment_state import (
    InvalidPaymentTransition,
    claim_payment_for_biller,
    transition_payment,
)


def _create_payment(env, *, status=PaymentStatus.INITIATED):
    unique = uuid.uuid4().hex[:12]
    with env.SessionLocal() as db:
        payment = Payment(
            reference=f"STATE-{unique}",
            idempotency_key=f"state-key-{unique}",
            wallet_id=env.wallet_id,
            customer_id=env.customer_id,
            service_id=env.service_id,
            amount=Decimal("50.00"),
            fee_amount=Decimal("2.50"),
            commission_amount=Decimal("0.00"),
            total_amount=Decimal("52.50"),
            status=status,
        )
        db.add(payment)
        db.commit()
        db.refresh(payment)
        return payment.id


def test_valid_transition_records_history(payment_env):
    payment_id = _create_payment(payment_env)

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, payment_id)
        transition_payment(
            db,
            payment,
            PaymentStatus.FUNDS_HELD,
            reason="Funds held for test.",
            actor_user_id=payment_env.customer_id,
            actor_role="CUSTOMER",
        )
        db.commit()

        history = db.scalars(
            select(PaymentStatusHistory).where(
                PaymentStatusHistory.payment_id == payment_id
            )
        ).all()

        assert payment.status == PaymentStatus.FUNDS_HELD
        assert len(history) == 1
        assert history[0].from_status == PaymentStatus.INITIATED
        assert history[0].to_status == PaymentStatus.FUNDS_HELD
        assert history[0].reason == "Funds held for test."


def test_invalid_transition_is_rejected(payment_env):
    payment_id = _create_payment(payment_env)

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, payment_id)

        with pytest.raises(InvalidPaymentTransition):
            transition_payment(
                db,
                payment,
                PaymentStatus.COMPLETED,
                reason="Invalid direct completion.",
            )


def test_terminal_status_rejects_further_transitions(payment_env):
    payment_id = _create_payment(
        payment_env,
        status=PaymentStatus.COMPLETED,
    )

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, payment_id)

        for target in PaymentStatus:
            with pytest.raises(InvalidPaymentTransition):
                transition_payment(
                    db,
                    payment,
                    target,
                    reason="Should not be allowed.",
                )


def test_claim_payment_for_biller_only_once(payment_env):
    payment_env.fund(Decimal("100.00"))
    payment_id = _create_payment(payment_env)

    with payment_env.SessionLocal() as db:
        wallet_service.create_wallet_hold(
            db=db,
            wallet_id=payment_env.wallet_id,
            payment_id=payment_id,
            actor_user_id=payment_env.customer_id,
            actor_role="CUSTOMER",
        )

    with payment_env.SessionLocal() as db:
        _, first_claimed = claim_payment_for_biller(db, payment_id)

    with payment_env.SessionLocal() as db:
        payment, second_claimed = claim_payment_for_biller(db, payment_id)
        assert payment.status == PaymentStatus.SENT_TO_BILLER

    assert first_claimed is True
    assert second_claimed is False
