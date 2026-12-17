import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select, update

from app.core.security import create_access_token
from app.integrations.billers.base import (
    BillerRejected,
    BillerStatusResult,
    BillerTimeout,
)
from app.models.audit_log import AuditLog
from app.models.commission_rule import CommissionRule
from app.models.fee_rule import FeeRule
from app.models.ledger import LedgerDirection, LedgerEntry, LedgerEntryType
from app.models.payment import Payment, PaymentStatus
from app.models.payment_status_history import PaymentStatusHistory
from app.models.promotion import Promotion
from app.models.user import UserAccount, UserRole
from app.models.wallet import Wallet, WalletStatus
from app.services import commission_service, payment_service, wallet_service
from app.services.commission_service import CommissionConfigurationError
from app.services.payment_retry_service import (
    apply_reconciliation_outcome,
    process_due_requeries,
    recover_stale_sent_to_biller,
)
from app.services.payment_service import (
    IdempotencyConflictError,
    PaymentAuthorizationError,
)
from app.services.payment_state import claim_payment_for_biller


def _set_fixed_fee(env, fee_str: str = "2.50"):
    with env.SessionLocal() as db:
        db.execute(
            update(FeeRule)
            .where(FeeRule.service_id == env.service_id)
            .values(fixed_amount=Decimal(fee_str))
        )
        db.commit()


def _create_user(env, *, role: UserRole, is_active=True, is_blocked=False):
    unique = uuid.uuid4().hex
    with env.SessionLocal() as db:
        user = UserAccount(
            full_name=f"{role.value} {unique[:6]}",
            phone_number=f"019{unique[:8]}",
            email=f"{role.value.lower()}-{unique[:8]}@example.com",
            national_id=f"5{unique[:13]}",
            role=role,
            is_active=is_active,
            is_blocked=is_blocked,
        )
        db.add(user)
        db.commit()
        token = create_access_token(user.id)
        return user.id, {"Authorization": f"Bearer {token}"}


def _agent_inquire_and_pay(env, *, key: str, headers=None, customer_id=None):
    inq_resp = env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(env.service_id),
            "input_values": {"meter_number": "M-100"},
            "customer_id": str(customer_id or env.customer_id),
        },
        headers=headers or env.agent_headers,
    )
    assert inq_resp.status_code == 201
    inquiry_ref = inq_resp.json()["reference"]

    pay_resp = env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inquiry_ref,
            "idempotency_key": key,
            "customer_id": str(customer_id or env.customer_id),
        },
        headers=headers or env.agent_headers,
    )
    return inq_resp.json(), pay_resp


def test_agent_assisted_payment_credits_commission_and_audit(payment_env):
    _set_fixed_fee(payment_env, "2.50")
    payment_env.fund(Decimal("500.00"))

    inquiry, pay_resp = _agent_inquire_and_pay(
        payment_env, key="agent-pay-1"
    )
    assert pay_resp.status_code == 201
    body = pay_resp.json()

    assert inquiry["fee_amount"] == "2.50"
    assert inquiry["total_amount"] == "102.50"
    assert body["status"] == PaymentStatus.COMPLETED.value
    assert body["agent_id"] == str(payment_env.agent_id)
    assert body["fee_amount"] == "2.50"
    assert body["commission_amount"] == "1.00"
    assert body["total_amount"] == "102.50"

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, uuid.UUID(body["id"]))
        assert payment.agent_id == payment_env.agent_id
        assert payment.customer_id == payment_env.customer_id
        assert payment.commission_amount == Decimal("1.00")

        # Customer wallet is debited 102.50
        cust_bal = wallet_service.get_wallet_balance(
            db, payment_env.wallet_id
        )
        assert cust_bal["ledger_balance"] == Decimal("397.50")

        # Agent wallet is created and credited 1.00
        agent_wallet = db.scalar(
            select(Wallet).where(Wallet.user_id == payment_env.agent_id)
        )
        assert agent_wallet is not None
        assert agent_wallet.currency == "EGP"
        assert agent_wallet.status == WalletStatus.ACTIVE

        agent_bal = wallet_service.get_wallet_balance(db, agent_wallet.id)
        assert agent_bal["ledger_balance"] == Decimal("1.00")
        assert agent_bal["available_balance"] == Decimal("1.00")

        comm_entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.wallet_id == agent_wallet.id,
                LedgerEntry.entry_type == LedgerEntryType.COMMISSION,
            )
        ).all()
        assert len(comm_entries) == 1
        assert comm_entries[0].direction == LedgerDirection.CREDIT
        assert comm_entries[0].amount == Decimal("1.00")
        assert comm_entries[0].running_balance == Decimal("1.00")
        assert comm_entries[0].reference_id == payment.id

        audits = db.scalars(
            select(AuditLog).where(
                AuditLog.action == "AGENT_COMMISSION",
                AuditLog.entity_id == comm_entries[0].id,
            )
        ).all()
        assert len(audits) == 1
        assert audits[0].actor_user_id == payment_env.agent_id
        assert audits[0].actor_role == "AGENT"
        assert audits[0].amount == Decimal("1.00")

        # PaymentStatusHistory reflects AGENT actor attribution
        history = db.scalars(
            select(PaymentStatusHistory)
            .where(PaymentStatusHistory.payment_id == payment.id)
            .order_by(PaymentStatusHistory.created_at, PaymentStatusHistory.id)
        ).all()
        assert [h.actor_role for h in history] == ["AGENT", "AGENT", "AGENT"]


def test_duplicate_resume_requery_and_reconciliation_never_credit_twice(
    payment_env,
):
    _set_fixed_fee(payment_env, "2.50")
    payment_env.fund(Decimal("1000.00"))

    # 1. Duplicate idempotent request
    inquiry, first_resp = _agent_inquire_and_pay(
        payment_env, key="agent-dup-1"
    )
    assert first_resp.status_code == 201
    second_resp = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inquiry["reference"],
            "idempotency_key": "agent-dup-1",
            "customer_id": str(payment_env.customer_id),
        },
        headers=payment_env.agent_headers,
    )
    assert second_resp.status_code == 200
    assert second_resp.json()["duplicate"] is True
    assert second_resp.json()["commission_amount"] == "1.00"

    # 2. Unknown -> Re-query completes -> second re-query does nothing
    payment_env.adapter.pay_error = BillerTimeout("Timeout")
    _, unk_resp = _agent_inquire_and_pay(payment_env, key="agent-unk-requery")
    assert unk_resp.status_code == 202
    unk_id = uuid.UUID(unk_resp.json()["id"])

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, unk_id)
        assert payment.commission_amount == Decimal("0.00")
        unknown_at = payment.unknown_at
        if unknown_at.tzinfo is None:
            unknown_at = unknown_at.replace(tzinfo=timezone.utc)

    payment_env.adapter.pay_error = None
    payment_env.adapter.status_result = BillerStatusResult(
        outcome="COMPLETED",
        biller_reference="REQ-OK-1",
    )
    with payment_env.SessionLocal() as db:
        assert (
            process_due_requeries(
                db,
                now=unknown_at + timedelta(minutes=1),
                gateway=payment_env.gateway,
            )
            == 1
        )
        assert (
            process_due_requeries(
                db,
                now=unknown_at + timedelta(minutes=5),
                gateway=payment_env.gateway,
            )
            == 0
        )

    # 3. Unknown -> Reconciliation confirms -> duplicate reconciliation no-op
    payment_env.adapter.pay_error = BillerTimeout("Timeout 2")
    _, rec_resp = _agent_inquire_and_pay(payment_env, key="agent-unk-recon")
    assert rec_resp.status_code == 202
    rec_id = uuid.UUID(rec_resp.json()["id"])

    with payment_env.SessionLocal() as db:
        apply_reconciliation_outcome(
            db,
            payment_id=rec_id,
            received=True,
            evidence="SETTLEMENT-OK",
        )
        apply_reconciliation_outcome(
            db,
            payment_id=rec_id,
            received=True,
            evidence="SETTLEMENT-OK",
        )

        # Also check direct credit_agent_commission replay on completed payment
        p_rec = db.get(Payment, rec_id)
        commission_service.credit_agent_commission(db, p_rec)
        db.commit()

        agent_wallet = db.scalar(
            select(Wallet).where(Wallet.user_id == payment_env.agent_id)
        )
        comm_entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.wallet_id == agent_wallet.id,
                LedgerEntry.entry_type == LedgerEntryType.COMMISSION,
            )
        ).all()
        assert len(comm_entries) == 3
        assert {e.running_balance for e in comm_entries} == {
            Decimal("1.00"),
            Decimal("2.00"),
            Decimal("3.00"),
        }
        assert wallet_service.get_ledger_balance(
            db, agent_wallet.id
        ) == Decimal("3.00")


def test_failed_rejected_unknown_and_pending_credit_no_commission(payment_env):
    _set_fixed_fee(payment_env, "2.50")
    payment_env.fund(Decimal("1000.00"))

    # 1. Biller refusal -> Refunded
    payment_env.adapter.pay_error = BillerRejected("Invalid", code="BAD")
    _, refused_resp = _agent_inquire_and_pay(
        payment_env, key="agent-refused"
    )
    assert refused_resp.status_code == 201
    assert refused_resp.json()["status"] == PaymentStatus.REFUNDED.value
    assert refused_resp.json()["commission_amount"] == "0.00"

    # 2. Risk rejection (below 5 EGP min) -> Rejected
    payment_env.adapter.pay_error = None
    with payment_env.SessionLocal() as db:
        from app.models.biller_service import BillerService

        svc = db.get(BillerService, payment_env.service_id)
        svc.min_amount = Decimal("1.00")
        db.commit()
    from app.integrations.billers.base import BillerInquiryResult

    payment_env.adapter.inquiry_result = BillerInquiryResult(
        bill_amount=Decimal("2.00"),
        biller_reference="SMALL",
        raw={},
    )
    _, rejected_resp = _agent_inquire_and_pay(
        payment_env, key="agent-rejected"
    )
    assert rejected_resp.status_code == 422
    assert rejected_resp.json()["status"] == PaymentStatus.REJECTED.value
    assert rejected_resp.json()["commission_amount"] == "0.00"

    # 3. Unknown + PENDING requery + reconciliation not received -> Refunded
    payment_env.adapter.inquiry_result = BillerInquiryResult(
        bill_amount=Decimal("100.00"),
        biller_reference="BILL-REF-001",
        raw={},
    )
    payment_env.adapter.pay_error = BillerTimeout("Timed out")
    _, unk_resp = _agent_inquire_and_pay(payment_env, key="agent-unk-fail")
    assert unk_resp.status_code == 202
    assert unk_resp.json()["commission_amount"] == "0.00"
    unk_id = uuid.UUID(unk_resp.json()["id"])

    with payment_env.SessionLocal() as db:
        p = db.get(Payment, unk_id)
        unknown_at = p.unknown_at
        if unknown_at.tzinfo is None:
            unknown_at = unknown_at.replace(tzinfo=timezone.utc)

    payment_env.adapter.pay_error = None
    payment_env.adapter.status_result = BillerStatusResult(outcome="PENDING")
    with payment_env.SessionLocal() as db:
        process_due_requeries(
            db,
            now=unknown_at + timedelta(minutes=1),
            gateway=payment_env.gateway,
        )
        assert db.get(Payment, unk_id).commission_amount == Decimal("0.00")

        apply_reconciliation_outcome(
            db,
            payment_id=unk_id,
            received=False,
            evidence="NOT-IN-FILE",
        )
        p = db.get(Payment, unk_id)
        assert p.status == PaymentStatus.REFUNDED
        assert p.commission_amount == Decimal("0.00")

        assert (
            db.scalar(
                select(Wallet).where(Wallet.user_id == payment_env.agent_id)
            )
            is None
        )
        assert (
            db.scalar(
                select(func.count(LedgerEntry.id)).where(
                    LedgerEntry.entry_type == LedgerEntryType.COMMISSION
                )
            )
            == 0
        )


def test_zero_fee_promotion_short_circuits_without_commission_rule(
    payment_env,
):
    payment_env.fund(Decimal("500.00"))

    with payment_env.SessionLocal() as db:
        # Remove all commission rules to verify zero-fee short-circuit
        db.execute(
            update(CommissionRule).values(is_active=False)
        )
        db.add(
            Promotion(
                biller_id=payment_env.biller_id,
                service_id=payment_env.service_id,
                name="Zero Fee Promo",
                start_date=date(2000, 1, 1),
                end_date=date(2099, 12, 31),
                fee_override=Decimal("0.00"),
                is_active=True,
            )
        )
        db.commit()

    inquiry, pay_resp = _agent_inquire_and_pay(
        payment_env, key="agent-zero-fee"
    )
    assert inquiry["fee_amount"] == "0.00"
    assert pay_resp.status_code == 201
    body = pay_resp.json()
    assert body["status"] == PaymentStatus.COMPLETED.value
    assert body["commission_amount"] == "0.00"

    with payment_env.SessionLocal() as db:
        assert (
            db.scalar(
                select(Wallet).where(Wallet.user_id == payment_env.agent_id)
            )
            is None
        )
        assert (
            db.scalar(
                select(func.count(LedgerEntry.id)).where(
                    LedgerEntry.entry_type == LedgerEntryType.COMMISSION
                )
            )
            == 0
        )


def test_missing_commission_rule_with_positive_fee_returns_409(payment_env):
    _set_fixed_fee(payment_env, "2.50")
    payment_env.fund(Decimal("500.00"))

    with payment_env.SessionLocal() as db:
        db.execute(update(CommissionRule).values(is_active=False))
        db.commit()

    _, pay_resp = _agent_inquire_and_pay(
        payment_env, key="agent-missing-comm-rule"
    )
    assert pay_resp.status_code == 409
    assert "commission rule" in pay_resp.json()["detail"].lower()


def test_customer_self_pay_leaves_agent_id_none_and_no_commission(
    payment_env,
):
    _set_fixed_fee(payment_env, "2.50")
    payment_env.fund(Decimal("500.00"))

    inq_resp = payment_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(payment_env.service_id),
            "input_values": {"meter_number": "M-100"},
        },
        headers=payment_env.customer_headers,
    )
    assert inq_resp.status_code == 201

    pay_resp = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inq_resp.json()["reference"],
            "idempotency_key": "self-pay-1",
        },
        headers=payment_env.customer_headers,
    )
    assert pay_resp.status_code == 201
    body = pay_resp.json()
    assert body["agent_id"] is None
    assert body["commission_amount"] == "0.00"

    with payment_env.SessionLocal() as db:
        assert (
            db.scalar(
                select(func.count(LedgerEntry.id)).where(
                    LedgerEntry.entry_type == LedgerEntryType.COMMISSION
                )
            )
            == 0
        )


def test_agent_and_customer_authorization_and_idempotency_isolation(
    payment_env,
):
    _set_fixed_fee(payment_env, "2.50")
    payment_env.fund(Decimal("500.00"))

    other_agent_id, other_agent_headers = _create_user(
        payment_env, role=UserRole.AGENT
    )
    admin_id, admin_headers = _create_user(payment_env, role=UserRole.ADMIN)
    blocked_cust_id, _ = _create_user(
        payment_env, role=UserRole.CUSTOMER, is_blocked=True
    )
    inactive_cust_id, _ = _create_user(
        payment_env, role=UserRole.CUSTOMER, is_active=False
    )
    blocked_agent_id, blocked_agent_headers = _create_user(
        payment_env, role=UserRole.AGENT, is_blocked=True
    )
    inactive_agent_id, inactive_agent_headers = _create_user(
        payment_env, role=UserRole.AGENT, is_active=False
    )

    # 1. Agent cannot inquire/pay without customer_id -> 422
    no_cust_inq = payment_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(payment_env.service_id),
            "input_values": {"meter_number": "M-100"},
        },
        headers=payment_env.agent_headers,
    )
    assert no_cust_inq.status_code == 422

    # Valid inquiry for target customer
    valid_inq = payment_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(payment_env.service_id),
            "input_values": {"meter_number": "M-100"},
            "customer_id": str(payment_env.customer_id),
        },
        headers=payment_env.agent_headers,
    ).json()

    no_cust_pay = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": valid_inq["reference"],
            "idempotency_key": "no-cust-pay",
        },
        headers=payment_env.agent_headers,
    )
    assert no_cust_pay.status_code == 422

    # 2. Missing customer -> 404
    missing_cust = payment_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(payment_env.service_id),
            "input_values": {"meter_number": "M-100"},
            "customer_id": str(uuid.uuid4()),
        },
        headers=payment_env.agent_headers,
    )
    assert missing_cust.status_code == 404

    # 3. Blocked, inactive, or non-customer target -> 403
    for bad_target in (blocked_cust_id, inactive_cust_id, admin_id):
        resp = payment_env.client.post(
            "/api/v1/bill-inquiries",
            json={
                "service_id": str(payment_env.service_id),
                "input_values": {"meter_number": "M-100"},
                "customer_id": str(bad_target),
            },
            headers=payment_env.agent_headers,
        )
        assert resp.status_code == 403

    # 4. Agent cannot pay using another customer's inquiry -> 404
    wrong_cust_pay = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": valid_inq["reference"],
            "idempotency_key": "wrong-cust-inq",
            "customer_id": str(payment_env.other_customer_id),
        },
        headers=payment_env.agent_headers,
    )
    assert wrong_cust_pay.status_code == 404

    # 5. Customer cannot supply a different customer_id -> 403
    cust_for_other = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": valid_inq["reference"],
            "idempotency_key": "cust-spoof",
            "customer_id": str(payment_env.other_customer_id),
        },
        headers=payment_env.customer_headers,
    )
    assert cust_for_other.status_code == 403

    # Complete the agent payment
    agent_pay_ok = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": valid_inq["reference"],
            "idempotency_key": "agent-shared-key",
            "customer_id": str(payment_env.customer_id),
        },
        headers=payment_env.agent_headers,
    )
    assert agent_pay_ok.status_code == 201

    # 6. Customer cannot resume an agent-initiated payment (even for self) -> 409
    cust_resume_agent = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": valid_inq["reference"],
            "idempotency_key": "agent-shared-key",
        },
        headers=payment_env.customer_headers,
    )
    assert cust_resume_agent.status_code == 409

    with payment_env.SessionLocal() as db:
        payment_row = db.get(Payment, uuid.UUID(agent_pay_ok.json()["id"]))
        customer_row = db.get(UserAccount, payment_env.customer_id)
        with pytest.raises(IdempotencyConflictError):
            payment_service.resume_payment(
                db,
                payment_row,
                payment_env.gateway,
                customer=customer_row,
                inquiry_reference=valid_inq["reference"],
                target_customer_id=customer_row.id,
            )

    # 7. Different agent cannot reuse another agent's idempotency_key -> 409
    other_agent_reuse = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": valid_inq["reference"],
            "idempotency_key": "agent-shared-key",
            "customer_id": str(payment_env.customer_id),
        },
        headers=other_agent_headers,
    )
    assert other_agent_reuse.status_code == 409

    # 8. Non-agent / non-customer roles (ADMIN, SUPPORT) -> 403
    for role_headers in (admin_headers, payment_env.staff_headers):
        inq = payment_env.client.post(
            "/api/v1/bill-inquiries",
            json={
                "service_id": str(payment_env.service_id),
                "input_values": {"meter_number": "M-100"},
                "customer_id": str(payment_env.customer_id),
            },
            headers=role_headers,
        )
        pay = payment_env.client.post(
            "/api/v1/payments",
            json={
                "inquiry_reference": valid_inq["reference"],
                "idempotency_key": "staff-try",
                "customer_id": str(payment_env.customer_id),
            },
            headers=role_headers,
        )
        assert inq.status_code == 403
        assert pay.status_code == 403

    # 9. Blocked / inactive agent rejected at API (401) and service (403-mapped)
    for bad_headers in (blocked_agent_headers, inactive_agent_headers):
        assert (
            payment_env.client.post(
                "/api/v1/bill-inquiries",
                json={
                    "service_id": str(payment_env.service_id),
                    "input_values": {"meter_number": "M-100"},
                    "customer_id": str(payment_env.customer_id),
                },
                headers=bad_headers,
            ).status_code
            == 401
        )
        assert (
            payment_env.client.post(
                "/api/v1/payments",
                json={
                    "inquiry_reference": valid_inq["reference"],
                    "idempotency_key": "blocked-agent-try",
                    "customer_id": str(payment_env.customer_id),
                },
                headers=bad_headers,
            ).status_code
            == 401
        )

    with payment_env.SessionLocal() as db:
        for bad_id in (blocked_agent_id, inactive_agent_id):
            bad_agent = db.get(UserAccount, bad_id)
            with pytest.raises(PaymentAuthorizationError):
                payment_service.create_bill_inquiry(
                    db,
                    customer=bad_agent,
                    service_id=payment_env.service_id,
                    input_values={"meter_number": "M-100"},
                    gateway=payment_env.gateway,
                    target_customer_id=payment_env.customer_id,
                )


def test_commission_effective_date_lookup_rounding_and_concurrent_wallet(
    payment_env,
):
    with payment_env.SessionLocal() as db:
        db.execute(update(CommissionRule).values(is_active=False))
        r1 = CommissionRule(
            rate=Decimal("0.3000"),
            effective_from=date(2026, 12, 1),
            effective_to=date(2026, 12, 15),
            is_active=True,
        )
        r2 = CommissionRule(
            rate=Decimal("0.4000"),
            effective_from=date(2026, 12, 16),
            effective_to=None,
            is_active=True,
        )
        db.add_all([r1, r2])
        db.commit()

        assert commission_service.calculate_commission(
            db, Decimal("2.50"), at_date=date(2026, 12, 15)
        ) == Decimal("0.75")
        # 1.52 * 0.40 = 0.608 -> ROUND_HALF_UP -> 0.61
        assert commission_service.calculate_commission(
            db, Decimal("1.52"), at_date=date(2026, 12, 16)
        ) == Decimal("0.61")
        # Exact .005 tie -> ROUND_HALF_UP: 0.0125 -> 0.01, 0.0625 * 0.40 ->
        # 0.025 (2.5 cents): fee 0.05 * 0.50 = 0.025 -> 0.03
        r2.rate = Decimal("0.5000")
        db.commit()
        assert commission_service.calculate_commission(
            db, Decimal("0.05"), at_date=date(2026, 12, 16)
        ) == Decimal("0.03")

        with pytest.raises(CommissionConfigurationError):
            commission_service.calculate_commission(
                db, 2.50, at_date=date(2026, 12, 16)
            )
        with pytest.raises(ValueError):
            commission_service.calculate_commission(
                db, Decimal("-1.00"), at_date=date(2026, 12, 16)
            )
        with pytest.raises(CommissionConfigurationError):
            commission_service.calculate_commission(
                db, Decimal("2.50"), at_date=date(2026, 11, 1)
            )

        # Simulate concurrent agent wallet creation race via savepoint rollback
        payment = Payment(
            reference=f"COMM-RACE-{uuid.uuid4().hex[:8]}",
            idempotency_key=f"comm-race-{uuid.uuid4().hex[:8]}",
            wallet_id=payment_env.wallet_id,
            customer_id=payment_env.customer_id,
            agent_id=payment_env.agent_id,
            service_id=payment_env.service_id,
            amount=Decimal("100.00"),
            fee_amount=Decimal("2.50"),
            commission_amount=Decimal("0.00"),
            total_amount=Decimal("102.50"),
            status=PaymentStatus.COMPLETED,
            completed_at=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
        )
        db.add(payment)
        db.commit()
        db.refresh(payment)

        original_flush = db.flush
        race_injected = {"done": False}

        def flush_with_wallet_race(*args, **kwargs):
            if not race_injected["done"] and any(
                isinstance(obj, Wallet)
                and obj.user_id == payment_env.agent_id
                for obj in db.new
            ):
                race_injected["done"] = True
                with payment_env.SessionLocal() as racer_db:
                    racer_db.add(
                        Wallet(
                            user_id=payment_env.agent_id,
                            currency="EGP",
                            status=WalletStatus.ACTIVE,
                        )
                    )
                    racer_db.commit()
            return original_flush(*args, **kwargs)

        db.flush = flush_with_wallet_race
        entry = commission_service.credit_agent_commission(db, payment)
        db.flush = original_flush
        db.commit()

        assert entry is not None
        assert entry.amount == Decimal("1.25")
        assert payment.commission_amount == Decimal("1.25")


def test_commission_cairo_date_and_agent_timeout_history_attribution(
    payment_env, monkeypatch
):
    class FakeCairoMidnight:
        @staticmethod
        def now(tz=None):
            # 22:30 UTC on Dec 17 == 00:30 Africa/Cairo on Dec 18
            return datetime(2026, 12, 17, 22, 30, tzinfo=timezone.utc)

    monkeypatch.setattr(commission_service, "datetime", FakeCairoMidnight)

    with payment_env.SessionLocal() as db:
        db.execute(update(CommissionRule).values(is_active=False))
        db.add_all(
            [
                CommissionRule(
                    rate=Decimal("0.3000"),
                    effective_from=date(2026, 12, 1),
                    effective_to=date(2026, 12, 17),
                    is_active=True,
                ),
                CommissionRule(
                    rate=Decimal("0.4000"),
                    effective_from=date(2026, 12, 18),
                    effective_to=None,
                    is_active=True,
                ),
            ]
        )
        db.commit()

        # Africa/Cairo date is Dec 18 -> 40% rule applies
        assert commission_service.calculate_commission(
            db, Decimal("2.50")
        ) == Decimal("1.00")

    # Live agent timeout attributes UNKNOWN transition to AGENT
    _set_fixed_fee(payment_env, "2.50")
    payment_env.fund(Decimal("500.00"))
    payment_env.adapter.pay_error = BillerTimeout("Live timeout")
    _, unk_resp = _agent_inquire_and_pay(
        payment_env, key="agent-live-timeout-attr"
    )
    assert unk_resp.status_code == 202
    live_unk_id = uuid.UUID(unk_resp.json()["id"])

    with payment_env.SessionLocal() as db:
        live_history = db.scalars(
            select(PaymentStatusHistory)
            .where(PaymentStatusHistory.payment_id == live_unk_id)
            .order_by(PaymentStatusHistory.created_at, PaymentStatusHistory.id)
        ).all()
        assert [h.actor_role for h in live_history] == [
            "AGENT",
            "AGENT",
            "AGENT",
        ]

        # Stale SentToBiller recovery attributes UNKNOWN to SYSTEM while
        # SentToBiller claim was attributed to AGENT
        stale = Payment(
            reference=f"STALE-AG-{uuid.uuid4().hex[:8]}",
            idempotency_key=f"stale-ag-{uuid.uuid4().hex[:8]}",
            wallet_id=payment_env.wallet_id,
            customer_id=payment_env.customer_id,
            agent_id=payment_env.agent_id,
            service_id=payment_env.service_id,
            amount=Decimal("100.00"),
            fee_amount=Decimal("2.50"),
            commission_amount=Decimal("0.00"),
            total_amount=Decimal("102.50"),
            status=PaymentStatus.INITIATED,
        )
        db.add(stale)
        db.commit()
        db.refresh(stale)

        wallet_service.create_wallet_hold(
            db=db,
            wallet_id=payment_env.wallet_id,
            payment_id=stale.id,
            actor_user_id=payment_env.agent_id,
            actor_role="AGENT",
        )
        claim_payment_for_biller(db, stale.id)

        now = datetime.now(timezone.utc)
        db.execute(
            update(Payment)
            .where(Payment.id == stale.id)
            .values(updated_at=now - timedelta(seconds=30))
        )
        db.commit()

        assert recover_stale_sent_to_biller(db, now=now, timeout_seconds=10) == 1
        stale_history = db.scalars(
            select(PaymentStatusHistory)
            .where(PaymentStatusHistory.payment_id == stale.id)
            .order_by(PaymentStatusHistory.created_at, PaymentStatusHistory.id)
        ).all()
        assert [h.actor_role for h in stale_history] == [
            "AGENT",
            "AGENT",
            "SYSTEM",
        ]
