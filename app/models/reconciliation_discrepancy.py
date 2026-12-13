
import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, Enum, ForeignKey, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class DiscrepancyType(str, enum.Enum):
    MISSING_IN_BILLER = "MISSING_IN_BILLER"
    MISSING_IN_PAYLINK = "MISSING_IN_PAYLINK"
    AMOUNT_MISMATCH = "AMOUNT_MISMATCH"
    STATUS_MISMATCH = "STATUS_MISMATCH"
    DUPLICATE = "DUPLICATE"


class ResolutionStatus(str, enum.Enum):
    OPEN = "OPEN"
    RESOLVED = "RESOLVED"
    ESCALATED = "ESCALATED"


class ReconciliationDiscrepancy(Base):
    __tablename__ = "reconciliation_discrepancy"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    report_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("reconciliation_report.id"), nullable=False
    )
    payment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("payment.id")
    )

    biller_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    discrepancy_type: Mapped[DiscrepancyType] = mapped_column(
        Enum(DiscrepancyType, name="discrepancy_type"), nullable=False
    )

    paylink_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )
    biller_amount: Mapped[Decimal] = mapped_column(
        Numeric(12, 2), nullable=False
    )

    resolution_status: Mapped[ResolutionStatus] = mapped_column(
        Enum(ResolutionStatus, name="resolution_status"),
        nullable=False,
    )
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user_account.id")
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str] = mapped_column(String(1000), nullable=False)
