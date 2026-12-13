
import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, Numeric, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class ReconciliationReportStatus(str, enum.Enum):
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ReconciliationReport(Base):
    __tablename__ = "reconciliation_report"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    settlement_file_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("settlement_file.id"), unique=True, nullable=False
    )
    biller_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("biller.id"), nullable=False
    )

    matched_count: Mapped[int] = mapped_column(Integer, nullable=False)
    mismatched_count: Mapped[int] = mapped_column(Integer, nullable=False)
    matched_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False
    )
    mismatched_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False
    )

    status: Mapped[ReconciliationReportStatus] = mapped_column(
        Enum(ReconciliationReportStatus, name="reconciliation_report_status"),
        nullable=False,
    )
    run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
