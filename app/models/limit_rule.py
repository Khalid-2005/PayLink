
import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base
from app.models.user import VerificationLevel


class LimitScope(str, enum.Enum):
    GLOBAL = "GLOBAL"
    PER_USER = "PER_USER"
    PER_SERVICE = "PER_SERVICE"
    PER_AGENT = "PER_AGENT"


class LimitRule(Base):
    __tablename__ = "limit_rule"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    service_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("biller_service.id"), nullable=True
    )
    scope: Mapped[LimitScope] = mapped_column(
        Enum(LimitScope, name="limit_scope"), nullable=False
    )
    verification_level: Mapped[VerificationLevel | None] = mapped_column(
        Enum(VerificationLevel, name="verification_level"), nullable=True
    )

    min_single_payment: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
        default=Decimal("5.00"),
        server_default="5.00",
    )
    single_payment_limit: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )
    daily_amount_limit: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )
    daily_txn_limit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user_account.id")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
