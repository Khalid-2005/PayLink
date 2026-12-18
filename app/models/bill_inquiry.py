
import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    ForeignKey,
    Numeric,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class BillInquiryStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    CONSUMED = "CONSUMED"
    EXPIRED = "EXPIRED"
    FAILED = "FAILED"


class BillInquiry(Base):
    __tablename__ = "bill_inquiry"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )
    reference: Mapped[str] = mapped_column(
        String(100), unique=True, nullable=False
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_account.id"), nullable=False, index=True
    )
    biller_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("biller.id"), nullable=False
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("biller_service.id"), nullable=False
    )

    input_values: Mapped[dict] = mapped_column(JSON, nullable=False)

    bill_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )
    fee_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )

    promotion_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("promotion.id"), nullable=True
    )
    biller_reference: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )

    status: Mapped[BillInquiryStatus] = mapped_column(
        Enum(BillInquiryStatus, name="bill_inquiry_status"),
        default=BillInquiryStatus.ACTIVE,
        nullable=False,
    )
    raw_response: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
