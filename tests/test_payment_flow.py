
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.integrations.billers.base import (
    BillerPaymentResult,
    BillerRejected,
    BillerTimeout,
)
from app.models.bill_inquiry import BillInquiry
from app.models.ledger import LedgerEntry, LedgerEntryType
from app.models.payment import Payment, PaymentStatus
from app.models.payment_status_history import PaymentStatusHistory
from app.models.user import UserAccount
from app.models.wallet import Wallet, WalletStatus
from app.models.wallet_hold import HoldStatus, WalletHold
from app.services import payment_service, risk_service, wallet_service
from app.services.payment_service import (
    InquiryConsumedError,
    InquiryExpiredError,
)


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


def _pay(env, reference, key=None):
    with env.SessionLocal() as db:
        customer = db.get(UserAccount, env.customer_id)
        return payment_service.create_payment(
            db,
            customer=customer,
            inquiry_reference=reference,
            idempotency_key=key or "pay-key-1",
            gateway=env.gateway,
        )


def test_successful_payment_lifecycle(payment_env):
    payment_env.fund(Decimal("500.00"))
    inquiry = _inquiry(payment_env)

    result = _pay(payment_env, inquiry["reference"])

    assert result["status"] == PaymentStatus.COMPLETED.value
    assert result["duplicate"] is False
    assert result["biller_reference"] == "BILLER-PAY-001"
    assert result["completed_at"] is not None
    assert len(payment_env.adapter.pay_calls) == 1
    assert payment_env.adapter.pay_calls[0].biller_reference == (
        "BILL-REF-001"
    )

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, result["id"])
        hold = db.scalar(
            select(WalletHold).where(WalletHold.payment_id == payment.id)
        )
        history = db.scalars(
            select(PaymentStatusHistory)
            .where(PaymentStatusHistory.payment_id == payment.id)
            .order_by(PaymentStatusHistory.created_at)
        ).all()
        entries = db.scalars(
            select(LedgerEntry)
            .where(LedgerEntry.reference_id == payment.id)
            .order_by(LedgerEntry.created_at)
        ).all()

        assert payment.status == PaymentStatus.COMPLETED
        assert payment.completed_at is not None
        assert payment.biller_reference == "BILLER-PAY-001"
        assert hold.status == HoldStatus.CAPTURED
        assert [h.to_status for h in history] == [
            PaymentStatus.FUNDS_HELD,
            PaymentStatus.SENT_TO_BILLER,
            PaymentStatus.COMPLETED,
        ]
        assert [e.entry_type for e in entries] == [
            LedgerEntryType.HOLD,
            LedgerEntryType.CHARGE,
        ]

        balance = wallet_service.get_wallet_balance(db, payment_env.wallet_id)
        assert balance["ledger_balance"] == Decimal("400.00")
        assert balance["held_balance"] == Decimal("0.00")
        assert balance["available_balance"] == Decimal("400.00")


def test_biller_refusal_releases_funds_and_refunds(payment_env):
    payment_env.fund(Decimal("500.00"))
    payment_env.adapter.pay_error = BillerRejected(
        "Bill already paid.",
        code="BILL_PAID",
    )
    inquiry = _inquiry(payment_env)

    result = _pay(payment_env, inquiry["reference"])

    assert result["status"] == PaymentStatus.REFUNDED.value
    assert result["failure_code"] == "BILL_PAID"
    assert result["failure_reason"] == "Bill already paid."

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, result["id"])
        hold = db.scalar(
            select(WalletHold).where(WalletHold.payment_id == payment.id)
        )
        history = db.scalars(
            select(PaymentStatusHistory)
            .where(PaymentStatusHistory.payment_id == payment.id)
            .order_by(PaymentStatusHistory.created_at)
        ).all()
        releases = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.reference_id == payment.id,
                LedgerEntry.entry_type == LedgerEntryType.HOLD_RELEASE,
            )
        ).all()

        assert payment.status == PaymentStatus.REFUNDED
        assert hold.status == HoldStatus.RELEASED
        assert [h.to_status for h in history] == [
            PaymentStatus.FUNDS_HELD,
            PaymentStatus.SENT_TO_BILLER,
            PaymentStatus.FAILED,
            PaymentStatus.REFUNDED,
        ]
        assert len(releases) == 1

        balance = wallet_service.get_wallet_balance(db, payment_env.wallet_id)
        assert balance["ledger_balance"] == Decimal("500.00")
        assert balance["held_balance"] == Decimal("0.00")
        assert balance["available_balance"] == Decimal("500.00")


def test_timeout_marks_payment_unknown_and_keeps_hold(payment_env):
    payment_env.fund(Decimal("500.00"))
    payment_env.adapter.pay_error = BillerTimeout("Biller timed out.")
    inquiry = _inquiry(payment_env)

    result = _pay(payment_env, inquiry["reference"])

    assert result["status"] == PaymentStatus.UNKNOWN.value
    assert result["failure_code"] == "BILLER_TIMEOUT"

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, result["id"])
        hold = db.scalar(
            select(WalletHold).where(WalletHold.payment_id == payment.id)
        )
        balance = wallet_service.get_wallet_balance(db, payment_env.wallet_id)

        assert payment.status == PaymentStatus.UNKNOWN
        assert payment.unknown_at is not None
        assert payment.next_retry_at is not None
        assert payment.retry_count == 0
        assert hold.status == HoldStatus.ACTIVE
        assert balance["ledger_balance"] == Decimal("500.00")
        assert balance["held_balance"] == Decimal("100.00")
        assert balance["available_balance"] == Decimal("400.00")


def test_insufficient_funds_rejects_without_calling_biller(payment_env):
    payment_env.fund(Decimal("50.00"))
    inquiry = _inquiry(payment_env)

    result = _pay(payment_env, inquiry["reference"])

    assert result["status"] == PaymentStatus.REJECTED.value
    assert result["failure_code"] == "WALLET_UNAVAILABLE"
    assert payment_env.adapter.pay_calls == []

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, result["id"])
        hold = db.scalar(
            select(WalletHold).where(WalletHold.payment_id == payment.id)
        )
        assert hold is None
        assert payment.status == PaymentStatus.REJECTED


def test_frozen_wallet_rejects_payment(payment_env):
    payment_env.fund(Decimal("500.00"))
    with payment_env.SessionLocal() as db:
        wallet = db.get(Wallet, payment_env.wallet_id)
        wallet.status = WalletStatus.FROZEN
        db.commit()

    inquiry = _inquiry(payment_env)
    result = _pay(payment_env, inquiry["reference"])

    assert result["status"] == PaymentStatus.REJECTED.value
    assert result["failure_code"] == "WALLET_UNAVAILABLE"
    assert payment_env.adapter.pay_calls == []


def test_biller_unknown_result_marks_payment_unknown_and_keeps_hold(
    payment_env,
):
    payment_env.fund(Decimal("500.00"))
    payment_env.adapter.pay_result = BillerPaymentResult(
        outcome="UNKNOWN",
        failure_code="BILLER_PENDING",
        failure_message="Biller is still processing the payment.",
    )
    inquiry = _inquiry(payment_env)

    result = _pay(payment_env, inquiry["reference"])

    assert result["status"] == PaymentStatus.UNKNOWN.value
    assert result["duplicate"] is False
    assert result["failure_code"] == "BILLER_PENDING"
    assert result["failure_reason"] == (
        "Biller is still processing the payment."
    )

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, result["id"])
        hold = db.scalar(
            select(WalletHold).where(WalletHold.payment_id == payment.id)
        )
        balance = wallet_service.get_wallet_balance(
            db,
            payment_env.wallet_id,
        )

        assert payment.status == PaymentStatus.UNKNOWN
        assert payment.unknown_at is not None
        assert payment.next_retry_at is not None
        assert hold.status == HoldStatus.ACTIVE
        assert balance["held_balance"] == Decimal("100.00")
        assert balance["available_balance"] == Decimal("400.00")


def test_blocked_customer_rejects_payment(payment_env):
    payment_env.fund(Decimal("500.00"))
    with payment_env.SessionLocal() as db:
        customer = db.get(UserAccount, payment_env.customer_id)
        customer.is_blocked = True
        db.commit()

    inquiry = _inquiry(payment_env)
    result = _pay(payment_env, inquiry["reference"])

    assert result["status"] == PaymentStatus.REJECTED.value
    assert result["failure_code"] == "WALLET_UNAVAILABLE"
    assert payment_env.adapter.pay_calls == []

    with payment_env.SessionLocal() as db:
        hold = db.scalar(
            select(WalletHold).where(
                WalletHold.payment_id == result["id"]
            )
        )
        assert hold is None


def test_daily_limit_rejects_payment(payment_env):
    payment_env.fund(Decimal("5000.00"))
    now = datetime.now(timezone.utc)

    with payment_env.SessionLocal() as db:
        existing = Payment(
            reference="DAILY-EXISTING",
            idempotency_key="daily-existing-key",
            wallet_id=payment_env.wallet_id,
            customer_id=payment_env.customer_id,
            service_id=payment_env.service_id,
            amount=Decimal("4950.00"),
            fee_amount=Decimal("0.00"),
            commission_amount=Decimal("0.00"),
            total_amount=Decimal("4950.00"),
            status=PaymentStatus.COMPLETED,
            completed_at=now,
        )
        db.add(existing)
        db.commit()

    inquiry = _inquiry(payment_env)
    result = _pay(payment_env, inquiry["reference"])

    assert result["status"] == PaymentStatus.REJECTED.value
    assert result["failure_code"] == "DAILY_LIMIT_EXCEEDED"
    assert payment_env.adapter.pay_calls == []


def test_risk_single_payment_bounds(payment_env):
    with payment_env.SessionLocal() as db:
        customer = db.get(UserAccount, payment_env.customer_id)
        from app.models.biller_service import BillerService

        service = db.get(BillerService, payment_env.service_id)

        with pytest.raises(risk_service.PaymentRejectedError) as low:
            risk_service.check_payment(
                db,
                customer=customer,
                service=service,
                amount=Decimal("4.99"),
            )
        assert low.value.code == "AMOUNT_BELOW_MINIMUM"

        with pytest.raises(
            risk_service.PaymentRejectedError
        ) as high:
            risk_service.check_payment(
                db,
                customer=customer,
                service=service,
                amount=Decimal("10000.01"),
            )
        assert high.value.code == "AMOUNT_ABOVE_MAXIMUM"


def test_expired_and_consumed_inquiries_are_rejected(payment_env):
    payment_env.fund(Decimal("500.00"))
    inquiry = _inquiry(payment_env)

    with payment_env.SessionLocal() as db:
        row = db.scalar(
            select(BillInquiry).where(
                BillInquiry.reference == inquiry["reference"]
            )
        )
        row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()

    with pytest.raises(InquiryExpiredError):
        _pay(payment_env, inquiry["reference"])

    with payment_env.SessionLocal() as db:
        row = db.scalar(
            select(BillInquiry).where(
                BillInquiry.reference == inquiry["reference"]
            )
        )
        assert row.status.value == "EXPIRED"

    second_inquiry = _inquiry(payment_env)
    _pay(payment_env, second_inquiry["reference"], key="first-key")

    with pytest.raises(InquiryConsumedError):
        _pay(payment_env, second_inquiry["reference"], key="second-key")


def test_payment_timeout_api_returns_202(payment_env):
    payment_env.fund(Decimal("500.00"))
    payment_env.adapter.pay_error = BillerTimeout("Biller timed out.")

    inquiry_response = payment_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(payment_env.service_id),
            "input_values": {"meter_number": "M-100"},
        },
    )
    assert inquiry_response.status_code == 201

    response = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inquiry_response.json()["reference"],
            "idempotency_key": "timeout-api-key",
        },
    )

    assert response.status_code == 202
    assert response.json()["status"] == "Unknown"


def test_payment_detail_authorization(payment_env):
    payment_env.fund(Decimal("500.00"))
    inquiry = _inquiry(payment_env)
    result = _pay(payment_env, inquiry["reference"])

    owner_response = payment_env.client.get(
        f"/api/v1/payments/{result['id']}",
        headers=payment_env.customer_headers,
    )
    other_response = payment_env.client.get(
        f"/api/v1/payments/{result['id']}",
        headers=payment_env.other_headers,
    )
    staff_response = payment_env.client.get(
        f"/api/v1/payments/{result['id']}",
        headers=payment_env.staff_headers,
    )

    assert owner_response.status_code == 200
    assert owner_response.json()["status"] == "Completed"
    assert owner_response.json()["field_values"][0]["value"] == "M-100"
    assert len(owner_response.json()["history"]) == 3
    assert other_response.status_code == 403
    assert staff_response.status_code == 200
