import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Integer, JSON, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class TopUpNetCallback(Base):
    __tablename__ = "topupnet_callback"
    __table_args__ = (UniqueConstraint("callback_id", name="uq_topupnet_callback_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    callback_id: Mapped[str] = mapped_column(String(100), nullable=False)
    payment_reference: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duplicate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    processing_result: Mapped[str] = mapped_column(String(30), nullable=False, default="RECEIVED", server_default="RECEIVED")
