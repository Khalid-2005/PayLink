from sqlalchemy import select

from app.models.outbox_event import OutboxEvent
from app.models.payment import Payment, PaymentStatus
from app.services.payment_state import transition_payment


def _create_payment(db, env, status):
    payment = Payment(
        reference=f"OUTBOX-{status.value}-{__import__('uuid').uuid4()}",
        idempotency_key=f"OUTBOX-IDEM-{__import__('uuid').uuid4()}",
        wallet_id=env.wallet_id,
        customer_id=env.customer_id,
        service_id=env.service_id,
        amount=100,
        fee_amount=2.50,
        commission_amount=0,
        total_amount=102.50,
        status=status,
    )
    db.add(payment)
    db.flush()
    return payment


def test_completed_payment_creates_outbox_event(payment_env):
    env = payment_env
    with env.SessionLocal() as db:
        payment = _create_payment(db, env, PaymentStatus.SENT_TO_BILLER)
        transition_payment(
            db, payment, PaymentStatus.COMPLETED, reason="Biller confirmed payment."
        )
        db.commit()
        events = db.scalars(
            select(OutboxEvent).where(OutboxEvent.aggregate_id == payment.id)
        ).all()
        assert len(events) == 1
        assert events[0].event_type == "payment.completed"
        assert events[0].payload["payment_id"] == str(payment.id)


def test_failed_payment_creates_outbox_event(payment_env):
    env = payment_env
    with env.SessionLocal() as db:
        payment = _create_payment(db, env, PaymentStatus.SENT_TO_BILLER)
        payment.failure_code = "BILLER_REJECTED"
        payment.failure_reason = "Biller rejected payment."
        transition_payment(
            db, payment, PaymentStatus.FAILED, reason="Biller rejected payment."
        )
        db.commit()
        events = db.scalars(
            select(OutboxEvent).where(OutboxEvent.aggregate_id == payment.id)
        ).all()
        assert len(events) == 1
        assert events[0].event_type == "payment.failed"
        assert events[0].payload["failure_code"] == "BILLER_REJECTED"


def test_refund_does_not_create_second_payment_result_event(payment_env):
    env = payment_env
    with env.SessionLocal() as db:
        payment = _create_payment(db, env, PaymentStatus.SENT_TO_BILLER)
        transition_payment(
            db, payment, PaymentStatus.FAILED, reason="Biller rejected payment."
        )
        transition_payment(
            db, payment, PaymentStatus.REFUNDED, reason="Funds released."
        )
        db.commit()
        events = db.scalars(
            select(OutboxEvent).where(OutboxEvent.aggregate_id == payment.id)
        ).all()
        assert [event.event_type for event in events] == ["payment.failed"]


def test_outbox_event_rolls_back_with_payment_transition(payment_env):
    env = payment_env
    with env.SessionLocal() as db:
        payment = _create_payment(db, env, PaymentStatus.SENT_TO_BILLER)
        payment_id = payment.id
        transition_payment(
            db, payment, PaymentStatus.COMPLETED, reason="Biller confirmed payment."
        )
        db.rollback()
    with env.SessionLocal() as db:
        events = db.scalars(
            select(OutboxEvent).where(OutboxEvent.aggregate_id == payment_id)
        ).all()
        assert events == []
