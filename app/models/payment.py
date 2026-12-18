
import enum
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class PaymentStatus(str, enum.Enum):
    INITIATED = "Initiated"
    FUNDS_HELD = "FundsHeld"
    REJECTED = "Rejected"
    SENT_TO_BILLER = "SentToBiller"
    COMPLETED = "Completed"
    FAILED = "Failed"
    UNKNOWN = "Unknown"
    REFUNDED = "Refunded"


payment_status_type = Enum(
    PaymentStatus,
    name="payment_status",
    values_callable=lambda enum_class: [
        member.value for member in enum_class
    ],
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Payment(Base):
    __tablename__ = "payment"
    __table_args__ = (
        Index("ix_payment_customer_id_created_at", "customer_id", "created_at"),
        Index(
            "ix_payment_customer_id_status_completed_at",
            "customer_id",
            "status",
            "completed_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )
    reference: Mapped[str] = mapped_column(
        String(100), unique=True, nullable=False
    )
    idempotency_key: Mapped[str] = mapped_column(
        String(255), unique=True, nullable=False
    )

    wallet_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wallet.id"), nullable=False
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id"), nullable=False, index=True
    )
    inquiry_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("bill_inquiry.id"), unique=True, nullable=True
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user_account.id"), nullable=True
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("biller_service.id"), nullable=False
    )
    promotion_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("promotion.id"), nullable=True
    )

    amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )
    fee_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )
    commission_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )

    status: Mapped[PaymentStatus] = mapped_column(
        payment_status_type,
        default=PaymentStatus.INITIATED,
        nullable=False,
        index=True,
    )

    retry_count: Mapped[int] = mapped_column(
        Integer,
        default=0,
        nullable=False,
    )

    biller_reference: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    failure_code: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )
    failure_reason: Mapped[str | None] = mapped_column(
        String(500), nullable=True
    )

    unknown_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
