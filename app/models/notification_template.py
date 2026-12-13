
import enum
import uuid

from sqlalchemy import Boolean, Enum, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class NotificationChannel(str, enum.Enum):
    SMS = "SMS"
    EMAIL = "EMAIL"
    PUSH = "PUSH"


notification_channel_type = Enum(
    NotificationChannel,
    name="notification_channel",
)


class NotificationTemplate(Base):
    __tablename__ = "notification_template"

    __table_args__ = (
        UniqueConstraint(
            "code",
            "channel",
            "locale",
            name="uq_notification_template_code_channel_locale",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    code: Mapped[str] = mapped_column(String(100), nullable=False)

    channel: Mapped[NotificationChannel] = mapped_column(
        notification_channel_type,
        nullable=False,
    )

    locale: Mapped[str] = mapped_column(String(10), nullable=False)

    subject: Mapped[str | None] = mapped_column(String(255), nullable=True)

    body: Mapped[str] = mapped_column(Text, nullable=False)

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )
