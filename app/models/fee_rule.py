
import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Boolean, Date, DateTime, Enum, ForeignKey, Numeric, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class FeeType(str, enum.Enum):
    FIXED = "FIXED"
    PERCENTAGE = "PERCENTAGE"
    TIERED = "TIERED"


class FeeRule(Base):
    __tablename__ = "fee_rule"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    service_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("biller_service.id"), nullable=False
    )
    fee_type: Mapped[FeeType] = mapped_column(
        Enum(FeeType, name="fee_type"), nullable=False
    )

    fixed_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    percentage_rate: Mapped[Decimal | None] = mapped_column(Numeric(6, 4))
    min_fee: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))

    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[date | None] = mapped_column(Date)

    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user_account.id")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    tiers = relationship(
        "FeeTier",
        cascade="all, delete-orphan",
        order_by="FeeTier.from_amount.asc(), FeeTier.id.asc()",
    )
