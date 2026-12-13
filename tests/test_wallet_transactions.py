
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.core.security import create_access_token
from app.database.base import Base
from app.database.connection import get_db
from app.main import app
from app.models.ledger import (
    AccountType,
    LedgerDirection,
    LedgerEntry,
    LedgerEntryType,
    ReferenceType,
)
from app.models.user import UserAccount
from app.models.wallet import Wallet, WalletStatus


@pytest.fixture
def transaction_environment():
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

    unique_id = uuid.uuid4().hex[:8]

    user = UserAccount(
        full_name="Transaction Test",
        phone_number=f"010{unique_id[:8]}",
        email=f"transactions-{unique_id}@example.com",
        national_id=f"223{unique_id}789012",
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
    access_token = create_access_token(user.id)
    headers = {"Authorization": f"Bearer {access_token}"}

    db.close()

    def override_get_db():
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db

    try:
        with TestClient(app) as client:
            yield client, wallet_id, TestingSessionLocal, headers
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def add_test_transactions(db, wallet_id, count=5):
    now = datetime.now(timezone.utc)

    for index in range(count):
        reference_id = uuid.uuid4()

        db.add(
            LedgerEntry(
                entry_group_id=reference_id,
                wallet_id=wallet_id,
                hold_id=None,
                account_type=AccountType.USER_WALLET,
                entry_type=LedgerEntryType.TOPUP,
                direction=LedgerDirection.CREDIT,
                amount=Decimal("10.00"),
                running_balance=Decimal((index + 1) * 10),
                reference_type=ReferenceType.TOPUP,
                reference_id=reference_id,
                idempotency_key=f"history-test-{index}",
                created_at=now + timedelta(seconds=index),
            )
        )

    db.commit()


def test_transaction_history_returns_all_transactions(
    transaction_environment,
):
    client, wallet_id, TestingSessionLocal, headers = transaction_environment

    with TestingSessionLocal() as db:
        add_test_transactions(db, wallet_id)

    response = client.get(
        f"/api/v1/wallets/{wallet_id}/transactions",
        headers=headers,
    )

    assert response.status_code == 200

    data = response.json()

    assert data["wallet_id"] == str(wallet_id)
    assert data["total"] == 5
    assert data["page"] == 1
    assert data["page_size"] == 20
    assert len(data["transactions"]) == 5


def test_transaction_history_is_newest_first(
    transaction_environment,
):
    client, wallet_id, TestingSessionLocal, headers = transaction_environment

    with TestingSessionLocal() as db:
        add_test_transactions(db, wallet_id)

    response = client.get(
        f"/api/v1/wallets/{wallet_id}/transactions",
        headers=headers,
    )

    transactions = response.json()["transactions"]

    amounts = [
        Decimal(item["running_balance"])
        for item in transactions
    ]

    assert amounts == [
        Decimal("50.00"),
        Decimal("40.00"),
        Decimal("30.00"),
        Decimal("20.00"),
        Decimal("10.00"),
    ]


def test_transaction_history_pagination(
    transaction_environment,
):
    client, wallet_id, TestingSessionLocal, headers = transaction_environment

    with TestingSessionLocal() as db:
        add_test_transactions(db, wallet_id)

    first_page = client.get(
        f"/api/v1/wallets/{wallet_id}/transactions",
        params={"page": 1, "page_size": 2},
        headers=headers,
    )

    second_page = client.get(
        f"/api/v1/wallets/{wallet_id}/transactions",
        params={"page": 2, "page_size": 2},
        headers=headers,
    )

    assert first_page.status_code == 200
    assert second_page.status_code == 200

    first_data = first_page.json()
    second_data = second_page.json()

    assert first_data["total"] == 5
    assert len(first_data["transactions"]) == 2
    assert len(second_data["transactions"]) == 2

    first_ids = {
        item["id"] for item in first_data["transactions"]
    }
    second_ids = {
        item["id"] for item in second_data["transactions"]
    }

    assert first_ids.isdisjoint(second_ids)


def test_transaction_history_rejects_invalid_pagination(
    transaction_environment,
):
    client, wallet_id, _, headers = transaction_environment

    response = client.get(
        f"/api/v1/wallets/{wallet_id}/transactions",
        params={"page": 0, "page_size": 20},
        headers=headers,
    )

    assert response.status_code == 422


def test_transaction_history_for_missing_wallet(
    transaction_environment,
):
    client, _, _, headers = transaction_environment

    response = client.get(
        f"/api/v1/wallets/{uuid.uuid4()}/transactions",
        headers=headers,
    )

    assert response.status_code == 404


def test_database_rejects_non_positive_ledger_amount(
    transaction_environment,
):
    _, wallet_id, TestingSessionLocal, _ = transaction_environment

    with TestingSessionLocal() as db:
        reference_id = uuid.uuid4()

        entry = LedgerEntry(
            entry_group_id=reference_id,
            wallet_id=wallet_id,
            hold_id=None,
            account_type=AccountType.USER_WALLET,
            entry_type=LedgerEntryType.TOPUP,
            direction=LedgerDirection.CREDIT,
            amount=Decimal("-10.00"),
            running_balance=Decimal("0.00"),
            reference_type=ReferenceType.TOPUP,
            reference_id=reference_id,
            idempotency_key="invalid-negative-ledger-entry",
        )

        db.add(entry)

        with pytest.raises(IntegrityError):
            db.commit()

        db.rollback()

        entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.idempotency_key
                == "invalid-negative-ledger-entry"
            )
        ).all()

        assert len(entries) == 0
