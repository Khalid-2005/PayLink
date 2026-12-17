import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.database.base import Base
from app.integrations.billers.base import (
    BillerInquiryResult,
    BillerRejected,
    BillerTimeout,
)
from app.models.audit_log import AuditLog
from app.models.biller import Biller, BillerCategory
from app.models.biller_service import BillerService
from app.models.fee_rule import FeeRule, FeeType
from app.models.limit_rule import LimitRule, LimitScope
from app.models.payment import Payment, PaymentStatus
from app.models.promotion import Promotion
from app.models.service_input_field import InputDataType, ServiceInputField
from app.models.user import UserAccount, UserRole, VerificationLevel
from app.models.wallet import Wallet, WalletStatus
from app.scripts import seed_limits
from app.services import payment_service, risk_service, user_management, wallet_service
from tests.conftest import FakeAdapter, FakeGateway, add_wallet_funds

EGYPT_TZ = ZoneInfo("Africa/Cairo")


def _set_bill_amount(adapter: FakeAdapter, amount: Decimal) -> None:
    adapter.inquiry_result = BillerInquiryResult(
        bill_amount=amount,
        biller_reference=adapter.inquiry_result.biller_reference,
        raw=adapter.inquiry_result.raw,
    )


def _make_inquiry(env, *, customer_id=None, service_id=None):
    target_id = customer_id or env.customer_id
    svc_id = service_id or env.service_id
    with env.SessionLocal() as db:
        customer = db.get(UserAccount, target_id)
        return payment_service.create_bill_inquiry(
            db,
            customer=customer,
            service_id=svc_id,
            input_values={"meter_number": "M-100"},
            gateway=env.gateway,
        )


def _make_payment(env, inquiry_ref, key, *, customer_id=None):
    target_id = customer_id or env.customer_id
    with env.SessionLocal() as db:
        customer = db.get(UserAccount, target_id)
        return payment_service.create_payment(
            db,
            customer=customer,
            inquiry_reference=inquiry_ref,
            idempotency_key=key,
            gateway=env.gateway,
        )


def _insert_payment(
    db,
    env,
    *,
    amount: Decimal,
    fee_amount: Decimal = Decimal("0.00"),
    status: PaymentStatus = PaymentStatus.COMPLETED,
    created_at: datetime | None = None,
    completed_at: datetime | None = None,
    promotion_id=None,
) -> Payment:
    payment = Payment(
        reference=f"SEED-{uuid.uuid4().hex[:10].upper()}",
        idempotency_key=f"seed-key-{uuid.uuid4()}",
        wallet_id=env.wallet_id,
        customer_id=env.customer_id,
        service_id=env.service_id,
        promotion_id=promotion_id,
        amount=amount,
        fee_amount=fee_amount,
        commission_amount=Decimal("0.00"),
        total_amount=amount + fee_amount,
        status=status,
        created_at=created_at or datetime.now(timezone.utc),
        completed_at=completed_at,
    )
    db.add(payment)
    db.commit()
    return payment


# ------------------------------------------------------------------
# FR-18: Enforce Payment Limits
# ------------------------------------------------------------------


def test_basic_vs_verified_daily_limits(payment_env, monkeypatch):
    monkeypatch.setenv("PAYLINK_VELOCITY_MAX_ATTEMPTS", "20")
    payment_env.fund(Decimal("50000.00"))
    now = datetime.now(timezone.utc)

    with payment_env.SessionLocal() as db:
        _insert_payment(
            db,
            payment_env,
            amount=Decimal("4900.00"),
            status=PaymentStatus.COMPLETED,
            created_at=now - timedelta(minutes=10),
            completed_at=now - timedelta(minutes=10),
        )

    # BASIC customer: 4900 + 100 == 5000 succeeds
    _set_bill_amount(payment_env.adapter, Decimal("100.00"))
    inq1 = _make_inquiry(payment_env)
    res1 = _make_payment(payment_env, inq1["reference"], "basic-ok")
    assert res1["status"] == PaymentStatus.COMPLETED.value

    # BASIC customer: 5000 + 5.00 > 5000 fails
    _set_bill_amount(payment_env.adapter, Decimal("5.00"))
    inq2 = _make_inquiry(payment_env)
    res2 = _make_payment(payment_env, inq2["reference"], "basic-over")
    assert res2["status"] == PaymentStatus.REJECTED.value
    assert res2["failure_code"] == "DAILY_LIMIT_EXCEEDED"
    assert len(payment_env.adapter.pay_calls) == 1

    # Upgrade to VERIFIED: 30,000 EGP daily limit applies
    with payment_env.SessionLocal() as db:
        customer = db.get(UserAccount, payment_env.customer_id)
        customer.verification_level = VerificationLevel.VERIFIED
        _insert_payment(
            db,
            payment_env,
            amount=Decimal("24900.00"),
            status=PaymentStatus.COMPLETED,
            created_at=now - timedelta(minutes=10),
            completed_at=now - timedelta(minutes=10),
        )
        db.commit()

    # Total completed today = 4900 + 100 + 24900 = 29900; +100 == 30000 succeeds
    _set_bill_amount(payment_env.adapter, Decimal("100.00"))
    inq3 = _make_inquiry(payment_env)
    res3 = _make_payment(payment_env, inq3["reference"], "verified-ok")
    assert res3["status"] == PaymentStatus.COMPLETED.value

    # Total completed today = 30000; +5.00 > 30000 fails
    _set_bill_amount(payment_env.adapter, Decimal("5.00"))
    inq4 = _make_inquiry(payment_env)
    res4 = _make_payment(payment_env, inq4["reference"], "verified-over")
    assert res4["status"] == PaymentStatus.REJECTED.value
    assert res4["failure_code"] == "DAILY_LIMIT_EXCEEDED"


def test_single_payment_min_and_max_bounds(payment_env):
    with payment_env.SessionLocal() as db:
        customer = db.get(UserAccount, payment_env.customer_id)
        service = db.get(BillerService, payment_env.service_id)

        with pytest.raises(risk_service.PaymentRejectedError) as low:
            risk_service.check_payment(
                db,
                customer=customer,
                service=service,
                amount=Decimal("4.99"),
            )
        assert low.value.code == "AMOUNT_BELOW_MINIMUM"

        # Exact min 5.00 passes
        risk_service.check_payment(
            db,
            customer=customer,
            service=service,
            amount=Decimal("5.00"),
        )

        # Upgrade to VERIFIED so daily limit does not block 10,000.00 check
        customer.verification_level = VerificationLevel.VERIFIED
        db.flush()

        risk_service.check_payment(
            db,
            customer=customer,
            service=service,
            amount=Decimal("10000.00"),
        )

        with pytest.raises(risk_service.PaymentRejectedError) as high:
            risk_service.check_payment(
                db,
                customer=customer,
                service=service,
                amount=Decimal("10000.01"),
            )
        assert high.value.code == "AMOUNT_ABOVE_MAXIMUM"


def test_fees_excluded_and_zero_fee_promo_principal_included(payment_env):
    payment_env.fund(Decimal("10000.00"))
    now = datetime.now(timezone.utc)

    with payment_env.SessionLocal() as db:
        # Completed payment: 4900.00 principal + 250.00 fee (total 5150.00)
        # Only 4900.00 counts toward the 5000.00 daily limit.
        _insert_payment(
            db,
            payment_env,
            amount=Decimal("4900.00"),
            fee_amount=Decimal("250.00"),
            status=PaymentStatus.COMPLETED,
            completed_at=now,
        )

        today_egypt = now.astimezone(EGYPT_TZ).date()
        promo = Promotion(
            biller_id=payment_env.biller_id,
            service_id=payment_env.service_id,
            name="Zero Fee Day",
            start_date=today_egypt,
            end_date=today_egypt,
            fee_override=Decimal("0.00"),
            is_active=True,
        )
        db.add(promo)
        db.commit()

    # 4900 + 80 = 4980 <= 5000 (allowed even though total with earlier fee > 5000)
    _set_bill_amount(payment_env.adapter, Decimal("80.00"))
    inq1 = _make_inquiry(payment_env)
    assert inq1["fee_amount"] == Decimal("0.00")
    res1 = _make_payment(payment_env, inq1["reference"], "promo-counts")
    assert res1["status"] == PaymentStatus.COMPLETED.value

    # Now zero-fee promo principal (80.00) IS counted: 4900 + 80 + 25 = 5005 > 5000
    _set_bill_amount(payment_env.adapter, Decimal("25.00"))
    inq2 = _make_inquiry(payment_env)
    res2 = _make_payment(payment_env, inq2["reference"], "promo-pushes-over")
    assert res2["status"] == PaymentStatus.REJECTED.value
    assert res2["failure_code"] == "DAILY_LIMIT_EXCEEDED"


def test_non_completed_statuses_excluded_from_daily_limit(payment_env):
    payment_env.fund(Decimal("10000.00"))
    now = datetime.now(timezone.utc)

    non_completed_statuses = (
        PaymentStatus.INITIATED,
        PaymentStatus.FUNDS_HELD,
        PaymentStatus.SENT_TO_BILLER,
        PaymentStatus.UNKNOWN,
        PaymentStatus.REJECTED,
        PaymentStatus.FAILED,
        PaymentStatus.REFUNDED,
    )

    with payment_env.SessionLocal() as db:
        for idx, status_val in enumerate(non_completed_statuses):
            _insert_payment(
                db,
                payment_env,
                amount=Decimal("4000.00"),
                status=status_val,
                created_at=now - timedelta(minutes=10 + idx),
                completed_at=now if status_val == PaymentStatus.FAILED else None,
            )

    _set_bill_amount(payment_env.adapter, Decimal("500.00"))
    inq = _make_inquiry(payment_env)
    res = _make_payment(payment_env, inq["reference"], "non-completed-excluded")
    assert res["status"] == PaymentStatus.COMPLETED.value


def test_egypt_midnight_rollover_daily_limit(payment_env):
    # 2026-12-17 21:59:59 UTC == 2026-12-17 23:59:59 Africa/Cairo
    before_midnight_utc = datetime(2026, 12, 17, 21, 59, 59, tzinfo=timezone.utc)
    # 2026-12-17 22:00:00 UTC == 2026-12-18 00:00:00 Africa/Cairo
    at_midnight_utc = datetime(2026, 12, 17, 22, 0, 0, tzinfo=timezone.utc)

    with payment_env.SessionLocal() as db:
        _insert_payment(
            db,
            payment_env,
            amount=Decimal("4950.00"),
            status=PaymentStatus.COMPLETED,
            created_at=before_midnight_utc - timedelta(minutes=5),
            completed_at=before_midnight_utc,
        )
        customer = db.get(UserAccount, payment_env.customer_id)
        service = db.get(BillerService, payment_env.service_id)

        # Just before Egypt midnight: 4950 + 100 > 5000 -> rejected
        with pytest.raises(risk_service.PaymentRejectedError) as exc:
            risk_service.check_payment(
                db,
                customer=customer,
                service=service,
                amount=Decimal("100.00"),
                now=before_midnight_utc,
            )
        assert exc.value.code == "DAILY_LIMIT_EXCEEDED"

        # Exactly at Egypt midnight (new local calendar day): starts a new day -> passes
        risk_service.check_payment(
            db,
            customer=customer,
            service=service,
            amount=Decimal("100.00"),
            now=at_midnight_utc,
        )


def test_seed_limit_rules_and_db_rule_override(payment_env):
    with payment_env.SessionLocal() as db:
        first_seed = seed_limits.run_seed(db)
        second_seed = seed_limits.run_seed(db)

        assert first_seed == {"rules_created": 2, "skipped": 0}
        assert second_seed == {"rules_created": 0, "skipped": 2}

        # Add a PER_SERVICE override with tighter limits
        override = LimitRule(
            service_id=payment_env.service_id,
            scope=LimitScope.PER_SERVICE,
            verification_level=VerificationLevel.BASIC,
            min_single_payment=Decimal("20.00"),
            single_payment_limit=Decimal("300.00"),
            daily_amount_limit=Decimal("500.00"),
            daily_txn_limit=0,
            is_active=True,
        )
        db.add(override)
        db.commit()

        customer = db.get(UserAccount, payment_env.customer_id)
        service = db.get(BillerService, payment_env.service_id)

        with pytest.raises(risk_service.PaymentRejectedError) as low:
            risk_service.check_payment(
                db,
                customer=customer,
                service=service,
                amount=Decimal("10.00"),
            )
        assert low.value.code == "AMOUNT_BELOW_MINIMUM"

        with pytest.raises(risk_service.PaymentRejectedError) as high:
            risk_service.check_payment(
                db,
                customer=customer,
                service=service,
                amount=Decimal("350.00"),
            )
        assert high.value.code == "AMOUNT_ABOVE_MAXIMUM"

        _insert_payment(
            db,
            payment_env,
            amount=Decimal("300.00"),
            status=PaymentStatus.COMPLETED,
            completed_at=datetime.now(timezone.utc),
        )
        with pytest.raises(risk_service.PaymentRejectedError) as daily:
            risk_service.check_payment(
                db,
                customer=customer,
                service=service,
                amount=Decimal("250.00"),
            )
        assert daily.value.code == "DAILY_LIMIT_EXCEEDED"


def test_concurrent_payments_when_wallet_covers_only_one(tmp_path, monkeypatch):
    db_file = tmp_path / "concurrent_pay.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(bind=engine)

    adapter = FakeAdapter()
    _set_bill_amount(adapter, Decimal("100.00"))
    gateway = FakeGateway(adapter)

    with SessionLocal() as db:
        customer = UserAccount(
            full_name="Concurrent Customer",
            phone_number="01099998888",
            email="concurrent@example.com",
            national_id="29901011234567",
            role=UserRole.CUSTOMER,
            is_active=True,
            is_blocked=False,
        )
        db.add(customer)
        db.flush()

        wallet = Wallet(
            user_id=customer.id,
            currency="EGP",
            status=WalletStatus.ACTIVE,
        )
        db.add(wallet)
        db.flush()

        biller = Biller(
            code="CONC-ELEC",
            name="Concurrent ElectroCo",
            category=BillerCategory.ELECTRICITY,
            is_active=True,
        )
        db.add(biller)
        db.flush()

        service = BillerService(
            biller_id=biller.id,
            code="ELEC-CONC",
            name="Electricity",
            min_amount=Decimal("5.00"),
            max_amount=Decimal("10000.00"),
            is_active=True,
        )
        db.add(service)
        db.flush()

        db.add(
            ServiceInputField(
                service_id=service.id,
                field_key="meter_number",
                label="Meter Number",
                data_type=InputDataType.METER,
                is_required=True,
                display_order=1,
            )
        )
        db.add(
            FeeRule(
                service_id=service.id,
                fee_type=FeeType.FIXED,
                fixed_amount=Decimal("0.00"),
                effective_from=datetime(2000, 1, 1).date(),
                effective_to=None,
                is_active=True,
            )
        )
        db.commit()
        add_wallet_funds(db, wallet.id, Decimal("100.00"))

        customer_id = customer.id
        wallet_id = wallet.id
        service_id = service.id

        inq1 = payment_service.create_bill_inquiry(
            db,
            customer=customer,
            service_id=service_id,
            input_values={"meter_number": "M-1"},
            gateway=gateway,
        )
        inq2 = payment_service.create_bill_inquiry(
            db,
            customer=customer,
            service_id=service_id,
            input_values={"meter_number": "M-2"},
            gateway=gateway,
        )

    # Ensure both threads pass risk check concurrently before entering wallet hold,
    # and serialize wallet hold like PostgreSQL's Wallet FOR UPDATE lock.
    risk_barrier = threading.Barrier(2)
    hold_lock = threading.Lock()
    original_check = risk_service.check_payment
    original_hold = wallet_service.create_wallet_hold

    def synced_check(*args, **kwargs):
        res = original_check(*args, **kwargs)
        risk_barrier.wait(timeout=5)
        return res

    def locked_hold(*args, **kwargs):
        with hold_lock:
            return original_hold(*args, **kwargs)

    monkeypatch.setattr(risk_service, "check_payment", synced_check)
    monkeypatch.setattr(wallet_service, "create_wallet_hold", locked_hold)

    def run_payment(inq_ref: str, key: str):
        with SessionLocal() as db:
            cust = db.get(UserAccount, customer_id)
            return payment_service.create_payment(
                db,
                customer=cust,
                inquiry_reference=inq_ref,
                idempotency_key=key,
                gateway=gateway,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(run_payment, inq1["reference"], "conc-key-1")
        f2 = pool.submit(run_payment, inq2["reference"], "conc-key-2")
        r1 = f1.result()
        r2 = f2.result()

    statuses = sorted([r1["status"], r2["status"]])
    assert statuses == [PaymentStatus.COMPLETED.value, PaymentStatus.REJECTED.value]
    rejected = r1 if r1["status"] == PaymentStatus.REJECTED.value else r2
    assert rejected["failure_code"] == "WALLET_UNAVAILABLE"

    with SessionLocal() as db:
        bal = wallet_service.get_wallet_balance(db, wallet_id)
        assert bal["ledger_balance"] == Decimal("0.00")
        assert bal["held_balance"] == Decimal("0.00")
        assert bal["available_balance"] == Decimal("0.00")

    engine.dispose()


# ------------------------------------------------------------------
# FR-19: Payment Velocity Blocking
# ------------------------------------------------------------------


def test_velocity_five_attempts_allowed_sixth_triggers_block(payment_env):
    payment_env.fund(Decimal("5000.00"))
    _set_bill_amount(payment_env.adapter, Decimal("50.00"))

    # Mix of completed and failed/refunded attempts within 60s (5 total)
    for i in range(5):
        if i == 2:
            payment_env.adapter.pay_error = BillerRejected("Refused", code="REFUSED")
        else:
            payment_env.adapter.pay_error = None
        inq = _make_inquiry(payment_env)
        resp = payment_env.client.post(
            "/api/v1/payments",
            json={
                "inquiry_reference": inq["reference"],
                "idempotency_key": f"vel-ok-{i}",
            },
            headers=payment_env.customer_headers,
        )
        assert resp.status_code == 201

    with payment_env.SessionLocal() as db:
        cust = db.get(UserAccount, payment_env.customer_id)
        assert cust.blocked_until is None
        assert cust.is_blocked is False

    # 6th attempt within 60 seconds triggers 10-minute velocity block
    payment_env.adapter.pay_error = None
    pay_calls_before = len(payment_env.adapter.pay_calls)
    inq6 = _make_inquiry(payment_env)
    resp6 = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inq6["reference"],
            "idempotency_key": "vel-6th",
        },
        headers=payment_env.customer_headers,
    )
    assert resp6.status_code == 422
    body6 = resp6.json()
    assert body6["status"] == PaymentStatus.REJECTED.value
    assert body6["failure_code"] == "VELOCITY_BLOCKED"
    assert len(payment_env.adapter.pay_calls) == pay_calls_before

    with payment_env.SessionLocal() as db:
        cust = db.get(UserAccount, payment_env.customer_id)
        assert cust.is_blocked is False
        assert cust.blocked_until is not None
        assert cust.block_reason is not None
        audit = db.scalar(
            select(AuditLog).where(AuditLog.action == "USER_VELOCITY_BLOCK")
        )
        assert audit is not None
        assert audit.entity_id == payment_env.customer_id


def test_velocity_idempotent_retry_does_not_count_twice(payment_env):
    payment_env.fund(Decimal("5000.00"))
    _set_bill_amount(payment_env.adapter, Decimal("50.00"))

    inq1 = _make_inquiry(payment_env)
    first = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inq1["reference"],
            "idempotency_key": "idem-shared",
        },
        headers=payment_env.customer_headers,
    )
    assert first.status_code == 201

    # Replay the same idempotency_key 6 times -> should return 200 duplicate, no block
    for _ in range(6):
        replay = payment_env.client.post(
            "/api/v1/payments",
            json={
                "inquiry_reference": inq1["reference"],
                "idempotency_key": "idem-shared",
            },
            headers=payment_env.customer_headers,
        )
        assert replay.status_code == 200
        assert replay.json()["duplicate"] is True

    # 4 more distinct attempts (total 5 distinct attempts) still succeed
    for i in range(4):
        inq = _make_inquiry(payment_env)
        resp = payment_env.client.post(
            "/api/v1/payments",
            json={
                "inquiry_reference": inq["reference"],
                "idempotency_key": f"idem-distinct-{i}",
            },
            headers=payment_env.customer_headers,
        )
        assert resp.status_code == 201


def test_velocity_block_rejects_during_window_and_recovers_after_expiry(
    payment_env,
):
    payment_env.fund(Decimal("5000.00"))
    _set_bill_amount(payment_env.adapter, Decimal("50.00"))
    now = datetime.now(timezone.utc)

    # Seed 5 recent attempts in the last 30 seconds
    with payment_env.SessionLocal() as db:
        for i in range(5):
            status_val = (
                PaymentStatus.UNKNOWN if i == 0 else PaymentStatus.COMPLETED
            )
            _insert_payment(
                db,
                payment_env,
                amount=Decimal("50.00"),
                status=status_val,
                created_at=now - timedelta(seconds=30 - i),
                completed_at=(
                    now - timedelta(seconds=30 - i)
                    if status_val == PaymentStatus.COMPLETED
                    else None
                ),
            )

    # 6th attempt triggers 10-minute block
    inq6 = _make_inquiry(payment_env)
    r6 = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inq6["reference"],
            "idempotency_key": "trigger-block",
        },
        headers=payment_env.customer_headers,
    )
    assert r6.status_code == 422
    assert r6.json()["failure_code"] == "VELOCITY_BLOCKED"

    # Attempt during blocking window is rejected without calling biller
    inq7 = _make_inquiry(payment_env)
    r7 = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inq7["reference"],
            "idempotency_key": "during-block",
        },
        headers=payment_env.customer_headers,
    )
    assert r7.status_code == 422
    assert r7.json()["failure_code"] == "VELOCITY_BLOCKED"
    assert payment_env.adapter.pay_calls == []

    # Simulate 10-minute block expiry and old attempts moving outside 60s window
    past = now - timedelta(minutes=11)
    with payment_env.SessionLocal() as db:
        cust = db.get(UserAccount, payment_env.customer_id)
        cust.blocked_until = now - timedelta(seconds=1)
        for p in db.scalars(
            select(Payment).where(Payment.customer_id == payment_env.customer_id)
        ).all():
            p.created_at = past
        db.commit()

    # Attempt after block expires clears blocked_until and succeeds normally
    inq8 = _make_inquiry(payment_env)
    r8 = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inq8["reference"],
            "idempotency_key": "after-expiry",
        },
        headers=payment_env.customer_headers,
    )
    assert r8.status_code == 201
    assert r8.json()["status"] == PaymentStatus.COMPLETED.value

    with payment_env.SessionLocal() as db:
        cust = db.get(UserAccount, payment_env.customer_id)
        assert cust.blocked_until is None
        assert cust.block_reason is None


def test_velocity_config_env_and_staff_early_unblock(payment_env, monkeypatch):
    monkeypatch.setenv("PAYLINK_VELOCITY_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("PAYLINK_VELOCITY_WINDOW_SECONDS", "120")
    monkeypatch.setenv("PAYLINK_VELOCITY_BLOCK_MINUTES", "15")

    payment_env.fund(Decimal("5000.00"))
    payment_env.adapter.pay_error = BillerTimeout("Timeout")

    for i in range(2):
        inq = _make_inquiry(payment_env)
        resp = payment_env.client.post(
            "/api/v1/payments",
            json={
                "inquiry_reference": inq["reference"],
                "idempotency_key": f"cfg-vel-{i}",
            },
            headers=payment_env.customer_headers,
        )
        assert resp.status_code == 202

    # 3rd attempt exceeds configured max_attempts=2
    inq3 = _make_inquiry(payment_env)
    resp3 = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inq3["reference"],
            "idempotency_key": "cfg-vel-3",
        },
        headers=payment_env.customer_headers,
    )
    assert resp3.status_code == 422
    assert resp3.json()["failure_code"] == "VELOCITY_BLOCKED"

    # Support staff can clear active blocked_until early via unblock_user
    with payment_env.SessionLocal() as db:
        cust = db.get(UserAccount, payment_env.customer_id)
        assert cust.blocked_until is not None
        assert cust.is_blocked is False

        unblocked = user_management.unblock_user(
            db,
            actor_user_id=payment_env.staff_id,
            target_user_id=payment_env.customer_id,
            reason="Customer verified activity over phone.",
        )
        assert unblocked.blocked_until is None
        assert unblocked.block_reason is None
