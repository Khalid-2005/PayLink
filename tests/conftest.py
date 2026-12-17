
import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.api.routes.payments import router as payments_router  # noqa: F401
from app.core.security import create_access_token
from app.database.base import Base
from app.database.connection import get_db
from app.integrations.billers.base import (
    BillerInquiryResult,
    BillerPaymentResult,
    BillerStatusResult,
)
from app.integrations.billers.registry import get_biller_gateway
from app.main import app
from app.models.biller import Biller, BillerCategory
from app.models.biller_service import BillerService
from app.models.commission_rule import CommissionRule
from app.models.fee_rule import FeeRule, FeeType
from app.models.ledger import (
    AccountType,
    LedgerDirection,
    LedgerEntry,
    LedgerEntryType,
    ReferenceType,
)
from app.models.service_input_field import InputDataType, ServiceInputField
from app.models.user import UserAccount, UserRole
from app.models.wallet import Wallet, WalletStatus


class FakeAdapter:
    def __init__(self) -> None:
        self.inquiry_calls = []
        self.pay_calls = []
        self.status_calls = []
        self.inquiry_result = BillerInquiryResult(
            bill_amount=Decimal("100.00"),
            biller_reference="BILL-REF-001",
            raw={"status": "OK"},
        )
        self.inquiry_error = None
        self.pay_result = BillerPaymentResult(
            outcome="COMPLETED",
            biller_reference="BILLER-PAY-001",
            raw={"status": "PAID"},
        )
        self.pay_error = None
        self.status_result = BillerStatusResult(outcome="PENDING")
        self.status_error = None

    def inquire(self, request):
        self.inquiry_calls.append(request)
        if self.inquiry_error is not None:
            raise self.inquiry_error
        return self.inquiry_result

    def pay(self, request):
        self.pay_calls.append(request)
        if self.pay_error is not None:
            raise self.pay_error
        return self.pay_result

    def query_status(self, reference):
        self.status_calls.append(reference)
        if self.status_error is not None:
            raise self.status_error
        return self.status_result


class FakeGateway:
    def __init__(self, adapter: FakeAdapter) -> None:
        self.adapter = adapter

    def get_adapter(self, biller):
        return self.adapter


def add_wallet_funds(db, wallet_id, amount=Decimal("500.00")):
    reference_id = uuid.uuid4()
    entry = LedgerEntry(
        entry_group_id=reference_id,
        wallet_id=wallet_id,
        hold_id=None,
        account_type=AccountType.USER_WALLET,
        entry_type=LedgerEntryType.TOPUP,
        direction=LedgerDirection.CREDIT,
        amount=amount,
        running_balance=amount,
        reference_type=ReferenceType.TOPUP,
        reference_id=reference_id,
        idempotency_key=f"payment-test-topup-{uuid.uuid4()}",
    )
    db.add(entry)
    db.commit()


@pytest.fixture
def payment_env(monkeypatch):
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
        customer = UserAccount(
            full_name="Payment Test Customer",
            phone_number=f"010{unique[:8]}",
            email=f"customer-{unique}@example.com",
            national_id=unique[:14],
            role=UserRole.CUSTOMER,
            is_active=True,
            is_blocked=False,
        )
        other_customer = UserAccount(
            full_name="Other Customer",
            phone_number=f"011{unique[:8]}",
            email=f"other-{unique}@example.com",
            national_id=f"9{unique[:13]}",
            role=UserRole.CUSTOMER,
            is_active=True,
            is_blocked=False,
        )
        staff = UserAccount(
            full_name="Support Staff",
            phone_number=f"012{unique[:8]}",
            email=f"staff-{unique}@example.com",
            national_id=f"8{unique[:13]}",
            role=UserRole.SUPPORT,
            is_active=True,
            is_blocked=False,
        )
        agent = UserAccount(
            full_name="Payment Test Agent",
            phone_number=f"015{unique[:8]}",
            email=f"agent-{unique}@example.com",
            national_id=f"7{unique[:13]}",
            role=UserRole.AGENT,
            is_active=True,
            is_blocked=False,
        )
        db.add_all([customer, other_customer, staff, agent])
        db.commit()

        wallet = Wallet(
            user_id=customer.id,
            currency="EGP",
            status=WalletStatus.ACTIVE,
        )
        db.add(wallet)
        db.commit()

        biller = Biller(
            code="ELECTROCO",
            name="ElectroCo Test",
            category=BillerCategory.ELECTRICITY,
            is_active=True,
        )
        db.add(biller)
        db.commit()

        service = BillerService(
            biller_id=biller.id,
            code="ELEC-TEST",
            name="Electricity Test",
            min_amount=Decimal("5.00"),
            max_amount=Decimal("10000.00"),
            is_active=True,
        )
        db.add(service)
        db.commit()

        field = ServiceInputField(
            service_id=service.id,
            field_key="meter_number",
            label="Meter Number",
            data_type=InputDataType.METER,
            is_required=True,
            display_order=1,
        )
        db.add(field)
        db.add(
            FeeRule(
                service_id=service.id,
                fee_type=FeeType.FIXED,
                fixed_amount=Decimal("0.00"),
                effective_from=date(2000, 1, 1),
                effective_to=None,
                is_active=True,
            )
        )
        db.add(
            CommissionRule(
                rate=Decimal("0.4000"),
                effective_from=date(2000, 1, 1),
                effective_to=None,
                is_active=True,
            )
        )
        db.commit()

        customer_id = customer.id
        other_id = other_customer.id
        staff_id = staff.id
        agent_id = agent.id
        wallet_id = wallet.id
        biller_id = biller.id
        service_id = service.id
        field_id = field.id

        customer_token = create_access_token(customer.id)
        other_token = create_access_token(other_customer.id)
        staff_token = create_access_token(staff.id)
        agent_token = create_access_token(agent.id)

    def override_get_db():
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_biller_gateway] = lambda: gateway

    def fund(amount=Decimal("500.00")):
        with TestingSessionLocal() as db:
            add_wallet_funds(db, wallet_id, amount)

    with TestClient(app) as client:
        client.headers.update(
            {"Authorization": f"Bearer {customer_token}"}
        )

        yield SimpleNamespace(
            client=client,
            SessionLocal=TestingSessionLocal,
            adapter=adapter,
            gateway=gateway,
            customer_id=customer_id,
            other_customer_id=other_id,
            staff_id=staff_id,
            agent_id=agent_id,
            wallet_id=wallet_id,
            biller_id=biller_id,
            service_id=service_id,
            field_id=field_id,
            customer_headers={
                "Authorization": f"Bearer {customer_token}"
            },
            other_headers={
                "Authorization": f"Bearer {other_token}"
            },
            staff_headers={
                "Authorization": f"Bearer {staff_token}"
            },
            agent_headers={
                "Authorization": f"Bearer {agent_token}"
            },
            fund=fund,
        )

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()
