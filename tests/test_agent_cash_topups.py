
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, func, create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.core.security import create_access_token
from app.database.base import Base
from app.database.connection import get_db
from app.main import app
from app.models.audit_log import AuditLog
from app.models.ledger import LedgerDirection, LedgerEntry, LedgerEntryType
from app.models.user import UserAccount, UserRole
from app.models.wallet import Wallet, WalletStatus


@pytest.fixture
def agent_cash_environment():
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

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as client:
        yield client, TestingSessionLocal

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def create_test_user(db, role=UserRole.CUSTOMER, is_blocked=False):
    unique_id = uuid.uuid4().hex

    user = UserAccount(
        full_name="Test User",
        phone_number=f"010{unique_id[:8]}",
        email=f"{unique_id}@example.com",
        national_id=unique_id[:14],
        role=role,
        is_blocked=is_blocked,
    )

    db.add(user)
    db.commit()
    db.refresh(user)

    return user


def create_test_wallet(db, user, status=WalletStatus.ACTIVE):
    wallet = Wallet(
        user_id=user.id,
        currency="EGP",
        status=status,
    )

    db.add(wallet)
    db.commit()
    db.refresh(wallet)

    return wallet


def auth_headers(user):
    token = create_access_token(user.id)
    return {"Authorization": f"Bearer {token}"}


def test_agent_cash_top_up_success(agent_cash_environment):
    client, SessionLocal = agent_cash_environment

    with SessionLocal() as db:
        agent = create_test_user(db, role=UserRole.AGENT)
        customer = create_test_user(db)
        wallet = create_test_wallet(db, customer)

        wallet_id = wallet.id
        agent_id = agent.id
        headers = auth_headers(agent)

    response = client.post(
        f"/api/v1/wallets/{wallet_id}/cash-topups",
        json={
            "amount": "150.00",
            "idempotency_key": "agent-cash-success-001",
        },
        headers=headers,
    )

    assert response.status_code == 201

    data = response.json()

    assert data["status"] == "SUCCEEDED"
    assert data["duplicate"] is False
    assert Decimal(data["amount"]) == Decimal("150.00")
    assert Decimal(data["ledger_balance"]) == Decimal("150.00")
    assert Decimal(data["available_balance"]) == Decimal("150.00")

    with SessionLocal() as db:
        entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.wallet_id == wallet_id,
                LedgerEntry.idempotency_key
                == "agent-cash:agent-cash-success-001",
            )
        ).all()

        assert len(entries) == 1

        entry = entries[0]

        assert entry.entry_type == LedgerEntryType.TOPUP
        assert entry.direction == LedgerDirection.CREDIT
        assert entry.amount == Decimal("150.00")

        audits = db.scalars(
            select(AuditLog).where(
                AuditLog.entity_type == "LedgerEntry",
                AuditLog.entity_id == entry.id,
            )
        ).all()

        assert len(audits) == 1

        audit = audits[0]

        assert audit.action == "WALLET_TOPUP"
        assert audit.actor_user_id == agent_id
        assert audit.actor_role == "AGENT"
        assert audit.amount == Decimal("150.00")
        assert audit.reason
        assert audit.before_state["top_up_method"] == "AGENT_CASH"
        assert audit.after_state["top_up_method"] == "AGENT_CASH"


def test_duplicate_agent_cash_top_up_does_not_credit_twice(
    agent_cash_environment,
):
    client, SessionLocal = agent_cash_environment

    with SessionLocal() as db:
        agent = create_test_user(db, role=UserRole.AGENT)
        customer = create_test_user(db)
        wallet = create_test_wallet(db, customer)

        wallet_id = wallet.id
        headers = auth_headers(agent)

    request_data = {
        "amount": "100.00",
        "idempotency_key": "agent-cash-duplicate-001",
    }

    first = client.post(
        f"/api/v1/wallets/{wallet_id}/cash-topups",
        json=request_data,
        headers=headers,
    )

    second = client.post(
        f"/api/v1/wallets/{wallet_id}/cash-topups",
        json=request_data,
        headers=headers,
    )

    assert first.status_code == 201
    assert second.status_code == 201

    assert first.json()["duplicate"] is False
    assert second.json()["duplicate"] is True

    assert (
        first.json()["ledger_entry_id"]
        == second.json()["ledger_entry_id"]
    )

    assert Decimal(second.json()["ledger_balance"]) == Decimal("100.00")

    with SessionLocal() as db:
        entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.wallet_id == wallet_id,
                LedgerEntry.idempotency_key
                == "agent-cash:agent-cash-duplicate-001",
            )
        ).all()

        assert len(entries) == 1

        audit_count = db.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.entity_type == "LedgerEntry",
                AuditLog.entity_id == entries[0].id,
            )
        )

        assert audit_count == 1


def test_reusing_agent_cash_key_with_different_amount_returns_conflict(
    agent_cash_environment,
):
    client, SessionLocal = agent_cash_environment

    with SessionLocal() as db:
        agent = create_test_user(db, role=UserRole.AGENT)
        customer = create_test_user(db)
        wallet = create_test_wallet(db, customer)

        wallet_id = wallet.id
        headers = auth_headers(agent)

    first = client.post(
        f"/api/v1/wallets/{wallet_id}/cash-topups",
        json={
            "amount": "100.00",
            "idempotency_key": "agent-cash-conflict-001",
        },
        headers=headers,
    )

    second = client.post(
        f"/api/v1/wallets/{wallet_id}/cash-topups",
        json={
            "amount": "200.00",
            "idempotency_key": "agent-cash-conflict-001",
        },
        headers=headers,
    )

    assert first.status_code == 201
    assert second.status_code == 409

    with SessionLocal() as db:
        entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.wallet_id == wallet_id,
                LedgerEntry.idempotency_key
                == "agent-cash:agent-cash-conflict-001",
            )
        ).all()

        assert len(entries) == 1
        assert entries[0].amount == Decimal("100.00")


def test_same_agent_cash_key_cannot_be_used_for_another_wallet(
    agent_cash_environment,
):
    client, SessionLocal = agent_cash_environment

    with SessionLocal() as db:
        agent = create_test_user(db, role=UserRole.AGENT)

        customer_one = create_test_user(db)
        customer_two = create_test_user(db)

        wallet_one = create_test_wallet(db, customer_one)
        wallet_two = create_test_wallet(db, customer_two)

        wallet_one_id = wallet_one.id
        wallet_two_id = wallet_two.id
        headers = auth_headers(agent)

    request_data = {
        "amount": "100.00",
        "idempotency_key": "agent-cash-cross-wallet-001",
    }

    first = client.post(
        f"/api/v1/wallets/{wallet_one_id}/cash-topups",
        json=request_data,
        headers=headers,
    )

    second = client.post(
        f"/api/v1/wallets/{wallet_two_id}/cash-topups",
        json=request_data,
        headers=headers,
    )

    assert first.status_code == 201
    assert second.status_code == 409

    with SessionLocal() as db:
        total_entries = db.scalar(
            select(func.count())
            .select_from(LedgerEntry)
            .where(
                LedgerEntry.idempotency_key
                == "agent-cash:agent-cash-cross-wallet-001",
            )
        )

        assert total_entries == 1


        second_entries = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.wallet_id == wallet_two_id,
                LedgerEntry.idempotency_key
                == "agent-cash:agent-cash-cross-wallet-001",
            )
        ).all()

        assert len(second_entries) == 0


@pytest.mark.parametrize(
    "role",
    [
        UserRole.CUSTOMER,
        UserRole.ADMIN,
        UserRole.SUPPORT,
    ],
)
def test_non_agent_cannot_perform_cash_top_up(
    agent_cash_environment,
    role,
):
    client, SessionLocal = agent_cash_environment

    with SessionLocal() as db:
        user = create_test_user(db, role=role)
        customer = create_test_user(db)
        wallet = create_test_wallet(db, customer)

        wallet_id = wallet.id
        headers = auth_headers(user)

    response = client.post(
        f"/api/v1/wallets/{wallet_id}/cash-topups",
        json={
            "amount": "100.00",
            "idempotency_key": f"non-agent-{role.value}-001",
        },
        headers=headers,
    )

    assert response.status_code == 403

    with SessionLocal() as db:
        entry_count = db.scalar(
            select(func.count())
            .select_from(LedgerEntry)
            .where(LedgerEntry.wallet_id == wallet_id)
        )

        assert entry_count == 0


def test_blocked_customer_cannot_receive_agent_cash_top_up(
    agent_cash_environment,
):
    client, SessionLocal = agent_cash_environment

    with SessionLocal() as db:
        agent = create_test_user(db, role=UserRole.AGENT)
        customer = create_test_user(db, is_blocked=True)
        wallet = create_test_wallet(db, customer)

        wallet_id = wallet.id
        headers = auth_headers(agent)

    response = client.post(
        f"/api/v1/wallets/{wallet_id}/cash-topups",
        json={
            "amount": "100.00",
            "idempotency_key": "agent-cash-blocked-001",
        },
        headers=headers,
    )

    assert response.status_code == 409

    with SessionLocal() as db:
        entry_count = db.scalar(
            select(func.count())
            .select_from(LedgerEntry)
            .where(LedgerEntry.wallet_id == wallet_id)
        )

        assert entry_count == 0

        audit_count = db.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == "WALLET_TOPUP")
        )

        assert audit_count == 0


def test_frozen_wallet_cannot_receive_agent_cash_top_up(
    agent_cash_environment,
):
    client, SessionLocal = agent_cash_environment

    with SessionLocal() as db:
        agent = create_test_user(db, role=UserRole.AGENT)
        customer = create_test_user(db)
        wallet = create_test_wallet(
            db,
            customer,
            status=WalletStatus.FROZEN,
        )

        wallet_id = wallet.id
        headers = auth_headers(agent)

    response = client.post(
        f"/api/v1/wallets/{wallet_id}/cash-topups",
        json={
            "amount": "100.00",
            "idempotency_key": "agent-cash-frozen-001",
        },
        headers=headers,
    )

    assert response.status_code == 409

    with SessionLocal() as db:
        entry_count = db.scalar(
            select(func.count())
            .select_from(LedgerEntry)
            .where(LedgerEntry.wallet_id == wallet_id)
        )

        assert entry_count == 0


def test_zero_amount_agent_cash_top_up_is_rejected(
    agent_cash_environment,
):
    client, SessionLocal = agent_cash_environment

    with SessionLocal() as db:
        agent = create_test_user(db, role=UserRole.AGENT)
        customer = create_test_user(db)
        wallet = create_test_wallet(db, customer)

        wallet_id = wallet.id
        headers = auth_headers(agent)

    response = client.post(
        f"/api/v1/wallets/{wallet_id}/cash-topups",
        json={
            "amount": "0.00",
            "idempotency_key": "agent-cash-zero-001",
        },
        headers=headers,
    )

    assert response.status_code == 422

    with SessionLocal() as db:
        entry_count = db.scalar(
            select(func.count())
            .select_from(LedgerEntry)
            .where(LedgerEntry.wallet_id == wallet_id)
        )

        assert entry_count == 0


def test_missing_wallet_returns_not_found(agent_cash_environment):
    client, SessionLocal = agent_cash_environment

    with SessionLocal() as db:
        agent = create_test_user(db, role=UserRole.AGENT)
        headers = auth_headers(agent)

    response = client.post(
        f"/api/v1/wallets/{uuid.uuid4()}/cash-topups",
        json={
            "amount": "100.00",
            "idempotency_key": "agent-cash-missing-001",
        },
        headers=headers,
    )

    assert response.status_code == 404
