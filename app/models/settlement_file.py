import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class SettlementFileStatus(str, enum.Enum):
    RECEIVED = "RECEIVED"
    PARSED = "PARSED"
    RECONCILED = "RECONCILED"
    FAILED = "FAILED"


class SettlementFile(Base):
    __tablename__ = "settlement_file"
    __table_args__ = (
        UniqueConstraint(
            "biller_id",
            "file_name",
            "settlement_date",
            name="uq_settlement_file_biller_name_date",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    biller_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("biller.id"), nullable=False
    )
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    settlement_date: Mapped[date] = mapped_column(Date, nullable=False)
    total_records: Mapped[int] = mapped_column(Integer, nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)

    status: Mapped[SettlementFileStatus] = mapped_column(
        Enum(SettlementFileStatus, name="settlement_file_status"),
        nullable=False,
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
