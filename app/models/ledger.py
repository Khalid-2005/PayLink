
import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DDL,
    DateTime,
    Enum,
    ForeignKey,
    Numeric,
    String,
    event,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class AccountType(str, enum.Enum):
    USER_WALLET = "USER_WALLET"
    SYSTEM_FEE = "SYSTEM_FEE"
    SYSTEM_COMMISSION = "SYSTEM_COMMISSION"
    BILLER_PAYABLE = "BILLER_PAYABLE"
    SUSPENSE = "SUSPENSE"


class LedgerEntryType(str, enum.Enum):
    TOPUP = "TOPUP"
    HOLD = "HOLD"
    HOLD_RELEASE = "HOLD_RELEASE"
    CHARGE = "CHARGE"
    FEE = "FEE"
    COMMISSION = "COMMISSION"
    REFUND = "REFUND"
    ADJUSTMENT = "ADJUSTMENT"


class LedgerDirection(str, enum.Enum):
    DEBIT = "DEBIT"
    CREDIT = "CREDIT"


class ReferenceType(str, enum.Enum):
    PAYMENT = "PAYMENT"
    REFUND = "REFUND"
    TOPUP = "TOPUP"
    SETTLEMENT = "SETTLEMENT"


class LedgerEntry(Base):
    __tablename__ = "ledger_entry"

    __table_args__ = (
        CheckConstraint(
            "account_type != 'USER_WALLET' OR wallet_id IS NOT NULL",
            name="ck_ledger_user_wallet_requires_wallet",
        ),
        CheckConstraint(
            "amount > 0",
            name="ck_ledger_amount_positive",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )

    entry_group_id: Mapped[uuid.UUID] = mapped_column(nullable=False)

    wallet_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wallet.id"),
        nullable=True,
    )

    hold_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wallet_hold.id"),
        nullable=True,
    )

    account_type: Mapped[AccountType] = mapped_column(
        Enum(AccountType, name="ledger_account_type"),
        nullable=False,
    )

    entry_type: Mapped[LedgerEntryType] = mapped_column(
        Enum(LedgerEntryType, name="ledger_entry_type"),
        nullable=False,
    )

    direction: Mapped[LedgerDirection] = mapped_column(
        Enum(LedgerDirection, name="ledger_direction"),
        nullable=False,
    )

    amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
    )

    running_balance: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
    )

    reference_type: Mapped[ReferenceType] = mapped_column(
        Enum(ReferenceType, name="ledger_reference_type"),
        nullable=False,
    )

    reference_id: Mapped[uuid.UUID] = mapped_column(nullable=False)

    idempotency_key: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    wallet = relationship(
        "Wallet",
        back_populates="ledger_entries",
    )


# SQLite protection for local tests and SQLite environments.
# PostgreSQL protection is installed by the Alembic migration.
event.listen(
    LedgerEntry.__table__,
    "after_create",
    DDL(
        """
        CREATE TRIGGER IF NOT EXISTS trg_ledger_entry_prevent_update
        BEFORE UPDATE ON ledger_entry
        BEGIN
            SELECT RAISE(ABORT, 'ledger entries are immutable');
        END;
        """
    ).execute_if(dialect="sqlite"),
)

event.listen(
    LedgerEntry.__table__,
    "after_create",
    DDL(
        """
        CREATE TRIGGER IF NOT EXISTS trg_ledger_entry_prevent_delete
        BEFORE DELETE ON ledger_entry
        BEGIN
            SELECT RAISE(ABORT, 'ledger entries are immutable');
        END;
        """
    ).execute_if(dialect="sqlite"),
)
