
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.database.base import Base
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
def ledger_environment():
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

    with TestingSessionLocal() as db:
        user = UserAccount(
            full_name="Ledger Test Customer",
            phone_number="01000000041",
            email="ledger-test@example.com",
            national_id="42345678901234",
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

        reference_id = uuid.uuid4()

        entry = LedgerEntry(
            entry_group_id=reference_id,
            wallet_id=wallet.id,
            hold_id=None,
            account_type=AccountType.USER_WALLET,
            entry_type=LedgerEntryType.TOPUP,
            direction=LedgerDirection.CREDIT,
            amount=Decimal("100.00"),
            running_balance=Decimal("100.00"),
            reference_type=ReferenceType.TOPUP,
            reference_id=reference_id,
            idempotency_key="ledger-immutability-test",
        )

        db.add(entry)
        db.commit()
        db.refresh(entry)

        entry_id = entry.id

    yield TestingSessionLocal, entry_id

    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def test_ledger_entry_cannot_be_updated(ledger_environment):
    SessionLocal, entry_id = ledger_environment

    with SessionLocal() as db:
        entry = db.get(LedgerEntry, entry_id)
        entry.amount = Decimal("200.00")

        with pytest.raises(IntegrityError):
            db.commit()

        db.rollback()

        saved_entry = db.get(LedgerEntry, entry_id)
        assert saved_entry.amount == Decimal("100.00")


def test_ledger_entry_cannot_be_deleted(ledger_environment):
    SessionLocal, entry_id = ledger_environment

    with SessionLocal() as db:
        entry = db.get(LedgerEntry, entry_id)
        db.delete(entry)

        with pytest.raises(IntegrityError):
            db.commit()

        db.rollback()

        saved_entry = db.get(LedgerEntry, entry_id)
        assert saved_entry is not None


def test_direct_sql_update_is_rejected(ledger_environment):
    SessionLocal, entry_id = ledger_environment

    with SessionLocal() as db:
        statement = (
            update(LedgerEntry)
            .where(LedgerEntry.id == entry_id)
            .values(amount=Decimal("200.00"))
        )

        with pytest.raises(IntegrityError):
            db.execute(statement)

        db.rollback()

        saved_entry = db.get(LedgerEntry, entry_id)
        assert saved_entry.amount == Decimal("100.00")


def test_direct_sql_delete_is_rejected(ledger_environment):
    SessionLocal, entry_id = ledger_environment

    with SessionLocal() as db:
        statement = delete(LedgerEntry).where(
            LedgerEntry.id == entry_id
        )

        with pytest.raises(IntegrityError):
            db.execute(statement)

        db.rollback()

        saved_entry = db.get(LedgerEntry, entry_id)
        assert saved_entry is not None


def test_new_ledger_entries_can_still_be_inserted(ledger_environment):
    SessionLocal, _ = ledger_environment

    with SessionLocal() as db:
        reference_id = uuid.uuid4()

        new_entry = LedgerEntry(
            entry_group_id=reference_id,
            wallet_id=None,
            hold_id=None,
            account_type=AccountType.SYSTEM_FEE,
            entry_type=LedgerEntryType.FEE,
            direction=LedgerDirection.CREDIT,
            amount=Decimal("5.00"),
            running_balance=Decimal("5.00"),
            reference_type=ReferenceType.TOPUP,
            reference_id=reference_id,
            idempotency_key="ledger-immutability-new-entry",
        )

        db.add(new_entry)
        db.commit()

        saved_entry = db.scalar(
            select(LedgerEntry).where(
                LedgerEntry.idempotency_key
                == "ledger-immutability-new-entry"
            )
        )

        assert saved_entry is not None
        assert saved_entry.amount == Decimal("5.00")
