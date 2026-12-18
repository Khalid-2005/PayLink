
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.ledger import (
    AccountType,
    LedgerDirection,
    LedgerEntryType,
    ReferenceType,
)


class WalletCreateRequest(BaseModel):
    user_id: UUID | None = None


class WalletRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    currency: str
    available_balance: Decimal
    held_balance: Decimal
    status: str
    version: int


class WalletBalanceRead(BaseModel):
    wallet_id: UUID
    user_id: UUID
    currency: str
    ledger_balance: Decimal
    available_balance: Decimal
    held_balance: Decimal
    status: str


class CardTopUpRequest(BaseModel):
    amount: Decimal = Field(
        gt=Decimal("0"),
        max_digits=12,
        decimal_places=2,
    )
    idempotency_key: str = Field(
        min_length=1,
        max_length=255,
    )


class CardTopUpRead(BaseModel):
    wallet_id: UUID
    ledger_entry_id: UUID
    reference_id: UUID
    amount: Decimal
    status: str
    duplicate: bool
    idempotency_key: str
    currency: str
    ledger_balance: Decimal
    available_balance: Decimal
    held_balance: Decimal


class AgentCashTopUpRequest(BaseModel):
    amount: Decimal = Field(
        gt=Decimal("0"),
        max_digits=12,
        decimal_places=2,
    )
    idempotency_key: str = Field(
        min_length=1,
        max_length=244,
    )


class AgentCashTopUpRead(BaseModel):
    wallet_id: UUID
    ledger_entry_id: UUID
    reference_id: UUID
    amount: Decimal
    status: str
    duplicate: bool
    idempotency_key: str
    currency: str
    ledger_balance: Decimal
    available_balance: Decimal
    held_balance: Decimal


class LedgerEntryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    entry_group_id: UUID
    wallet_id: UUID | None
    hold_id: UUID | None
    account_type: AccountType
    entry_type: LedgerEntryType
    direction: LedgerDirection
    amount: Decimal
    running_balance: Decimal
    reference_type: ReferenceType
    reference_id: UUID
    idempotency_key: str
    created_at: datetime


class LedgerHistoryRead(BaseModel):
    wallet_id: UUID
    total: int
    page: int
    page_size: int
    transactions: list[LedgerEntryRead]


class WalletHoldCreateRequest(BaseModel):
    payment_id: UUID


class WalletHoldOperationRead(BaseModel):
    hold_id: UUID
    wallet_id: UUID
    payment_id: UUID
    ledger_entry_id: UUID
    amount: Decimal
    status: str
    payment_status: str
    duplicate: bool
    currency: str
    ledger_balance: Decimal
    available_balance: Decimal
    held_balance: Decimal
