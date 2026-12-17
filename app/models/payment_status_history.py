
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base
from app.models.payment import PaymentStatus, payment_status_type


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class PaymentStatusHistory(Base):
    __tablename__ = "payment_status_history"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
    )
    payment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("payment.id"), nullable=False, index=True
    )

    from_status: Mapped[PaymentStatus | None] = mapped_column(
        payment_status_type,
        nullable=True,
    )
    to_status: Mapped[PaymentStatus] = mapped_column(
        payment_status_type,
        nullable=False,
    )

    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user_account.id"), nullable=True
    )
    actor_role: Mapped[str] = mapped_column(String(30), nullable=False)
    # Deliberate deviation from the plan: SQLAlchemy Declarative reserves the
    # ``metadata`` attribute, so this JSON payload is named ``details``.
    details: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )
