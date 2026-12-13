
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.core.security import create_access_token
from app.database.base import Base
from app.database.connection import get_db
from app.main import app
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
from app.models.user import UserAccount, UserRole
from app.models.wallet import Wallet
from app.models.wallet_hold import HoldStatus, WalletHold
from app.services.wallet_service import (
    WalletUnavailableError,
    create_wallet_hold,
)


@pytest.fixture
def test_environment():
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


def create_test_user(
    db,
    is_blocked=False,
    role=UserRole.CUSTOMER,
):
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


def auth_headers(user):
    token = create_access_token(user.id)
    return {"Authorization": f"Bearer {token}"}


def create_test_wallet(db, user):
    wallet = Wallet(
        user_id=user.id,
        currency="EGP",
    )

    db.add(wallet)
    db.commit()
    db.refresh(wallet)

    return wallet


def create_test_payment(db, user, wallet, amount=Decimal("100.00")):
    unique_id = uuid.uuid4().hex

    biller = Biller(
        code=f"TEST_BILLER_{unique_id}",
        name="Test Biller",
        category=BillerCategory.ELECTRICITY,
    )

    db.add(biller)
    db.flush()

    service = BillerService(
        biller_id=biller.id,
        code=f"TEST_SERVICE_{unique_id}",
        name="Test Service",
        min_amount=Decimal("1.00"),
        max_amount=Decimal("10000.00"),
    )

    db.add(service)
    db.flush()

    payment = Payment(
        reference=f"TEST-{unique_id}",
        idempotency_key=f"PAY-{unique_id}",
        wallet_id=wallet.id,
        customer_id=user.id,
        service_id=service.id,
        amount=amount,
        fee_amount=Decimal("0.00"),
        commission_amount=Decimal("0.00"),
        total_amount=amount,
        status=PaymentStatus.INITIATED,
    )

    db.add(payment)
    db.commit()
    db.refresh(payment)

    return payment


def add_wallet_funds(db, wallet, amount=Decimal("500.00")):
    db.add(
        LedgerEntry(
            entry_group_id=uuid.uuid4(),
            wallet_id=wallet.id,
            account_type=AccountType.USER_WALLET,
            entry_type=LedgerEntryType.TOPUP,
            direction=LedgerDirection.CREDIT,
            amount=amount,
            running_balance=amount,
            reference_type=ReferenceType.TOPUP,
            reference_id=uuid.uuid4(),
            idempotency_key=f"test-topup-{uuid.uuid4()}",
        )
    )
    db.commit()


def test_create_wallet(test_environment):
    client, SessionLocal = test_environment

    with SessionLocal() as db:
        user = create_test_user(db)
        user_id = str(user.id)
        headers = auth_headers(user)

    response = client.post(
        "/api/v1/wallets",
        json={},
        headers=headers,
    )

    assert response.status_code == 201

    data = response.json()

    assert data["user_id"] == user_id
    assert data["currency"] == "EGP"
    assert data["available_balance"] == "0.00"
    assert data["held_balance"] == "0.00"
    assert data["status"] == "ACTIVE"


def test_wallet_creation_is_idempotent(test_environment):
    client, SessionLocal = test_environment

    with SessionLocal() as db:
        user = create_test_user(db)
        headers = auth_headers(user)

    first = client.post(
        "/api/v1/wallets",
        json={},
        headers=headers,
    )

    second = client.post(
        "/api/v1/wallets",
        json={},
        headers=headers,
    )

    assert first.status_code == 201
    assert second.status_code == 201

    assert first.json()["id"] == second.json()["id"]


def test_customer_cannot_create_wallet_for_another_user(test_environment):
    client, SessionLocal = test_environment

    with SessionLocal() as db:
        customer = create_test_user(db)
        another_customer = create_test_user(db)
        another_user_id = str(another_customer.id)
        headers = auth_headers(customer)

    response = client.post(
        "/api/v1/wallets",
        json={"user_id": another_user_id},
        headers=headers,
    )

    assert response.status_code == 403


def test_staff_can_create_wallet_for_customer(test_environment):
    client, SessionLocal = test_environment

    with SessionLocal() as db:
        admin = create_test_user(db, role=UserRole.ADMIN)
        customer = create_test_user(db)
        customer_id = str(customer.id)
        headers = auth_headers(admin)

    response = client.post(
        "/api/v1/wallets",
        json={"user_id": customer_id},
        headers=headers,
    )

    assert response.status_code == 201
    assert response.json()["user_id"] == customer_id


def test_create_wallet_for_missing_user(test_environment):
    client, SessionLocal = test_environment

    with SessionLocal() as db:
        admin = create_test_user(db, role=UserRole.ADMIN)
        headers = auth_headers(admin)

    response = client.post(
        "/api/v1/wallets",
        json={"user_id": str(uuid.uuid4())},
        headers=headers,
    )

    assert response.status_code == 404


def test_calculate_wallet_balance_from_ledger_and_holds(
    test_environment,
):
    client, SessionLocal = test_environment

    with SessionLocal() as db:
        user = create_test_user(db)

        wallet = Wallet(
            user_id=user.id,
            currency="EGP",
        )

        db.add(wallet)
        db.commit()
        db.refresh(wallet)

        db.add(
            LedgerEntry(
                entry_group_id=uuid.uuid4(),
                wallet_id=wallet.id,
                account_type=AccountType.USER_WALLET,
                entry_type=LedgerEntryType.TOPUP,
                direction=LedgerDirection.CREDIT,
                amount=Decimal("1000.00"),
                running_balance=Decimal("1000.00"),
                reference_type=ReferenceType.TOPUP,
                reference_id=uuid.uuid4(),
                idempotency_key="test-topup-001",
            )
        )

        db.add(
            LedgerEntry(
                entry_group_id=uuid.uuid4(),
                wallet_id=wallet.id,
                account_type=AccountType.USER_WALLET,
                entry_type=LedgerEntryType.CHARGE,
                direction=LedgerDirection.DEBIT,
                amount=Decimal("100.00"),
                running_balance=Decimal("900.00"),
                reference_type=ReferenceType.PAYMENT,
                reference_id=uuid.uuid4(),
                idempotency_key="test-charge-001",
            )
        )

        db.add(
            WalletHold(
                wallet_id=wallet.id,
                payment_id=uuid.uuid4(),
                amount=Decimal("250.00"),
                status=HoldStatus.ACTIVE,
            )
        )

        db.commit()

        wallet_id = str(wallet.id)
        headers = auth_headers(user)

    response = client.get(
        f"/api/v1/wallets/{wallet_id}/balance",
        headers=headers,
    )

    assert response.status_code == 200

    data = response.json()

    assert data["ledger_balance"] == "900.00"
    assert data["held_balance"] == "250.00"
    assert data["available_balance"] == "650.00"


def test_customer_cannot_read_another_wallet(test_environment):
    client, SessionLocal = test_environment

    with SessionLocal() as db:
        owner = create_test_user(db)
        another_customer = create_test_user(db)
        wallet = create_test_wallet(db, owner)
        wallet_id = str(wallet.id)
        headers = auth_headers(another_customer)

    response = client.get(
        f"/api/v1/wallets/{wallet_id}/balance",
        headers=headers,
    )

    assert response.status_code == 403


def test_missing_wallet_balance(test_environment):
    client, SessionLocal = test_environment

    with SessionLocal() as db:
        user = create_test_user(db)
        headers = auth_headers(user)

    response = client.get(
        f"/api/v1/wallets/{uuid.uuid4()}/balance",
        headers=headers,
    )

    assert response.status_code == 404


# Blocked customer tests


def test_blocked_customer_cannot_create_wallet(test_environment):
    client, SessionLocal = test_environment

    with SessionLocal() as db:
        user = create_test_user(db, is_blocked=True)
        user_id = user.id
        headers = auth_headers(user)

    response = client.post(
        "/api/v1/wallets",
        json={},
        headers=headers,
    )

    assert response.status_code == 401

    with SessionLocal() as db:
        wallet_count = db.scalar(
            select(func.count())
            .select_from(Wallet)
            .where(Wallet.user_id == user_id)
        )

        assert wallet_count == 0


def test_blocked_customer_cannot_top_up(test_environment):
    client, SessionLocal = test_environment

    with SessionLocal() as db:
        user = create_test_user(db, is_blocked=True)
        wallet = create_test_wallet(db, user)
        wallet_id = str(wallet.id)
        headers = auth_headers(user)

    response = client.post(
        f"/api/v1/wallets/{wallet_id}/topups",
        json={
            "amount": "100.00",
            "idempotency_key": "blocked-topup-001",
        },
        headers=headers,
    )

    assert response.status_code == 401

    with SessionLocal() as db:
        entry_count = db.scalar(
            select(func.count())
            .select_from(LedgerEntry)
            .where(
                LedgerEntry.idempotency_key == "blocked-topup-001"
            )
        )

        assert entry_count == 0


def test_blocked_customer_cannot_create_payment_hold(test_environment):
    _, SessionLocal = test_environment

    with SessionLocal() as db:
        user = create_test_user(db, is_blocked=True)
        wallet = create_test_wallet(db, user)
        payment = create_test_payment(db, user, wallet)

        with pytest.raises(WalletUnavailableError):
            create_wallet_hold(
                db=db,
                wallet_id=wallet.id,
                payment_id=payment.id,
                actor_user_id=user.id,
                actor_role=user.role.value,
            )

        hold = db.scalar(
            select(WalletHold).where(
                WalletHold.payment_id == payment.id
            )
        )

        assert hold is None


# Unblocked customer tests


def test_unblocked_customer_can_top_up(test_environment):
    client, SessionLocal = test_environment

    with SessionLocal() as db:
        user = create_test_user(db)
        wallet = create_test_wallet(db, user)
        wallet_id = str(wallet.id)
        headers = auth_headers(user)

    response = client.post(
        f"/api/v1/wallets/{wallet_id}/topups",
        json={
            "amount": "100.00",
            "idempotency_key": "normal-topup-001",
        },
        headers=headers,
    )

    assert response.status_code == 201
    assert response.json()["status"] == "SUCCEEDED"


def test_unblocked_customer_can_create_payment_hold(test_environment):
    _, SessionLocal = test_environment

    with SessionLocal() as db:
        user = create_test_user(db)
        wallet = create_test_wallet(db, user)
        add_wallet_funds(db, wallet)
        payment = create_test_payment(db, user, wallet)

        result = create_wallet_hold(
            db=db,
            wallet_id=wallet.id,
            payment_id=payment.id,
            actor_user_id=user.id,
            actor_role=user.role.value,
        )

        assert result["status"] == HoldStatus.ACTIVE.value
        assert result["payment_status"] == PaymentStatus.FUNDS_HELD.value

        hold = db.scalar(
            select(WalletHold).where(
                WalletHold.payment_id == payment.id
            )
        )

        assert hold is not None
        assert hold.status == HoldStatus.ACTIVE
def test_wallet_read_reflects_top_up_balance(test_environment):
    client, SessionLocal = test_environment

    with SessionLocal() as db:
        user = create_test_user(db)
        headers = auth_headers(user)

    create_response = client.post(
        "/api/v1/wallets",
        json={},
        headers=headers,
    )

    assert create_response.status_code == 201

    wallet_id = create_response.json()["id"]

    top_up_response = client.post(
        f"/api/v1/wallets/{wallet_id}/topups",
        json={
            "amount": "100.00",
            "idempotency_key": "wallet-read-topup-001",
        },
        headers=headers,
    )

    assert top_up_response.status_code == 201

    balance_response = client.get(
        f"/api/v1/wallets/{wallet_id}/balance",
        headers=headers,
    )

    assert balance_response.status_code == 200
    assert balance_response.json()["available_balance"] == "100.00"

    # The regular wallet creation/read representation must also
    # reflect the authoritative ledger balance.
    assert create_response.json()["available_balance"] == "0.00"

    # Verify the stored wallet columns are not being trusted.
    with SessionLocal() as db:
        wallet = db.scalar(
            select(Wallet).where(Wallet.id == uuid.UUID(wallet_id))
        )

        assert wallet.available_balance == Decimal("0.00")
def test_wallet_balance_reflects_top_up(test_environment):
    client, SessionLocal = test_environment

    with SessionLocal() as db:
        user = create_test_user(db)
        wallet = create_test_wallet(db, user)
        wallet_id = str(wallet.id)
        headers = auth_headers(user)

    top_up_response = client.post(
        f"/api/v1/wallets/{wallet_id}/topups",
        json={
            "amount": "100.00",
            "idempotency_key": "balance-regression-001",
        },
        headers=headers,
    )

    assert top_up_response.status_code == 201
    assert top_up_response.json()["status"] == "SUCCEEDED"

    balance_response = client.get(
        f"/api/v1/wallets/{wallet_id}/balance",
        headers=headers,
    )

    assert balance_response.status_code == 200

    balance = balance_response.json()

    assert balance["ledger_balance"] == "100.00"
    assert balance["available_balance"] == "100.00"
    assert balance["held_balance"] == "0.00"
