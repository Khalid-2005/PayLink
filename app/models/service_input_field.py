
import enum
import uuid

from sqlalchemy import Boolean, Enum, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class InputDataType(str, enum.Enum):
    STRING = "STRING"
    NUMBER = "NUMBER"
    PHONE = "PHONE"
    METER = "METER"


class ServiceInputField(Base):
    __tablename__ = "service_input_field"
    __table_args__ = (
        UniqueConstraint("service_id", "field_key", name="uq_service_field_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    service_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("biller_service.id"), nullable=False
    )
    field_key: Mapped[str] = mapped_column(String(100), nullable=False)
    label: Mapped[str] = mapped_column(String(255), nullable=False)
    data_type: Mapped[InputDataType] = mapped_column(
        Enum(InputDataType, name="input_data_type"), nullable=False
    )
    is_required: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )
    validation_regex: Mapped[str | None] = mapped_column(String(500))
    display_order: Mapped[int] = mapped_column(Integer, nullable=False)
