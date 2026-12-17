import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.core.security import create_access_token
from app.database.base import Base
from app.database.connection import get_db
from app.integrations.billers.base import BillerInquiryResult
from app.integrations.billers.registry import get_biller_gateway
from app.main import app
from app.models.audit_log import AuditLog
from app.models.biller import Biller, BillerCategory
from app.models.biller_service import BillerService
from app.models.payment import PaymentStatus
from app.models.service_input_field import InputDataType, ServiceInputField
from app.models.user import UserAccount, UserRole, VerificationLevel
from app.models.wallet import Wallet, WalletStatus
from app.services import fee_service, risk_service
from tests.conftest import FakeAdapter, FakeGateway, add_wallet_funds

EGYPT_TZ = ZoneInfo("Africa/Cairo")


def _egypt_today() -> date:
    return datetime.now(timezone.utc).astimezone(EGYPT_TZ).date()


@pytest.fixture
def config_env(monkeypatch):
    monkeypatch.setenv(
        "PAYLINK_JWT_SECRET",
        "test-jwt-secret-that-is-at-least-32-characters-long",
    )

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
    )
    Base.metadata.create_all(bind=engine)

    adapter = FakeAdapter()
    gateway = FakeGateway(adapter)
    unique = uuid.uuid4().hex

    with TestingSessionLocal() as db:
        admin = UserAccount(
            full_name="Config Admin",
            phone_number=f"010{unique[:8]}",
            email=f"admin-{unique}@example.com",
            national_id=f"1{unique[:13]}",
            role=UserRole.ADMIN,
            is_active=True,
            is_blocked=False,
        )
        customer = UserAccount(
            full_name="Config Customer",
            phone_number=f"011{unique[:8]}",
            email=f"customer-{unique}@example.com",
            national_id=f"2{unique[:13]}",
            role=UserRole.CUSTOMER,
            verification_level=VerificationLevel.BASIC,
            is_active=True,
            is_blocked=False,
        )
        agent = UserAccount(
            full_name="Config Agent",
            phone_number=f"012{unique[:8]}",
            email=f"agent-{unique}@example.com",
            national_id=f"3{unique[:13]}",
            role=UserRole.AGENT,
            is_active=True,
            is_blocked=False,
        )
        support = UserAccount(
            full_name="Config Support",
            phone_number=f"015{unique[:8]}",
            email=f"support-{unique}@example.com",
            national_id=f"4{unique[:13]}",
            role=UserRole.SUPPORT,
            is_active=True,
            is_blocked=False,
        )
        db.add_all([admin, customer, agent, support])
        db.commit()

        wallet = Wallet(
            user_id=customer.id,
            currency="EGP",
            status=WalletStatus.ACTIVE,
        )
        db.add(wallet)

        biller = Biller(
            code="CFG-ELEC",
            name="Config ElectroCo",
            category=BillerCategory.ELECTRICITY,
            is_active=True,
        )
        db.add(biller)
        db.flush()

        service = BillerService(
            biller_id=biller.id,
            code="CFG-ELEC-SVC",
            name="Config Electricity",
            min_amount=Decimal("1.00"),
            max_amount=Decimal("50000.00"),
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
        db.commit()

        admin_id = admin.id
        customer_id = customer.id
        wallet_id = wallet.id
        biller_id = biller.id
        service_id = service.id

        tokens = {
            "admin": create_access_token(admin.id),
            "customer": create_access_token(customer.id),
            "agent": create_access_token(agent.id),
            "support": create_access_token(support.id),
        }

    def override_get_db():
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_biller_gateway] = lambda: gateway

    def fund(amount=Decimal("50000.00")):
        with TestingSessionLocal() as db:
            add_wallet_funds(db, wallet_id, amount)

    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            SessionLocal=TestingSessionLocal,
            adapter=adapter,
            admin_id=admin_id,
            customer_id=customer_id,
            wallet_id=wallet_id,
            biller_id=biller_id,
            service_id=service_id,
            admin_headers={"Authorization": f"Bearer {tokens['admin']}"},
            customer_headers={"Authorization": f"Bearer {tokens['customer']}"},
            agent_headers={"Authorization": f"Bearer {tokens['agent']}"},
            support_headers={"Authorization": f"Bearer {tokens['support']}"},
            fund=fund,
        )

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def _create_default_fee(client, service_id, headers):
    resp = client.post(
        "/api/v1/fees",
        json={
            "service_id": str(service_id),
            "fee_type": "FIXED",
            "fixed_amount": "2.50",
            "reason": "Initial fixed fee setup",
        },
        headers=headers,
    )
    assert resp.status_code == 201
    return resp.json()


def _create_default_limit(client, headers):
    resp = client.post(
        "/api/v1/limits",
        json={
            "scope": "GLOBAL",
            "verification_level": "BASIC",
            "min_single_payment": "5.00",
            "single_payment_limit": "10000.00",
            "daily_amount_limit": "5000.00",
            "daily_txn_limit": 0,
            "reason": "Initial BASIC global limits",
        },
        headers=headers,
    )
    assert resp.status_code == 201
    return resp.json()


# ------------------------------------------------------------------
# 1. Authorization
# ------------------------------------------------------------------


def test_configuration_endpoints_require_admin_role(config_env):
    fee = _create_default_fee(
        config_env.client, config_env.service_id, config_env.admin_headers
    )
    limit = _create_default_limit(
        config_env.client, config_env.admin_headers
    )

    fee_id = fee["id"]
    limit_id = limit["id"]

    fee_payload = {
        "service_id": str(config_env.service_id),
        "fee_type": "FIXED",
        "fixed_amount": "3.00",
        "reason": "Auth check",
    }
    limit_payload = {
        "scope": "GLOBAL",
        "min_single_payment": "5.00",
        "single_payment_limit": "1000.00",
        "daily_amount_limit": "2000.00",
        "reason": "Auth check",
    }

    endpoints = [
        ("GET", "/api/v1/fees", None),
        ("GET", f"/api/v1/fees/{fee_id}", None),
        ("POST", "/api/v1/fees", fee_payload),
        (
            "PATCH",
            f"/api/v1/fees/{fee_id}",
            {"fixed_amount": "4.00", "reason": "Auth check"},
        ),
        (
            "PATCH",
            f"/api/v1/fees/{fee_id}/deactivate",
            {"reason": "Auth check"},
        ),
        ("GET", "/api/v1/limits", None),
        ("GET", f"/api/v1/limits/{limit_id}", None),
        ("POST", "/api/v1/limits", limit_payload),
        (
            "PATCH",
            f"/api/v1/limits/{limit_id}",
            {"daily_amount_limit": "3000.00", "reason": "Auth check"},
        ),
        (
            "PATCH",
            f"/api/v1/limits/{limit_id}/deactivate",
            {"reason": "Auth check"},
        ),
    ]

    for method, url, body in endpoints:
        unauth = config_env.client.request(method, url, json=body)
        assert unauth.status_code == 401, f"{method} {url} unauth"

        for role_name, headers in (
            ("customer", config_env.customer_headers),
            ("agent", config_env.agent_headers),
            ("support", config_env.support_headers),
        ):
            forbidden = config_env.client.request(
                method, url, json=body, headers=headers
            )
            assert (
                forbidden.status_code == 403
            ), f"{method} {url} for {role_name}"


# ------------------------------------------------------------------
# 2. Validation & Not-Found Handling
# ------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        # Blank / whitespace-only reason
        {
            "fee_type": "FIXED",
            "fixed_amount": "2.50",
            "reason": "   ",
        },
        # Negative fixed_amount
        {
            "fee_type": "FIXED",
            "fixed_amount": "-1.00",
            "reason": "Negative fee",
        },
        # > 2 decimals money
        {
            "fee_type": "FIXED",
            "fixed_amount": "2.555",
            "reason": "Too many decimals",
        },
        # Non-finite amount
        {
            "fee_type": "FIXED",
            "fixed_amount": "NaN",
            "reason": "NaN amount",
        },
        # FIXED missing fixed_amount
        {
            "fee_type": "FIXED",
            "reason": "Missing fixed amount",
        },
        # FIXED with percentage_rate
        {
            "fee_type": "FIXED",
            "fixed_amount": "2.50",
            "percentage_rate": "0.0150",
            "reason": "Conflicting rate",
        },
        # FIXED with tiers
        {
            "fee_type": "FIXED",
            "fixed_amount": "2.50",
            "tiers": [
                {
                    "from_amount": "0.00",
                    "to_amount": "100.00",
                    "fee_amount": "1.00",
                }
            ],
            "reason": "Conflicting tiers",
        },
        # PERCENTAGE missing percentage_rate
        {
            "fee_type": "PERCENTAGE",
            "reason": "Missing rate",
        },
        # PERCENTAGE negative or > 1 or > 4 decimals
        {
            "fee_type": "PERCENTAGE",
            "percentage_rate": "-0.0100",
            "reason": "Negative rate",
        },
        {
            "fee_type": "PERCENTAGE",
            "percentage_rate": "1.0001",
            "reason": "Rate above 1",
        },
        {
            "fee_type": "PERCENTAGE",
            "percentage_rate": "0.01505",
            "reason": "Rate > 4 decimals",
        },
        # PERCENTAGE with fixed_amount
        {
            "fee_type": "PERCENTAGE",
            "percentage_rate": "0.0150",
            "fixed_amount": "1.00",
            "reason": "Conflicting fixed amount",
        },
        # TIERED without tiers
        {
            "fee_type": "TIERED",
            "tiers": [],
            "reason": "Empty tiers",
        },
        # TIERED with fixed_amount
        {
            "fee_type": "TIERED",
            "fixed_amount": "1.00",
            "tiers": [
                {
                    "from_amount": "0.00",
                    "to_amount": "100.00",
                    "fee_amount": "1.00",
                }
            ],
            "reason": "Tiered with fixed amount",
        },
        # TIERED with from_amount > to_amount
        {
            "fee_type": "TIERED",
            "tiers": [
                {
                    "from_amount": "200.00",
                    "to_amount": "100.00",
                    "fee_amount": "2.00",
                }
            ],
            "reason": "Inverted tier bounds",
        },
        # TIERED with overlapping tiers
        {
            "fee_type": "TIERED",
            "tiers": [
                {
                    "from_amount": "0.00",
                    "to_amount": "200.00",
                    "fee_amount": "2.00",
                },
                {
                    "from_amount": "200.00",
                    "to_amount": "500.00",
                    "fee_amount": "4.00",
                },
            ],
            "reason": "Overlapping tiers at 200",
        },
        # effective_to < effective_from
        {
            "fee_type": "FIXED",
            "fixed_amount": "2.50",
            "effective_from": "2026-12-20",
            "effective_to": "2026-12-10",
            "reason": "Invalid date range",
        },
    ],
)
def test_fee_rule_create_validation_rejections(config_env, payload):
    body = {"service_id": str(config_env.service_id), **payload}
    resp = config_env.client.post(
        "/api/v1/fees", json=body, headers=config_env.admin_headers
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]


@pytest.mark.parametrize(
    "payload",
    [
        # Unsupported scopes
        {
            "scope": "PER_USER",
            "single_payment_limit": "500.00",
            "daily_amount_limit": "1000.00",
            "reason": "Unsupported scope",
        },
        {
            "scope": "PER_AGENT",
            "single_payment_limit": "500.00",
            "daily_amount_limit": "1000.00",
            "reason": "Unsupported scope",
        },
        # GLOBAL with non-null service_id
        {
            "scope": "GLOBAL",
            "service_id": "00000000-0000-0000-0000-000000000001",
            "single_payment_limit": "500.00",
            "daily_amount_limit": "1000.00",
            "reason": "Global cannot have service_id",
        },
        # PER_SERVICE without service_id
        {
            "scope": "PER_SERVICE",
            "single_payment_limit": "500.00",
            "daily_amount_limit": "1000.00",
            "reason": "Per service needs service_id",
        },
        # min_single_payment <= 0
        {
            "scope": "GLOBAL",
            "min_single_payment": "0.00",
            "single_payment_limit": "500.00",
            "daily_amount_limit": "1000.00",
            "reason": "Zero min payment",
        },
        # single_payment_limit < min_single_payment
        {
            "scope": "GLOBAL",
            "min_single_payment": "50.00",
            "single_payment_limit": "49.99",
            "daily_amount_limit": "1000.00",
            "reason": "Single limit below min",
        },
        # daily_amount_limit <= 0
        {
            "scope": "GLOBAL",
            "min_single_payment": "5.00",
            "single_payment_limit": "500.00",
            "daily_amount_limit": "0.00",
            "reason": "Zero daily limit",
        },
        # daily_txn_limit < 0
        {
            "scope": "GLOBAL",
            "min_single_payment": "5.00",
            "single_payment_limit": "500.00",
            "daily_amount_limit": "1000.00",
            "daily_txn_limit": -1,
            "reason": "Negative txn limit",
        },
        # effective_to < effective_from
        {
            "scope": "GLOBAL",
            "min_single_payment": "5.00",
            "single_payment_limit": "500.00",
            "daily_amount_limit": "1000.00",
            "effective_from": "2026-12-25",
            "effective_to": "2026-12-20",
            "reason": "Invalid date range",
        },
        # Blank reason
        {
            "scope": "GLOBAL",
            "min_single_payment": "5.00",
            "single_payment_limit": "500.00",
            "daily_amount_limit": "1000.00",
            "reason": "   ",
        },
    ],
)
def test_limit_rule_create_validation_rejections(config_env, payload):
    resp = config_env.client.post(
        "/api/v1/limits", json=payload, headers=config_env.admin_headers
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]


def test_patch_merged_state_validation_and_not_found(config_env):
    fee = _create_default_fee(
        config_env.client, config_env.service_id, config_env.admin_headers
    )
    limit = _create_default_limit(config_env.client, config_env.admin_headers)

    # Nonexistent service_id on create -> 404
    missing_svc_id = str(uuid.uuid4())
    resp_fee_404 = config_env.client.post(
        "/api/v1/fees",
        json={
            "service_id": missing_svc_id,
            "fee_type": "FIXED",
            "fixed_amount": "2.00",
            "reason": "Missing service",
        },
        headers=config_env.admin_headers,
    )
    assert resp_fee_404.status_code == 404
    assert "Service not found" in resp_fee_404.json()["detail"]

    resp_limit_404 = config_env.client.post(
        "/api/v1/limits",
        json={
            "scope": "PER_SERVICE",
            "service_id": missing_svc_id,
            "min_single_payment": "5.00",
            "single_payment_limit": "500.00",
            "daily_amount_limit": "1000.00",
            "reason": "Missing service",
        },
        headers=config_env.admin_headers,
    )
    assert resp_limit_404.status_code == 404
    assert "Service not found" in resp_limit_404.json()["detail"]

    # Nonexistent rule_id -> 404
    missing_rule = str(uuid.uuid4())
    assert (
        config_env.client.get(
            f"/api/v1/fees/{missing_rule}", headers=config_env.admin_headers
        ).status_code
        == 404
    )
    assert (
        config_env.client.get(
            f"/api/v1/limits/{missing_rule}", headers=config_env.admin_headers
        ).status_code
        == 404
    )

    # Partial PATCH on FeeRule: switching to PERCENTAGE without clearing
    # fixed_amount -> 400
    bad_fee_patch = config_env.client.patch(
        f"/api/v1/fees/{fee['id']}",
        json={
            "fee_type": "PERCENTAGE",
            "percentage_rate": "0.0200",
            "reason": "Incomplete type switch",
        },
        headers=config_env.admin_headers,
    )
    assert bad_fee_patch.status_code == 400
    assert "fixed_amount must be null" in bad_fee_patch.json()["detail"]

    # Partial PATCH on FeeRule: effective_to before existing effective_from -> 400
    bad_fee_date = config_env.client.patch(
        f"/api/v1/fees/{fee['id']}",
        json={
            "effective_to": (_egypt_today() - timedelta(days=1)).isoformat(),
            "reason": "Invalid end date",
        },
        headers=config_env.admin_headers,
    )
    assert bad_fee_date.status_code == 400
    assert "effective_to" in bad_fee_date.json()["detail"]

    # Partial PATCH on LimitRule: single_payment_limit < existing min -> 400
    bad_limit_patch = config_env.client.patch(
        f"/api/v1/limits/{limit['id']}",
        json={
            "single_payment_limit": "4.00",
            "reason": "Below existing min",
        },
        headers=config_env.admin_headers,
    )
    assert bad_limit_patch.status_code == 400
    assert "single_payment_limit" in bad_limit_patch.json()["detail"]

    # Partial PATCH on LimitRule: switching GLOBAL -> PER_SERVICE without
    # service_id -> 400
    bad_scope_patch = config_env.client.patch(
        f"/api/v1/limits/{limit['id']}",
        json={
            "scope": "PER_SERVICE",
            "reason": "Missing service_id on scope change",
        },
        headers=config_env.admin_headers,
    )
    assert bad_scope_patch.status_code == 400
    assert "service_id is required" in bad_scope_patch.json()["detail"]

    # Blank reason on deactivate -> 422
    bad_deactivate = config_env.client.patch(
        f"/api/v1/fees/{fee['id']}/deactivate",
        json={"reason": "   "},
        headers=config_env.admin_headers,
    )
    assert bad_deactivate.status_code == 422

    # Failed validations above did NOT create any extra audit logs (only the 2 creates)
    with config_env.SessionLocal() as db:
        audits = db.scalars(select(AuditLog)).all()
        assert len(audits) == 2


# ------------------------------------------------------------------
# 3. Runtime Effect & Effective Dates (Fees & Limits)
# ------------------------------------------------------------------


def test_fee_crud_immediately_affects_bill_inquiries_without_redeploy(
    config_env,
):
    config_env.adapter.inquiry_result = BillerInquiryResult(
        bill_amount=Decimal("250.00"),
        biller_reference="CFG-INQ-1",
        raw={},
    )

    # 1. Create FIXED rule -> immediate effect on /bill-inquiries
    fixed = _create_default_fee(
        config_env.client, config_env.service_id, config_env.admin_headers
    )
    assert fixed["created_by"] == str(config_env.admin_id)

    inq1 = config_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(config_env.service_id),
            "input_values": {"meter_number": "M-101"},
        },
        headers=config_env.customer_headers,
    )
    assert inq1.status_code == 201
    assert inq1.json()["fee_amount"] == "2.50"
    assert inq1.json()["total_amount"] == "252.50"

    # 2. PATCH rule to PERCENTAGE (2.00%, min_fee 6.00) -> min 6.00 applies
    patch_pct = config_env.client.patch(
        f"/api/v1/fees/{fixed['id']}",
        json={
            "fee_type": "PERCENTAGE",
            "fixed_amount": None,
            "percentage_rate": "0.0200",
            "min_fee": "6.00",
            "reason": "Switch to percentage pricing",
        },
        headers=config_env.admin_headers,
    )
    assert patch_pct.status_code == 200
    assert patch_pct.json()["fee_type"] == "PERCENTAGE"

    inq2 = config_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(config_env.service_id),
            "input_values": {"meter_number": "M-102"},
        },
        headers=config_env.customer_headers,
    )
    assert inq2.status_code == 201
    assert inq2.json()["fee_amount"] == "6.00"
    assert inq2.json()["total_amount"] == "256.00"

    # 3. Create TIERED rule -> takes precedence by newer created_at
    tiered = config_env.client.post(
        "/api/v1/fees",
        json={
            "service_id": str(config_env.service_id),
            "fee_type": "TIERED",
            "tiers": [
                {
                    "from_amount": "0.00",
                    "to_amount": "200.00",
                    "fee_amount": "2.00",
                    "percentage_rate": "0.0000",
                },
                {
                    "from_amount": "200.01",
                    "to_amount": "10000.00",
                    "fee_amount": "4.50",
                    "percentage_rate": "0.0100",
                },
            ],
            "reason": "Introduce tiered pricing",
        },
        headers=config_env.admin_headers,
    )
    assert tiered.status_code == 201
    tiered_body = tiered.json()
    assert len(tiered_body["tiers"]) == 2

    # 250.00 matches second tier: 4.50 + 250.00 * 0.0100 = 7.00
    inq3 = config_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(config_env.service_id),
            "input_values": {"meter_number": "M-103"},
        },
        headers=config_env.customer_headers,
    )
    assert inq3.status_code == 201
    assert inq3.json()["fee_amount"] == "7.00"
    assert inq3.json()["total_amount"] == "257.00"

    # 4. Deactivate TIERED rule -> reverts to the earlier active PERCENTAGE rule
    deact = config_env.client.patch(
        f"/api/v1/fees/{tiered_body['id']}/deactivate",
        json={"reason": "Roll back tiered fee"},
        headers=config_env.admin_headers,
    )
    assert deact.status_code == 200
    assert deact.json()["is_active"] is False

    # Listing active vs include_inactive
    active_list = config_env.client.get(
        f"/api/v1/fees?service_id={config_env.service_id}",
        headers=config_env.admin_headers,
    ).json()
    all_list = config_env.client.get(
        f"/api/v1/fees?service_id={config_env.service_id}&include_inactive=true",
        headers=config_env.admin_headers,
    ).json()
    assert len(active_list) == 1
    assert len(all_list) == 2

    inq4 = config_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(config_env.service_id),
            "input_values": {"meter_number": "M-104"},
        },
        headers=config_env.customer_headers,
    )
    assert inq4.status_code == 201
    assert inq4.json()["fee_amount"] == "6.00"


def test_future_dated_fee_and_limit_rules_respect_effective_dates(
    config_env, monkeypatch
):
    config_env.fund(Decimal("50000.00"))
    today = _egypt_today()
    future_date = today + timedelta(days=5)

    # Active today: fee 2.00, limit single max 100.00, daily 500.00
    config_env.client.post(
        "/api/v1/fees",
        json={
            "service_id": str(config_env.service_id),
            "fee_type": "FIXED",
            "fixed_amount": "2.00",
            "effective_from": today.isoformat(),
            "reason": "Current fee",
        },
        headers=config_env.admin_headers,
    )
    config_env.client.post(
        "/api/v1/limits",
        json={
            "scope": "GLOBAL",
            "min_single_payment": "5.00",
            "single_payment_limit": "100.00",
            "daily_amount_limit": "500.00",
            "effective_from": today.isoformat(),
            "reason": "Current limit",
        },
        headers=config_env.admin_headers,
    )

    # Future-dated: fee 9.00, limit single max 1000.00, daily 2000.00
    future_fee = config_env.client.post(
        "/api/v1/fees",
        json={
            "service_id": str(config_env.service_id),
            "fee_type": "FIXED",
            "fixed_amount": "9.00",
            "effective_from": future_date.isoformat(),
            "reason": "Scheduled fee increase",
        },
        headers=config_env.admin_headers,
    )
    assert future_fee.status_code == 201

    future_limit = config_env.client.post(
        "/api/v1/limits",
        json={
            "scope": "GLOBAL",
            "min_single_payment": "5.00",
            "single_payment_limit": "1000.00",
            "daily_amount_limit": "2000.00",
            "effective_from": future_date.isoformat(),
            "reason": "Scheduled limit increase",
        },
        headers=config_env.admin_headers,
    )
    assert future_limit.status_code == 201

    # Today: current fee (2.00) and current limit (max 100.00) apply
    config_env.adapter.inquiry_result = BillerInquiryResult(
        bill_amount=Decimal("200.00"),
        biller_reference="FUT-1",
        raw={},
    )
    inq_today = config_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(config_env.service_id),
            "input_values": {"meter_number": "M-FUT-1"},
        },
        headers=config_env.customer_headers,
    )
    assert inq_today.status_code == 201
    assert inq_today.json()["fee_amount"] == "2.00"

    pay_today = config_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inq_today.json()["reference"],
            "idempotency_key": "fut-today-1",
        },
        headers=config_env.customer_headers,
    )
    assert pay_today.status_code == 422
    assert pay_today.json()["failure_code"] == "AMOUNT_ABOVE_MAXIMUM"

    # Simulate arrival of future_date in Africa/Cairo
    future_utc_dt = datetime(
        future_date.year,
        future_date.month,
        future_date.day,
        10,
        0,
        tzinfo=EGYPT_TZ,
    ).astimezone(timezone.utc)

    class FakeFutureDatetime:
        @staticmethod
        def now(tz=None):
            return future_utc_dt

    monkeypatch.setattr(fee_service, "datetime", FakeFutureDatetime)
    monkeypatch.setattr(risk_service, "datetime", FakeFutureDatetime)

    inq_future = config_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(config_env.service_id),
            "input_values": {"meter_number": "M-FUT-2"},
        },
        headers=config_env.customer_headers,
    )
    assert inq_future.status_code == 201
    assert inq_future.json()["fee_amount"] == "9.00"

    pay_future = config_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inq_future.json()["reference"],
            "idempotency_key": "fut-future-1",
        },
        headers=config_env.customer_headers,
    )
    assert pay_future.status_code == 201
    assert pay_future.json()["status"] == PaymentStatus.COMPLETED.value


def test_limit_crud_immediately_affects_payment_enforcement(config_env):
    config_env.fund(Decimal("50000.00"))
    _create_default_fee(
        config_env.client, config_env.service_id, config_env.admin_headers
    )

    # Create PER_SERVICE limit with tight single max 150.00 and daily 250.00
    created = config_env.client.post(
        "/api/v1/limits",
        json={
            "scope": "PER_SERVICE",
            "service_id": str(config_env.service_id),
            "verification_level": "BASIC",
            "min_single_payment": "10.00",
            "single_payment_limit": "150.00",
            "daily_amount_limit": "250.00",
            "reason": "Tight service limit",
        },
        headers=config_env.admin_headers,
    )
    assert created.status_code == 201
    limit_id = created.json()["id"]
    assert created.json()["updated_by"] == str(config_env.admin_id)

    # Amount 200.00 fails (> 150.00)
    config_env.adapter.inquiry_result = BillerInquiryResult(
        bill_amount=Decimal("200.00"),
        biller_reference="LIM-1",
        raw={},
    )
    inq1 = config_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(config_env.service_id),
            "input_values": {"meter_number": "M-LIM-1"},
        },
        headers=config_env.customer_headers,
    ).json()
    pay1 = config_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inq1["reference"],
            "idempotency_key": "lim-fail-1",
        },
        headers=config_env.customer_headers,
    )
    assert pay1.status_code == 422
    assert pay1.json()["failure_code"] == "AMOUNT_ABOVE_MAXIMUM"

    # PATCH limit to raise single_payment_limit=300.00 and daily=500.00
    patched = config_env.client.patch(
        f"/api/v1/limits/{limit_id}",
        json={
            "single_payment_limit": "300.00",
            "daily_amount_limit": "500.00",
            "reason": "Raise service limit",
        },
        headers=config_env.admin_headers,
    )
    assert patched.status_code == 200
    assert patched.json()["single_payment_limit"] == "300.00"

    # Same 200.00 amount now succeeds immediately without redeploy
    inq2 = config_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(config_env.service_id),
            "input_values": {"meter_number": "M-LIM-2"},
        },
        headers=config_env.customer_headers,
    ).json()
    pay2 = config_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inq2["reference"],
            "idempotency_key": "lim-pass-1",
        },
        headers=config_env.customer_headers,
    )
    assert pay2.status_code == 201
    assert pay2.json()["status"] == PaymentStatus.COMPLETED.value

    # Deactivate PER_SERVICE limit -> falls back to defaults (5..10000 / 5000 daily)
    deact = config_env.client.patch(
        f"/api/v1/limits/{limit_id}/deactivate",
        json={"reason": "Remove custom limit"},
        headers=config_env.admin_headers,
    )
    assert deact.status_code == 200
    assert deact.json()["is_active"] is False

    # Filter checks on GET /limits
    active_limits = config_env.client.get(
        f"/api/v1/limits?scope=PER_SERVICE&service_id={config_env.service_id}",
        headers=config_env.admin_headers,
    ).json()
    all_limits = config_env.client.get(
        f"/api/v1/limits?scope=PER_SERVICE&service_id={config_env.service_id}"
        "&verification_level=BASIC&include_inactive=true",
        headers=config_env.admin_headers,
    ).json()
    assert active_limits == []
    assert len(all_limits) == 1

    # 600.00 succeeds under default limits (5000.00 daily - 200.00 spent)
    config_env.adapter.inquiry_result = BillerInquiryResult(
        bill_amount=Decimal("600.00"),
        biller_reference="LIM-3",
        raw={},
    )
    inq3 = config_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(config_env.service_id),
            "input_values": {"meter_number": "M-LIM-3"},
        },
        headers=config_env.customer_headers,
    ).json()
    pay3 = config_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inq3["reference"],
            "idempotency_key": "lim-default-1",
        },
        headers=config_env.customer_headers,
    )
    assert pay3.status_code == 201
    assert pay3.json()["status"] == PaymentStatus.COMPLETED.value


# ------------------------------------------------------------------
# 4. Audit Logging Completeness
# ------------------------------------------------------------------


def test_fee_and_limit_mutations_write_complete_audit_logs(config_env):
    # Fee create (TIERED) -> update -> deactivate
    fee_create = config_env.client.post(
        "/api/v1/fees",
        json={
            "service_id": str(config_env.service_id),
            "fee_type": "TIERED",
            "tiers": [
                {
                    "from_amount": "0.00",
                    "to_amount": "200.00",
                    "fee_amount": "2.00",
                    "percentage_rate": "0.0000",
                }
            ],
            "reason": "  Initial tiered rule  ",
        },
        headers=config_env.admin_headers,
    )
    assert fee_create.status_code == 201
    fee_id = fee_create.json()["id"]

    fee_update = config_env.client.patch(
        f"/api/v1/fees/{fee_id}",
        json={
            "tiers": [
                {
                    "from_amount": "0.00",
                    "to_amount": "200.00",
                    "fee_amount": "3.00",
                    "percentage_rate": "0.0000",
                },
                {
                    "from_amount": "200.01",
                    "to_amount": "1000.00",
                    "fee_amount": "5.00",
                    "percentage_rate": "0.0000",
                },
            ],
            "reason": "Adjust tiers",
        },
        headers=config_env.admin_headers,
    )
    assert fee_update.status_code == 200

    fee_deact = config_env.client.patch(
        f"/api/v1/fees/{fee_id}/deactivate",
        json={"reason": "Retire tiered rule"},
        headers=config_env.admin_headers,
    )
    assert fee_deact.status_code == 200

    # Limit create -> update -> deactivate
    limit_create = config_env.client.post(
        "/api/v1/limits",
        json={
            "scope": "GLOBAL",
            "verification_level": "VERIFIED",
            "min_single_payment": "5.00",
            "single_payment_limit": "10000.00",
            "daily_amount_limit": "30000.00",
            "reason": "  Set verified limit  ",
        },
        headers=config_env.admin_headers,
    )
    assert limit_create.status_code == 201
    limit_id = limit_create.json()["id"]

    limit_update = config_env.client.patch(
        f"/api/v1/limits/{limit_id}",
        json={
            "daily_amount_limit": "35000.00",
            "reason": "Increase verified daily cap",
        },
        headers=config_env.admin_headers,
    )
    assert limit_update.status_code == 200

    limit_deact = config_env.client.patch(
        f"/api/v1/limits/{limit_id}/deactivate",
        json={"reason": "Deactivate verified override"},
        headers=config_env.admin_headers,
    )
    assert limit_deact.status_code == 200

    with config_env.SessionLocal() as db:
        audits = list(
            db.scalars(
                select(AuditLog).order_by(AuditLog.created_at.asc())
            ).all()
        )

    assert len(audits) == 6
    by_action = {record.action: record for record in audits}
    assert set(by_action) == {
        "FEE_RULE_CREATE",
        "FEE_RULE_UPDATE",
        "FEE_RULE_DEACTIVATE",
        "LIMIT_RULE_CREATE",
        "LIMIT_RULE_UPDATE",
        "LIMIT_RULE_DEACTIVATE",
    }

    for record in audits:
        assert record.actor_user_id == config_env.admin_id
        assert record.actor_role == "ADMIN"
        assert record.created_at is not None
        assert record.ip_address is not None
        assert record.amount is None

    # Fee audit assertions (including serialized tiers)
    fc = by_action["FEE_RULE_CREATE"]
    assert fc.entity_type == "FeeRule"
    assert fc.reason == "Initial tiered rule"
    assert fc.before_state == {}
    assert len(fc.after_state["tiers"]) == 1
    assert fc.after_state["tiers"][0]["fee_amount"] == "2.00"

    fu = by_action["FEE_RULE_UPDATE"]
    assert fu.reason == "Adjust tiers"
    assert len(fu.before_state["tiers"]) == 1
    assert fu.before_state["tiers"][0]["fee_amount"] == "2.00"
    assert len(fu.after_state["tiers"]) == 2
    assert fu.after_state["tiers"][1]["fee_amount"] == "5.00"

    fd = by_action["FEE_RULE_DEACTIVATE"]
    assert fd.reason == "Retire tiered rule"
    assert fd.before_state["is_active"] is True
    assert fd.after_state["is_active"] is False

    # Limit audit assertions
    lc = by_action["LIMIT_RULE_CREATE"]
    assert lc.entity_type == "LimitRule"
    assert lc.reason == "Set verified limit"
    assert lc.before_state == {}
    assert lc.after_state["daily_amount_limit"] == "30000.00"

    lu = by_action["LIMIT_RULE_UPDATE"]
    assert lu.reason == "Increase verified daily cap"
    assert lu.before_state["daily_amount_limit"] == "30000.00"
    assert lu.after_state["daily_amount_limit"] == "35000.00"

    ld = by_action["LIMIT_RULE_DEACTIVATE"]
    assert ld.reason == "Deactivate verified override"
    assert ld.before_state["is_active"] is True
    assert ld.after_state["is_active"] is False
