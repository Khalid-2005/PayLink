
import uuid
from decimal import Decimal

from sqlalchemy import ForeignKey, Numeric
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class FeeTier(Base):
    __tablename__ = "fee_tier"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    fee_rule_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("fee_rule.id"), nullable=False
    )

    from_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )
    to_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )
    fee_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )
    percentage_rate: Mapped[Decimal] = mapped_column(
        Numeric(6, 4), nullable=False
    )
