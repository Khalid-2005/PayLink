from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.notification_delivery_payload import NotificationDeliveryPayload
from app.models.notification_log import NotificationLog, NotificationStatus
from app.models.notification_template import NotificationChannel, NotificationTemplate
from app.models.user import UserAccount
from app.services.notifications.providers.base import (
    NotificationProvider,
    OutboundMessage,
    ProviderDeliveryError,
)
from app.services.notifications.template_renderer import TemplateRenderer


class NotificationService:
    """Create and dispatch one notification through a configured provider.

    Failed deliveries remain PENDING with a persisted rendered payload. The
    retry worker owns scheduling and retry exhaustion.
    """

    def __init__(
        self,
        providers: dict[NotificationChannel, NotificationProvider],
        renderer: TemplateRenderer | None = None,
    ) -> None:
        self.providers = providers
        self.renderer = renderer or TemplateRenderer()

    @staticmethod
    def _resolve_recipient(
        user: UserAccount,
        channel: NotificationChannel,
        explicit_recipient: str | None,
    ) -> str:
        if explicit_recipient:
            return explicit_recipient
        if channel == NotificationChannel.SMS:
            return user.phone_number
        if channel == NotificationChannel.EMAIL:
            return user.email
        # The project has no device-token field yet. The mock provider uses
        # the user UUID as a stable test recipient, not as a real push token.
        if channel == NotificationChannel.PUSH:
            return str(user.id)
        raise ValueError(f"Unsupported notification channel: {channel}")

    def send(
        self,
        db: Session,
        user_id: UUID,
        channel: NotificationChannel,
        template_code: str,
        locale: str,
        context: dict[str, object],
        payment_id: UUID | None = None,
        recipient: str | None = None,
        source_event_key: str | None = None,
    ) -> NotificationLog:
        if source_event_key is not None:
            existing = db.scalar(
                select(NotificationLog).where(
                    NotificationLog.source_event_key == source_event_key
                )
            )
            if existing is not None:
                return existing

        user = db.get(UserAccount, user_id)
        if user is None:
            raise LookupError(f"Notification user {user_id} was not found")

        template = db.scalar(
            select(NotificationTemplate).where(
                NotificationTemplate.code == template_code,
                NotificationTemplate.channel == channel,
                NotificationTemplate.locale == locale,
                NotificationTemplate.is_active.is_(True),
            )
        )
        if template is None:
            raise LookupError(
                "No active notification template found for "
                f"code={template_code}, channel={channel.value}, locale={locale}"
            )

        provider = self.providers.get(channel)
        if provider is None:
            raise LookupError(f"No provider configured for channel {channel.value}")

        rendered = self.renderer.render(template, context)
        destination = self._resolve_recipient(user, channel, recipient)
        log = NotificationLog(
            user_id=user.id,
            payment_id=payment_id,
            template_id=template.id,
            channel=channel,
            recipient=destination,
            status=NotificationStatus.PENDING,
            retry_count=0,
            source_event_key=source_event_key,
        )
        db.add(log)
        db.flush()
        db.add(
            NotificationDeliveryPayload(
                notification_log_id=log.id, subject=rendered.subject, body=rendered.body
            )
        )

        try:
            provider.send(
                OutboundMessage(
                    recipient=destination,
                    subject=rendered.subject,
                    body=rendered.body,
                )
            )
        except ProviderDeliveryError as exc:
            log.status = NotificationStatus.PENDING
            log.last_error = str(exc)[:1000]
            # Initial failure is followed by the first scheduled retry.
            log.next_retry_at = datetime.now(UTC) + timedelta(minutes=1)
        else:
            log.status = NotificationStatus.SENT
            log.sent_at = datetime.now(UTC)
            log.last_error = None
            log.next_retry_at = None

        db.commit()
        db.refresh(log)
        return log
