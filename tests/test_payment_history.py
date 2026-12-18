import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select

from app.core.security import create_access_token
from app.integrations.billers.base import BillerRejected
from app.models.audit_log import AuditLog
from app.models.payment import Payment
from app.models.user import UserAccount, UserRole
from app.services import payment_service


def _create_inquiry(env, *, customer_id=None):
    target_id = customer_id or env.customer_id
    with env.SessionLocal() as db:
        customer = db.get(UserAccount, target_id)
        return payment_service.create_bill_inquiry(
            db,
            customer=customer,
            service_id=env.service_id,
            input_values={"meter_number": "M-202"},
            gateway=env.gateway,
        )


def _create_payment(env, inq_ref, key, *, actor_id=None, target_id=None):
    with env.SessionLocal() as db:
        actor = db.get(UserAccount, actor_id or env.customer_id)
        return payment_service.create_payment(
            db,
            customer=actor,
            inquiry_reference=inq_ref,
            idempotency_key=key,
            gateway=env.gateway,
            target_customer_id=target_id,
        )


def _make_admin_headers(env):
    with env.SessionLocal() as db:
        unique = uuid.uuid4().hex
        admin = UserAccount(
            full_name="Admin User",
            phone_number=f"013{unique[:8]}",
            email=f"admin-{unique}@example.com",
            national_id=f"6{unique[:13]}",
            role=UserRole.ADMIN,
            is_active=True,
            is_blocked=False,
        )
        db.add(admin)
        db.commit()
        token = create_access_token(admin.id)
        return {"Authorization": f"Bearer {token}"}


def test_support_and_admin_can_search_payments_with_filters_and_pagination(
    payment_env,
):
    payment_env.fund(Decimal("2000.00"))
    admin_headers = _make_admin_headers(payment_env)

    # Payment 1: Completed
    inq1 = _create_inquiry(payment_env)
    p1 = _create_payment(payment_env, inq1["reference"], "hist-1")

    # Payment 2: Failed -> Refunded
    payment_env.adapter.pay_error = BillerRejected(
        "Meter closed.",
        code="METER_CLOSED",
    )
    inq2 = _create_inquiry(payment_env)
    p2 = _create_payment(payment_env, inq2["reference"], "hist-2")

    # Payment 3: Another customer's Rejected payment (no funds)
    payment_env.adapter.pay_error = None
    with payment_env.SessionLocal() as db:
        from app.models.wallet import Wallet, WalletStatus

        other_wallet = Wallet(
            user_id=payment_env.other_customer_id,
            currency="EGP",
            status=WalletStatus.ACTIVE,
        )
        db.add(other_wallet)
        db.commit()
    inq3 = _create_inquiry(payment_env, customer_id=payment_env.other_customer_id)
    p3 = _create_payment(
        payment_env,
        inq3["reference"],
        "hist-3",
        actor_id=payment_env.other_customer_id,
    )

    # Adjust created_at timestamps to verify deterministic newest-first order
    base = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)
    with payment_env.SessionLocal() as db:
        for idx, pid in enumerate((p1["id"], p2["id"], p3["id"])):
            row = db.get(Payment, pid)
            row.created_at = base + timedelta(minutes=idx)
        db.commit()

    # 1. Search by payment reference (SUPPORT)
    by_ref = payment_env.client.get(
        "/api/v1/payments",
        params={"reference": p1["reference"]},
        headers=payment_env.staff_headers,
    )
    assert by_ref.status_code == 200
    body_ref = by_ref.json()
    assert body_ref["total"] == 1
    assert body_ref["message"] is None
    item = body_ref["items"][0]
    assert item["id"] == str(p1["id"])
    assert item["reference"] == p1["reference"]
    assert item["biller_code"] == "ELECTROCO"
    assert item["service_code"] == "ELEC-TEST"
    assert item["customer_id"] == str(payment_env.customer_id)
    assert item["customer_name"] == "Payment Test Customer"
    assert item["customer_phone"] is not None

    # 2. Search by biller_reference, customer_id, status, date range (ADMIN)
    by_biller_ref = payment_env.client.get(
        "/api/v1/payments",
        params={"biller_reference": "BILLER-PAY-001"},
        headers=admin_headers,
    )
    assert by_biller_ref.status_code == 200
    assert by_biller_ref.json()["total"] == 1

    by_cust_status = payment_env.client.get(
        "/api/v1/payments",
        params={
            "customer_id": str(payment_env.customer_id),
            "status": "Refunded",
            "date_from": "2026-12-17",
            "date_to": "2026-12-17",
        },
        headers=payment_env.staff_headers,
    )
    assert by_cust_status.status_code == 200
    assert by_cust_status.json()["total"] == 1
    assert by_cust_status.json()["items"][0]["id"] == str(p2["id"])
    assert by_cust_status.json()["items"][0]["failure_reason"] == "Meter closed."

    # 3. Pagination & newest-first ordering
    page1 = payment_env.client.get(
        "/api/v1/payments",
        params={"page": 1, "page_size": 2},
        headers=payment_env.staff_headers,
    )
    page2 = payment_env.client.get(
        "/api/v1/payments",
        params={"page": 2, "page_size": 2},
        headers=payment_env.staff_headers,
    )
    assert page1.status_code == 200
    assert page1.json()["total"] == 3
    assert [i["id"] for i in page1.json()["items"]] == [
        str(p3["id"]),
        str(p2["id"]),
    ]
    assert [i["id"] for i in page2.json()["items"]] == [str(p1["id"])]


def test_search_unknown_reference_returns_clear_no_results_message(payment_env):
    resp = payment_env.client.get(
        "/api/v1/payments",
        params={"reference": "PL-DOES-NOT-EXIST"},
        headers=payment_env.staff_headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["items"] == []
    assert data["total"] == 0
    assert data["message"] == "No payments found matching the search criteria."


def test_support_can_view_full_payment_detail_with_failure_and_history(
    payment_env,
):
    payment_env.fund(Decimal("500.00"))
    payment_env.adapter.pay_error = BillerRejected(
        "Account suspended by biller.",
        code="BILLER_SUSPENDED",
    )

    inq = _create_inquiry(payment_env)
    created = _create_payment(payment_env, inq["reference"], "detail-fail")

    detail = payment_env.client.get(
        f"/api/v1/payments/{created['id']}",
        headers=payment_env.staff_headers,
    )
    assert detail.status_code == 200
    body = detail.json()

    assert body["id"] == str(created["id"])
    assert body["reference"] == created["reference"]
    assert body["created_at"] is not None
    assert body["customer_id"] == str(payment_env.customer_id)
    assert body["customer_name"] == "Payment Test Customer"
    assert body["customer_phone"] is not None
    assert body["biller_code"] == "ELECTROCO"
    assert body["biller_name"] == "ElectroCo Test"
    assert body["service_code"] == "ELEC-TEST"
    assert body["service_name"] == "Electricity Test"
    assert body["amount"] == "100.00"
    assert body["fee_amount"] == "0.00"
    assert body["total_amount"] == "100.00"
    assert body["status"] == "Refunded"
    assert body["failure_code"] == "BILLER_SUSPENDED"
    assert body["failure_reason"] == "Account suspended by biller."
    assert len(body["history"]) == 4
    assert all("actor_user_id" in entry for entry in body["history"])
    assert all("details" in entry for entry in body["history"])


def test_unauthorized_search_and_detail_access_return_403_and_write_audit_log(
    payment_env,
):
    payment_env.fund(Decimal("500.00"))
    inq = _create_inquiry(payment_env)
    created = _create_payment(payment_env, inq["reference"], "auth-target")

    # CUSTOMER and AGENT cannot search payments -> 403 + AuditLog
    for actor_id, headers in (
        (payment_env.customer_id, payment_env.customer_headers),
        (payment_env.agent_id, payment_env.agent_headers),
    ):
        resp = payment_env.client.get(
            "/api/v1/payments",
            params={"reference": created["reference"]},
            headers=headers,
        )
        assert resp.status_code == 403

        with payment_env.SessionLocal() as db:
            audit = db.scalar(
                select(AuditLog).where(
                    AuditLog.entity_type == "PAYMENT",
                    AuditLog.actor_user_id == actor_id,
                    AuditLog.action == "PAYMENT_SEARCH_UNAUTHORIZED",
                )
            )
            assert audit is not None
            assert audit.reason is not None

    # Other customer and unassigned agent cannot view payment detail -> 403 + AuditLog
    for actor_id, headers in (
        (payment_env.other_customer_id, payment_env.other_headers),
        (payment_env.agent_id, payment_env.agent_headers),
    ):
        resp = payment_env.client.get(
            f"/api/v1/payments/{created['id']}",
            headers=headers,
        )
        assert resp.status_code == 403

        with payment_env.SessionLocal() as db:
            audit = db.scalar(
                select(AuditLog).where(
                    AuditLog.entity_type == "PAYMENT",
                    AuditLog.entity_id == created["id"],
                    AuditLog.actor_user_id == actor_id,
                    AuditLog.action == "PAYMENT_DETAIL_UNAUTHORIZED",
                )
            )
            assert audit is not None
            assert audit.before_state == {"authorized": False}
            assert audit.after_state["denied"] is True
