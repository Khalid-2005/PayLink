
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
from app.models.ledger import LedgerEntry
from app.models.user import UserAccount
from app.models.wallet import Wallet, WalletStatus


@pytest.fixture
def wallet_test_environment():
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
        full_name="Test Customer",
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

    wallet_id = wallet.id
    token = create_access_token(user.id)
    db.close()

    def override_get_db():
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as client:
        yield (
            client,
            wallet_id,
            TestingSessionLocal,
            {"Authorization": f"Bearer {token}"},
        )

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def assert_ledger_entry_has_one_audit_record(db, entry):
    audit_entries = db.scalars(
        select(AuditLog).where(
            AuditLog.entity_type == "LedgerEntry",
            AuditLog.entity_id == entry.id,
        )
    ).all()

    assert len(audit_entries) == 1

    audit = audit_entries[0]

    assert audit.action == "WALLET_TOPUP"
    assert audit.actor_user_id is not None
    assert audit.actor_role == "CUSTOMER"
    assert audit.amount == entry.amount
    assert audit.reason
    assert audit.before_state
    assert audit.after_state

    return audit


def test_successful_card_top_up(wallet_test_environment):
    client, wallet_id, TestingSessionLocal, headers = wallet_test_environment

    response = client.post(
        f"/api/v1/wallets/{wallet_id}/topups",
        json={
            "amount": "100.00",
            "idempotency_key": "topup-success-001",
        },
        headers=headers,
    )

    assert response.status_code == 201

    data = response.json()

    assert data["status"] == "SUCCEEDED"
    assert data["duplicate"] is False
    assert Decimal(data["amount"]) == Decimal("100.00")
    assert Decimal(data["ledger_balance"]) == Decimal("100.00")
    assert Decimal(data["available_balance"]) == Decimal("100.00")

    with TestingSessionLocal() as db:
        entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.wallet_id == wallet_id,
                LedgerEntry.idempotency_key == "topup-success-001",
            )
        ).all()

        assert len(entries) == 1

        audit = assert_ledger_entry_has_one_audit_record(
            db,
            entries[0],
        )

        assert audit.amount == Decimal("100.00")


def test_duplicate_top_up_does_not_credit_twice(wallet_test_environment):
    client, wallet_id, TestingSessionLocal, headers = wallet_test_environment

    request_data = {
        "amount": "100.00",
        "idempotency_key": "topup-duplicate-001",
    }

    first_response = client.post(
        f"/api/v1/wallets/{wallet_id}/topups",
        json=request_data,
        headers=headers,
    )

    second_response = client.post(
        f"/api/v1/wallets/{wallet_id}/topups",
        json=request_data,
        headers=headers,
    )

    assert first_response.status_code == 201
    assert second_response.status_code == 201

    first_data = first_response.json()
    second_data = second_response.json()

    assert first_data["duplicate"] is False
    assert second_data["duplicate"] is True

    assert first_data["ledger_entry_id"] == second_data["ledger_entry_id"]
    assert Decimal(second_data["ledger_balance"]) == Decimal("100.00")

    with TestingSessionLocal() as db:
        entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.wallet_id == wallet_id,
                LedgerEntry.idempotency_key == "topup-duplicate-001",
            )
        ).all()

        assert len(entries) == 1

        audit = assert_ledger_entry_has_one_audit_record(
            db,
            entries[0],
        )

        audits = db.scalars(
            select(AuditLog).where(
                AuditLog.entity_type == "LedgerEntry",
                AuditLog.entity_id == entries[0].id,
            )
        ).all()

        assert len(audits) == 1
        assert audit.action == "WALLET_TOPUP"


def test_reusing_idempotency_key_with_different_amount_returns_conflict(
    wallet_test_environment,
):
    client, wallet_id, _, headers = wallet_test_environment

    first_response = client.post(
        f"/api/v1/wallets/{wallet_id}/topups",
        json={
            "amount": "100.00",
            "idempotency_key": "topup-conflict-001",
        },
        headers=headers,
    )

    second_response = client.post(
        f"/api/v1/wallets/{wallet_id}/topups",
        json={
            "amount": "200.00",
            "idempotency_key": "topup-conflict-001",
        },
        headers=headers,
    )

    assert first_response.status_code == 201
    assert second_response.status_code == 409


def test_zero_amount_is_rejected(wallet_test_environment):
    client, wallet_id, _, headers = wallet_test_environment

    response = client.post(
        f"/api/v1/wallets/{wallet_id}/topups",
        json={
            "amount": "0.00",
            "idempotency_key": "topup-zero-001",
        },
        headers=headers,
    )

    assert response.status_code == 422


def test_frozen_wallet_cannot_receive_top_up(wallet_test_environment):
    client, wallet_id, TestingSessionLocal, headers = wallet_test_environment

    with TestingSessionLocal() as db:
        wallet = db.get(Wallet, wallet_id)
        wallet.status = WalletStatus.FROZEN
        db.commit()

    response = client.post(
        f"/api/v1/wallets/{wallet_id}/topups",
        json={
            "amount": "100.00",
            "idempotency_key": "topup-frozen-001",
        },
        headers=headers,
    )

    assert response.status_code == 409

    with TestingSessionLocal() as db:
        entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.wallet_id == wallet_id,
                LedgerEntry.idempotency_key == "topup-frozen-001",
            )
        ).all()

        assert len(entries) == 0

        audits = db.scalars(
            select(AuditLog).where(
                AuditLog.action == "WALLET_TOPUP",
            )
        ).all()

        assert len(audits) == 0


def test_failed_card_payment_does_not_credit_wallet(
    wallet_test_environment,
    monkeypatch,
):
    from app.services import wallet_service

    client, wallet_id, TestingSessionLocal, headers = wallet_test_environment

    monkeypatch.setattr(
        wallet_service,
        "simulate_card_payment",
        lambda amount: False,
    )

    response = client.post(
        f"/api/v1/wallets/{wallet_id}/topups",
        json={
            "amount": "100.00",
            "idempotency_key": "topup-failed-001",
        },
        headers=headers,
    )

    assert response.status_code == 502

    with TestingSessionLocal() as db:
        entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.wallet_id == wallet_id,
                LedgerEntry.idempotency_key == "topup-failed-001",
            )
        ).all()

        assert len(entries) == 0

        audits = db.scalars(
            select(AuditLog).where(
                AuditLog.action == "WALLET_TOPUP",
            )
        ).all()

        assert len(audits) == 0
