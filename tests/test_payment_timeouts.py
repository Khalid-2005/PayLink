
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select, update

from app.integrations.billers.base import (
    BillerStatusResult,
    BillerTimeout,
)
from app.integrations.billers.registry import UnsupportedBiller
from app.models.biller import Biller, BillerCategory
from app.models.biller_service import BillerService
from app.models.ledger import LedgerEntry, LedgerEntryType
from app.models.payment import Payment, PaymentStatus
from app.models.payment_status_history import PaymentStatusHistory
from app.models.user import UserAccount
from app.models.wallet_hold import HoldStatus, WalletHold
from app.services import payment_service, wallet_service
from app.services.payment_retry_service import (
    apply_reconciliation_outcome,
    process_due_requeries,
    recover_stale_sent_to_biller,
)
from app.services.payment_state import claim_payment_for_biller


def _normalize_utc(value):
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _unknown_payment(env):
    env.fund(Decimal("500.00"))
    env.adapter.pay_error = BillerTimeout("Biller timed out.")

    with env.SessionLocal() as db:
        customer = db.get(UserAccount, env.customer_id)
        inquiry = payment_service.create_bill_inquiry(
            db,
            customer=customer,
            service_id=env.service_id,
            input_values={"meter_number": "M-100"},
            gateway=env.gateway,
        )
        result = payment_service.create_payment(
            db,
            customer=customer,
            inquiry_reference=inquiry["reference"],
            idempotency_key=f"timeout-key-{uuid.uuid4().hex[:8]}",
            gateway=env.gateway,
        )

    with env.SessionLocal() as db:
        payment = db.get(Payment, result["id"])
        assert payment.status == PaymentStatus.UNKNOWN
        unknown_at = _normalize_utc(payment.unknown_at)
        return payment.id, unknown_at


def test_requery_confirms_completed(payment_env):
    payment_id, unknown_at = _unknown_payment(payment_env)
    payment_env.adapter.pay_error = None
    payment_env.adapter.status_result = BillerStatusResult(
        outcome="COMPLETED",
        biller_reference="REQUERY-PAID-1",
    )

    with payment_env.SessionLocal() as db:
        processed = process_due_requeries(
            db,
            now=unknown_at + timedelta(minutes=1),
            gateway=payment_env.gateway,
        )

    assert processed == 1

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, payment_id)
        hold = db.scalar(
            select(WalletHold).where(WalletHold.payment_id == payment_id)
        )
        charges = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.reference_id == payment_id,
                LedgerEntry.entry_type == LedgerEntryType.CHARGE,
            )
        ).all()

        assert payment.status == PaymentStatus.COMPLETED
        assert payment.biller_reference == "REQUERY-PAID-1"
        assert payment.completed_at is not None
        assert payment.failure_code is None
        assert payment.failure_reason is None
        assert payment.unknown_at is not None
        assert hold.status == HoldStatus.CAPTURED
        assert len(charges) == 1


def test_requery_confirms_failed_and_refunds(payment_env):
    payment_id, unknown_at = _unknown_payment(payment_env)
    payment_env.adapter.pay_error = None
    payment_env.adapter.status_result = BillerStatusResult(
        outcome="FAILED",
        failure_code="BILL_NOT_FOUND",
        failure_message="The biller has no record of the payment.",
    )

    with payment_env.SessionLocal() as db:
        processed = process_due_requeries(
            db,
            now=unknown_at + timedelta(minutes=1),
            gateway=payment_env.gateway,
        )

    assert processed == 1

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, payment_id)
        hold = db.scalar(
            select(WalletHold).where(WalletHold.payment_id == payment_id)
        )
        balance = wallet_service.get_wallet_balance(
            db,
            payment_env.wallet_id,
        )

        assert payment.status == PaymentStatus.REFUNDED
        assert payment.failure_code == "BILL_NOT_FOUND"
        assert hold.status == HoldStatus.RELEASED
        assert balance["ledger_balance"] == Decimal("500.00")
        assert balance["held_balance"] == Decimal("0.00")
        assert balance["available_balance"] == Decimal("500.00")


def test_requery_schedule_1_5_15_then_stops(payment_env):
    payment_id, unknown_at = _unknown_payment(payment_env)
    payment_env.adapter.pay_error = None
    payment_env.adapter.status_result = BillerStatusResult(
        outcome="PENDING"
    )

    expected_schedule = [
        (1, 1, 5),
        (5, 2, 15),
        (15, 3, None),
    ]

    for minute, expected_count, next_minute in expected_schedule:
        with payment_env.SessionLocal() as db:
            processed = process_due_requeries(
                db,
                now=unknown_at + timedelta(minutes=minute),
                gateway=payment_env.gateway,
            )
            assert processed == 1

            payment = db.get(Payment, payment_id)
            assert payment.retry_count == expected_count
            assert payment.status == PaymentStatus.UNKNOWN

            if next_minute is None:
                assert payment.next_retry_at is None
            else:
                assert _normalize_utc(payment.next_retry_at) == (
                    unknown_at + timedelta(minutes=next_minute)
                )

    with payment_env.SessionLocal() as db:
        processed = process_due_requeries(
            db,
            now=unknown_at + timedelta(minutes=60),
            gateway=payment_env.gateway,
        )
        payment = db.get(Payment, payment_id)
        hold = db.scalar(
            select(WalletHold).where(WalletHold.payment_id == payment_id)
        )

        assert processed == 0
        assert payment.retry_count == 3
        assert payment.status == PaymentStatus.UNKNOWN
        assert hold.status == HoldStatus.ACTIVE
        assert len(payment_env.adapter.status_calls) == 3


def test_requery_does_not_run_before_due_time(payment_env):
    payment_id, unknown_at = _unknown_payment(payment_env)
    payment_env.adapter.pay_error = None

    with payment_env.SessionLocal() as db:
        processed = process_due_requeries(
            db,
            now=unknown_at + timedelta(seconds=30),
            gateway=payment_env.gateway,
        )

    assert processed == 0
    assert payment_env.adapter.status_calls == []


def test_stale_sent_to_biller_becomes_unknown(payment_env):
    payment_env.fund(Decimal("500.00"))
    unique = uuid.uuid4().hex[:10]
    now = datetime.now(timezone.utc)

    with payment_env.SessionLocal() as db:
        payment = Payment(
            reference=f"STALE-{unique}",
            idempotency_key=f"stale-key-{unique}",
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

        db.execute(
            update(Payment)
            .where(Payment.id == payment.id)
            .values(updated_at=now - timedelta(seconds=30))
        )
        db.commit()
        payment_id = payment.id

    with payment_env.SessionLocal() as db:
        recovered = recover_stale_sent_to_biller(
            db,
            now=now,
            timeout_seconds=10,
        )

    assert recovered == 1

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, payment_id)

        assert payment.status == PaymentStatus.UNKNOWN
        assert payment.failure_code == "BILLER_TIMEOUT"
        assert payment.next_retry_at is not None
        assert payment.retry_count == 0


def test_requery_failed_not_found_releases_hold_and_records_failure(
    payment_env,
):
    payment_id, unknown_at = _unknown_payment(payment_env)
    payment_env.adapter.pay_error = None
    payment_env.adapter.status_result = BillerStatusResult(
        outcome="FAILED",
        failure_code="BILLER_NOT_FOUND",
        failure_message="ElectroCo has no record of this payment.",
    )

    with payment_env.SessionLocal() as db:
        processed = process_due_requeries(
            db,
            now=unknown_at + timedelta(minutes=1),
            gateway=payment_env.gateway,
        )

    assert processed == 1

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
        balance = wallet_service.get_wallet_balance(
            db,
            payment_env.wallet_id,
        )

        assert payment.status == PaymentStatus.REFUNDED
        assert payment.failure_code == "BILLER_NOT_FOUND"
        assert payment.failure_reason == (
            "ElectroCo has no record of this payment."
        )
        assert hold.status == HoldStatus.RELEASED
        assert [entry.to_status for entry in history][-2:] == [
            PaymentStatus.FAILED,
            PaymentStatus.REFUNDED,
        ]
        assert balance["available_balance"] == Decimal("500.00")


def test_reconciliation_received_true_completes_and_clears_failure(
    payment_env,
):
    payment_id, _ = _unknown_payment(payment_env)

    with payment_env.SessionLocal() as db:
        payment = apply_reconciliation_outcome(
            db,
            payment_id=payment_id,
            received=True,
            evidence="SETTLEMENT-REF-1",
        )
        assert payment.status == PaymentStatus.COMPLETED

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, payment_id)
        hold = db.scalar(
            select(WalletHold).where(WalletHold.payment_id == payment_id)
        )
        charges = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.reference_id == payment_id,
                LedgerEntry.entry_type == LedgerEntryType.CHARGE,
            )
        ).all()
        balance = wallet_service.get_wallet_balance(
            db,
            payment_env.wallet_id,
        )

        assert payment.status == PaymentStatus.COMPLETED
        assert payment.biller_reference == "SETTLEMENT-REF-1"
        assert payment.failure_code is None
        assert payment.failure_reason is None
        assert payment.unknown_at is not None
        assert hold.status == HoldStatus.CAPTURED
        assert len(charges) == 1
        assert balance["ledger_balance"] == Decimal("400.00")
        assert balance["held_balance"] == Decimal("0.00")


def test_reconciliation_received_false_fails_and_refunds(payment_env):
    payment_id, _ = _unknown_payment(payment_env)

    with payment_env.SessionLocal() as db:
        payment = apply_reconciliation_outcome(
            db,
            payment_id=payment_id,
            received=False,
            evidence="No matching settlement record.",
        )
        assert payment.status == PaymentStatus.REFUNDED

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
        balance = wallet_service.get_wallet_balance(
            db,
            payment_env.wallet_id,
        )

        assert payment.status == PaymentStatus.REFUNDED
        assert payment.failure_code == "RECONCILIATION_NOT_RECEIVED"
        assert payment.failure_reason == "No matching settlement record."
        assert hold.status == HoldStatus.RELEASED
        assert [entry.to_status for entry in history][-2:] == [
            PaymentStatus.FAILED,
            PaymentStatus.REFUNDED,
        ]
        assert balance["available_balance"] == Decimal("500.00")


def test_retry_worker_unsupported_biller_does_not_abort_other_payments(
    payment_env,
):
    unsupported_payment_id, _ = _unknown_payment(payment_env)
    supported_payment_id, _ = _unknown_payment(payment_env)

    with payment_env.SessionLocal() as db:
        other_biller = Biller(
            code="AQUACO",
            name="AquaCo",
            category=BillerCategory.WATER,
            is_active=True,
        )
        db.add(other_biller)
        db.flush()
        other_service = BillerService(
            biller_id=other_biller.id,
            code="AQUA-TEST",
            name="Water Test",
            min_amount=Decimal("5.00"),
            max_amount=Decimal("10000.00"),
            is_active=True,
        )
        db.add(other_service)
        db.flush()

        unsupported = db.get(Payment, unsupported_payment_id)
        supported = db.get(Payment, supported_payment_id)
        unsupported.service_id = other_service.id
        due = datetime.now(timezone.utc) + timedelta(minutes=1)
        unsupported.next_retry_at = due
        supported.next_retry_at = due + timedelta(seconds=1)
        db.commit()

    original_get_adapter = payment_env.gateway.get_adapter

    def selective_get_adapter(biller):
        if biller.code == "AQUACO":
            raise UnsupportedBiller("No integration for AquaCo.")
        return original_get_adapter(biller)

    payment_env.gateway.get_adapter = selective_get_adapter
    payment_env.adapter.pay_error = None
    payment_env.adapter.status_result = BillerStatusResult(
        outcome="COMPLETED",
        biller_reference="SUPPORTED-DONE",
    )

    with payment_env.SessionLocal() as db:
        processed = process_due_requeries(
            db,
            now=due + timedelta(seconds=2),
            gateway=payment_env.gateway,
        )

    assert processed == 2

    with payment_env.SessionLocal() as db:
        unsupported = db.get(Payment, unsupported_payment_id)
        supported = db.get(Payment, supported_payment_id)

        assert unsupported.status == PaymentStatus.UNKNOWN
        assert unsupported.retry_count == 1
        assert unsupported.next_retry_at is not None
        assert supported.status == PaymentStatus.COMPLETED


def test_retry_worker_missing_service_schedules_retries_then_stops(
    payment_env,
):
    payment_id, unknown_at = _unknown_payment(payment_env)

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, payment_id)
        payment.service_id = uuid.uuid4()
        db.commit()

    for attempt, minutes in [(1, 1), (2, 5), (3, 15)]:
        with payment_env.SessionLocal() as db:
            processed = process_due_requeries(
                db,
                now=unknown_at + timedelta(minutes=minutes),
                gateway=payment_env.gateway,
            )

        assert processed == 1

        with payment_env.SessionLocal() as db:
            payment = db.get(Payment, payment_id)
            assert payment.status == PaymentStatus.UNKNOWN
            assert payment.retry_count == attempt

            if attempt < 3:
                assert payment.next_retry_at is not None
            else:
                assert payment.next_retry_at is None

    with payment_env.SessionLocal() as db:
        processed = process_due_requeries(
            db,
            now=unknown_at + timedelta(minutes=60),
            gateway=payment_env.gateway,
        )

    assert processed == 0
    assert payment_env.adapter.status_calls == []


def test_retry_worker_missing_biller_schedules_next_retry(payment_env):
    payment_id, unknown_at = _unknown_payment(payment_env)

    with payment_env.SessionLocal() as db:
        service = db.get(BillerService, payment_env.service_id)
        service.biller_id = uuid.uuid4()
        db.commit()

    with payment_env.SessionLocal() as db:
        processed = process_due_requeries(
            db,
            now=unknown_at + timedelta(minutes=1),
            gateway=payment_env.gateway,
        )

    assert processed == 1

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, payment_id)
        assert payment.status == PaymentStatus.UNKNOWN
        assert payment.retry_count == 1
        assert payment.next_retry_at is not None

    assert payment_env.adapter.status_calls == []


def test_run_once_requeries_due_payment_and_commits(payment_env):
    from app.workers.payment_requery import run_once

    payment_id, unknown_at = _unknown_payment(payment_env)
    payment_env.adapter.pay_error = None
    payment_env.adapter.status_result = BillerStatusResult(
        outcome="COMPLETED",
        biller_reference="RUN-ONCE-REF",
    )

    result = run_once(
        session_factory=payment_env.SessionLocal,
        gateway=payment_env.gateway,
        now=unknown_at + timedelta(minutes=1),
    )

    assert result == {"recovered": 0, "requeried": 1}

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, payment_id)
        assert payment.status == PaymentStatus.COMPLETED
        assert payment.biller_reference == "RUN-ONCE-REF"
