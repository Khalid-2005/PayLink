
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.core.security import create_access_token
from app.database.base import Base
from app.database.connection import get_db
from app.main import app
from app.models.audit_log import AuditLog
from app.models.biller import Biller, BillerCategory
from app.models.biller_service import BillerService
from app.models.ledger import (
    AccountType,
    LedgerDirection,
    LedgerEntry,
    LedgerEntryType,
    ReferenceType,
)
from app.models.payment import Payment, PaymentStatus
from app.models.user import UserAccount
from app.models.wallet import Wallet, WalletStatus
from app.models.wallet_hold import HoldStatus, WalletHold


@pytest.fixture
def hold_test_environment():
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

    db = TestingSessionLocal()

    unique_id = uuid.uuid4().hex

    user = UserAccount(
        full_name="Hold Test Customer",
        phone_number=f"010{unique_id[:8]}",
        email=f"{unique_id}@example.com",
        national_id=unique_id[:14],
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    wallet = Wallet(
        user_id=user.id,
        currency="EGP",
        status=WalletStatus.ACTIVE,
    )
    db.add(wallet)
    db.commit()
    db.refresh(wallet)

    biller = Biller(
        code=f"HOLD_TEST_BILLER_{unique_id}",
        name="Hold Test Biller",
        category=BillerCategory.ELECTRICITY,
        is_active=True,
    )
    db.add(biller)
    db.commit()
    db.refresh(biller)

    service = BillerService(
        biller_id=biller.id,
        code=f"HOLD_TEST_SERVICE_{unique_id}",
        name="Hold Test Service",
        min_amount=Decimal("1.00"),
        max_amount=Decimal("1000.00"),
        is_active=True,
    )
    db.add(service)
    db.commit()
    db.refresh(service)

    payment = Payment(
        reference=f"HOLD-TEST-PAYMENT-{unique_id}",
        idempotency_key=f"hold-test-payment-key-{unique_id}",
        wallet_id=wallet.id,
        customer_id=user.id,
        service_id=service.id,
        amount=Decimal("70.00"),
        fee_amount=Decimal("5.00"),
        commission_amount=Decimal("2.00"),
        total_amount=Decimal("75.00"),
    )
    db.add(payment)
    db.commit()
    db.refresh(payment)

    wallet_id = wallet.id
    payment_id = payment.id
    token = create_access_token(user.id)
    headers = {"Authorization": f"Bearer {token}"}

    db.close()

    def override_get_db():
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as client:
        yield client, wallet_id, payment_id, TestingSessionLocal, headers

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def add_wallet_funds(db, wallet_id, amount=Decimal("100.00")):
    wallet = db.get(Wallet, wallet_id)

    if wallet is None:
        raise LookupError("Wallet not found.")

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
        idempotency_key=f"hold-test-topup-{uuid.uuid4()}",
    )

    db.add(entry)
    db.flush()

    audit = AuditLog(
        actor_user_id=wallet.user_id,
        actor_role="CUSTOMER",
        action="WALLET_TOPUP",
        entity_type="LedgerEntry",
        entity_id=entry.id,
        amount=amount,
        reason="Test setup: wallet funds added.",
        ip_address=None,
        before_state={
            "wallet_id": str(wallet_id),
            "ledger_balance": "0.00",
        },
        after_state={
            "wallet_id": str(wallet_id),
            "ledger_balance": str(amount),
            "amount": str(amount),
        },
    )

    db.add(audit)
    db.commit()


def assert_wallet_audit_reconciliation(db, wallet_id):
    """Every wallet ledger entry must have exactly one audit record."""

    entries = db.scalars(
        select(LedgerEntry).where(
            LedgerEntry.wallet_id == wallet_id,
        )
    ).all()

    for entry in entries:
        audits = db.scalars(
            select(AuditLog).where(
                AuditLog.entity_type == "LedgerEntry",
                AuditLog.entity_id == entry.id,
            )
        ).all()

        assert len(audits) == 1, (
            f"Ledger entry {entry.id} has {len(audits)} audit records; "
            "expected exactly one."
        )

        audit = audits[0]

        assert audit.actor_user_id is not None
        assert audit.actor_role
        assert audit.action
        assert audit.amount == entry.amount
        assert audit.reason
        assert audit.before_state is not None
        assert audit.after_state is not None

    return len(entries)


def assert_audit_for_entry(db, entry, expected_action):
    audits = db.scalars(
        select(AuditLog).where(
            AuditLog.entity_type == "LedgerEntry",
            AuditLog.entity_id == entry.id,
        )
    ).all()

    assert len(audits) == 1

    audit = audits[0]

    assert audit.action == expected_action
    assert audit.actor_user_id is not None
    assert audit.actor_role == "CUSTOMER"
    assert audit.amount == entry.amount
    assert audit.reason
    assert audit.before_state is not None
    assert audit.after_state is not None

    return audit


def create_hold(client, wallet_id, payment_id, headers):
    return client.post(
        f"/api/v1/wallets/{wallet_id}/holds",
        json={"payment_id": str(payment_id)},
        headers=headers,
    )


def test_create_hold_reserves_available_funds(hold_test_environment):
    client, wallet_id, payment_id, SessionLocal, headers = hold_test_environment

    with SessionLocal() as db:
        add_wallet_funds(db, wallet_id)

    response = create_hold(client, wallet_id, payment_id, headers)

    assert response.status_code == 201

    data = response.json()

    assert data["status"] == HoldStatus.ACTIVE.value
    assert data["payment_status"] == PaymentStatus.FUNDS_HELD.value
    assert data["duplicate"] is False
    assert Decimal(data["amount"]) == Decimal("75.00")
    assert Decimal(data["ledger_balance"]) == Decimal("100.00")
    assert Decimal(data["held_balance"]) == Decimal("75.00")
    assert Decimal(data["available_balance"]) == Decimal("25.00")

    with SessionLocal() as db:
        hold = db.scalar(
            select(WalletHold).where(
                WalletHold.payment_id == payment_id
            )
        )
        payment = db.get(Payment, payment_id)

        entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.hold_id == hold.id
            )
        ).all()

        assert hold.status == HoldStatus.ACTIVE
        assert payment.status == PaymentStatus.FUNDS_HELD
        assert len(entries) == 1
        assert entries[0].entry_type == LedgerEntryType.HOLD
        assert entries[0].direction == LedgerDirection.DEBIT
        assert entries[0].amount == Decimal("75.00")

        assert_audit_for_entry(db, entries[0], "WALLET_HOLD")
        assert_wallet_audit_reconciliation(db, wallet_id)


def test_duplicate_hold_creation_does_not_create_another_hold(
    hold_test_environment,
):
    client, wallet_id, payment_id, SessionLocal, headers = hold_test_environment

    with SessionLocal() as db:
        add_wallet_funds(db, wallet_id)

    first = create_hold(client, wallet_id, payment_id, headers)
    second = create_hold(client, wallet_id, payment_id, headers)

    assert first.status_code == 201
    assert second.status_code == 201

    first_data = first.json()
    second_data = second.json()

    assert first_data["duplicate"] is False
    assert second_data["duplicate"] is True
    assert first_data["hold_id"] == second_data["hold_id"]
    assert first_data["ledger_entry_id"] == second_data["ledger_entry_id"]

    with SessionLocal() as db:
        holds = db.scalars(
            select(WalletHold).where(
                WalletHold.payment_id == payment_id
            )
        ).all()

        entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.idempotency_key
                == f"wallet-hold:{payment_id}:create"
            )
        ).all()

        assert len(holds) == 1
        assert len(entries) == 1

        assert_audit_for_entry(db, entries[0], "WALLET_HOLD")
        assert_wallet_audit_reconciliation(db, wallet_id)


def test_hold_rejects_insufficient_available_funds(
    hold_test_environment,
):
    client, wallet_id, payment_id, SessionLocal, headers = hold_test_environment

    with SessionLocal() as db:
        add_wallet_funds(db, wallet_id, Decimal("50.00"))

    response = create_hold(client, wallet_id, payment_id, headers)

    assert response.status_code == 409

    with SessionLocal() as db:
        hold = db.scalar(
            select(WalletHold).where(
                WalletHold.payment_id == payment_id
            )
        )
        payment = db.get(Payment, payment_id)

        hold_entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.entry_type == LedgerEntryType.HOLD
            )
        ).all()

        assert hold is None
        assert payment.status == PaymentStatus.INITIATED
        assert len(hold_entries) == 0

        assert_wallet_audit_reconciliation(db, wallet_id)


def test_frozen_wallet_cannot_create_hold(hold_test_environment):
    client, wallet_id, payment_id, SessionLocal, headers = hold_test_environment

    with SessionLocal() as db:
        add_wallet_funds(db, wallet_id)
        wallet = db.get(Wallet, wallet_id)
        wallet.status = WalletStatus.FROZEN
        db.commit()

    response = create_hold(client, wallet_id, payment_id, headers)

    assert response.status_code == 409

    with SessionLocal() as db:
        hold = db.scalar(
            select(WalletHold).where(
                WalletHold.payment_id == payment_id
            )
        )
        assert hold is None
        assert_wallet_audit_reconciliation(db, wallet_id)


def test_capture_hold_charges_wallet_and_completes_payment(
    hold_test_environment,
):
    client, wallet_id, payment_id, SessionLocal, headers = hold_test_environment

    with SessionLocal() as db:
        add_wallet_funds(db, wallet_id)

    create_response = create_hold(client, wallet_id, payment_id, headers)
    hold_id = create_response.json()["hold_id"]

    response = client.post(
        f"/api/v1/wallets/{wallet_id}/holds/{hold_id}/capture",
        headers=headers,
    )

    assert response.status_code == 200

    data = response.json()

    assert data["status"] == HoldStatus.CAPTURED.value
    assert data["payment_status"] == PaymentStatus.COMPLETED.value
    assert data["duplicate"] is False
    assert Decimal(data["ledger_balance"]) == Decimal("25.00")
    assert Decimal(data["held_balance"]) == Decimal("0.00")
    assert Decimal(data["available_balance"]) == Decimal("25.00")

    with SessionLocal() as db:
        hold = db.get(WalletHold, uuid.UUID(hold_id))
        payment = db.get(Payment, payment_id)

        charge_entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.hold_id == hold.id,
                LedgerEntry.entry_type == LedgerEntryType.CHARGE,
            )
        ).all()

        assert hold.status == HoldStatus.CAPTURED
        assert payment.status == PaymentStatus.COMPLETED
        assert len(charge_entries) == 1
        assert charge_entries[0].direction == LedgerDirection.DEBIT
        assert charge_entries[0].amount == Decimal("75.00")

        assert_audit_for_entry(
            db,
            charge_entries[0],
            "WALLET_HOLD_CAPTURE",
        )
        assert_wallet_audit_reconciliation(db, wallet_id)


def test_duplicate_capture_does_not_charge_twice(
    hold_test_environment,
):
    client, wallet_id, payment_id, SessionLocal, headers = hold_test_environment

    with SessionLocal() as db:
        add_wallet_funds(db, wallet_id)

    create_response = create_hold(client, wallet_id, payment_id, headers)
    hold_id = create_response.json()["hold_id"]
    capture_url = (
        f"/api/v1/wallets/{wallet_id}/holds/{hold_id}/capture"
    )

    first = client.post(capture_url, headers=headers)
    second = client.post(capture_url, headers=headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["duplicate"] is False
    assert second.json()["duplicate"] is True
    assert first.json()["ledger_entry_id"] == second.json()["ledger_entry_id"]

    with SessionLocal() as db:
        charges = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.hold_id == uuid.UUID(hold_id),
                LedgerEntry.entry_type == LedgerEntryType.CHARGE,
            )
        ).all()

        assert len(charges) == 1

        assert_audit_for_entry(
            db,
            charges[0],
            "WALLET_HOLD_CAPTURE",
        )
        assert_wallet_audit_reconciliation(db, wallet_id)


def test_release_hold_restores_available_funds(
    hold_test_environment,
):
    client, wallet_id, payment_id, SessionLocal, headers = hold_test_environment

    with SessionLocal() as db:
        add_wallet_funds(db, wallet_id)

    create_response = create_hold(client, wallet_id, payment_id, headers)
    hold_id = create_response.json()["hold_id"]

    response = client.post(
        f"/api/v1/wallets/{wallet_id}/holds/{hold_id}/release",
        headers=headers,
    )

    assert response.status_code == 200

    data = response.json()

    assert data["status"] == HoldStatus.RELEASED.value
    assert data["payment_status"] == PaymentStatus.FAILED.value
    assert data["duplicate"] is False
    assert Decimal(data["ledger_balance"]) == Decimal("100.00")
    assert Decimal(data["held_balance"]) == Decimal("0.00")
    assert Decimal(data["available_balance"]) == Decimal("100.00")

    with SessionLocal() as db:
        hold = db.get(WalletHold, uuid.UUID(hold_id))
        payment = db.get(Payment, payment_id)

        release_entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.hold_id == hold.id,
                LedgerEntry.entry_type == LedgerEntryType.HOLD_RELEASE,
            )
        ).all()

        assert hold.status == HoldStatus.RELEASED
        assert hold.released_at is not None
        assert payment.status == PaymentStatus.FAILED
        assert len(release_entries) == 1
        assert release_entries[0].direction == LedgerDirection.CREDIT
        assert release_entries[0].amount == Decimal("75.00")

        assert_audit_for_entry(
            db,
            release_entries[0],
            "WALLET_HOLD_RELEASE",
        )
        assert_wallet_audit_reconciliation(db, wallet_id)


def test_duplicate_release_does_not_create_another_entry(
    hold_test_environment,
):
    client, wallet_id, payment_id, SessionLocal, headers = hold_test_environment

    with SessionLocal() as db:
        add_wallet_funds(db, wallet_id)

    create_response = create_hold(client, wallet_id, payment_id, headers)
    hold_id = create_response.json()["hold_id"]
    release_url = (
        f"/api/v1/wallets/{wallet_id}/holds/{hold_id}/release"
    )

    first = client.post(release_url, headers=headers)
    second = client.post(release_url, headers=headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["duplicate"] is False
    assert second.json()["duplicate"] is True
    assert first.json()["ledger_entry_id"] == second.json()["ledger_entry_id"]

    with SessionLocal() as db:
        releases = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.hold_id == uuid.UUID(hold_id),
                LedgerEntry.entry_type == LedgerEntryType.HOLD_RELEASE,
            )
        ).all()

        assert len(releases) == 1

        assert_audit_for_entry(
            db,
            releases[0],
            "WALLET_HOLD_RELEASE",
        )
        assert_wallet_audit_reconciliation(db, wallet_id)


def test_cannot_release_a_captured_hold(hold_test_environment):
    client, wallet_id, payment_id, SessionLocal, headers = hold_test_environment

    with SessionLocal() as db:
        add_wallet_funds(db, wallet_id)

    create_response = create_hold(client, wallet_id, payment_id, headers)
    hold_id = create_response.json()["hold_id"]

    capture_response = client.post(
        f"/api/v1/wallets/{wallet_id}/holds/{hold_id}/capture",
        headers=headers,
    )
    release_response = client.post(
        f"/api/v1/wallets/{wallet_id}/holds/{hold_id}/release",
        headers=headers,
    )

    assert capture_response.status_code == 200
    assert release_response.status_code == 409

    with SessionLocal() as db:
        assert_wallet_audit_reconciliation(db, wallet_id)


def test_cannot_capture_a_released_hold(hold_test_environment):
    client, wallet_id, payment_id, SessionLocal, headers = hold_test_environment

    with SessionLocal() as db:
        add_wallet_funds(db, wallet_id)

    create_response = create_hold(client, wallet_id, payment_id, headers)
    hold_id = create_response.json()["hold_id"]

    release_response = client.post(
        f"/api/v1/wallets/{wallet_id}/holds/{hold_id}/release",
        headers=headers,
    )
    capture_response = client.post(
        f"/api/v1/wallets/{wallet_id}/holds/{hold_id}/capture",
        headers=headers,
    )

    assert release_response.status_code == 200
    assert capture_response.status_code == 409

    with SessionLocal() as db:
        assert_wallet_audit_reconciliation(db, wallet_id)
