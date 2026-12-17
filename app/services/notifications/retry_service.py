
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.notification_delivery_payload import NotificationDeliveryPayload
from app.models.notification_log import NotificationLog, NotificationStatus
from app.services.notifications.providers.base import (
    OutboundMessage,
    ProviderDeliveryError,
)


@dataclass(frozen=True, slots=True)
class RetryBatchResult:
    processed: int
    sent: int
    pending: int
    undelivered: int


class NotificationRetryService:
    """Process due notification retries safely across concurrent workers.

    PostgreSQL row locking ensures that multiple workers do not process
    the same notification simultaneously.

    The assignment specifies three additional attempts but not their timing.
    The default delays (1, 5, 15 minutes) are configurable implementation
    policy and are not represented as fixed assignment business rules.
    """

    def __init__(
        self,
        providers: dict,
        retry_delays: tuple[int, ...] = (60, 300, 900),
    ) -> None:
        if len(retry_delays) != 3 or any(delay <= 0 for delay in retry_delays):
            raise ValueError("retry_delays must contain three positive delays")

        self.providers = providers
        self.retry_delays = retry_delays

    def process_due(
        self,
        db: Session,
        now: datetime | None = None,
        batch_size: int = 100,
    ) -> RetryBatchResult:
        current = now or datetime.now(UTC)

        # Claim due notifications atomically.
        # Workers skip rows already locked by other workers.
        due_logs = db.scalars(
            select(NotificationLog)
            .where(
                NotificationLog.status == NotificationStatus.PENDING,
                NotificationLog.next_retry_at.is_not(None),
                NotificationLog.next_retry_at <= current,
            )
            .order_by(
                NotificationLog.next_retry_at,
                NotificationLog.created_at,
            )
            .limit(batch_size)
            .with_for_update(skip_locked=True)
        ).all()

        sent = 0
        pending = 0
        undelivered = 0

        for log in due_logs:
            payload = db.scalar(
                select(NotificationDeliveryPayload).where(
                    NotificationDeliveryPayload.notification_log_id == log.id
                )
            )

            provider = self.providers.get(log.channel)

            if payload is None or provider is None:
                log.retry_count = 3
                log.status = NotificationStatus.UNDELIVERED
                log.last_error = "Template or provider is unavailable"
                log.next_retry_at = None
                undelivered += 1
                continue

            try:
                provider.send(
                    OutboundMessage(
                        log.recipient,
                        payload.subject,
                        payload.body,
                    )
                )

            except (ProviderDeliveryError, ValueError, LookupError) as exc:
                log.retry_count += 1
                log.last_error = str(exc)[:1000]

                if log.retry_count >= 3:
                    log.status = NotificationStatus.UNDELIVERED
                    log.next_retry_at = None
                    undelivered += 1
                else:
                    log.next_retry_at = current + timedelta(
                        seconds=self.retry_delays[log.retry_count]
                    )
                    pending += 1

            else:
                log.retry_count += 1
                log.status = NotificationStatus.SENT
                log.sent_at = current
                log.last_error = None
                log.next_retry_at = None
                sent += 1

        # Commit releases all claimed row locks.
        db.commit()

        return RetryBatchResult(
            processed=len(due_logs),
            sent=sent,
            pending=pending,
            undelivered=undelivered,
        )
