
import os
import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database.base import Base
from app.models.notification_log import NotificationStatus
from app.models.notification_template import (
    NotificationChannel,
    NotificationTemplate,
)
from app.models.user import UserAccount, UserRole, VerificationLevel
from app.services.notifications.notification_service import NotificationService
from app.services.notifications.providers.mock import MockSmsProvider
from app.services.notifications.retry_service import NotificationRetryService

DATABASE_URL = os.getenv("DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL.startswith("postgresql"),
    reason="Concurrency test requires PostgreSQL",
)


class BlockingProvider:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.lock = threading.Lock()
        self.calls = 0

    def send(self, message):
        with self.lock:
            self.calls += 1
            call_number = self.calls

        if call_number == 1:
            self.started.set()
            if not self.release.wait(timeout=10):
                raise TimeoutError("Provider test timed out")


def test_two_workers_do_not_process_the_same_notification():
    engine = create_engine(DATABASE_URL, pool_size=5)

    suffix = uuid.uuid4().hex[:10]
    worker_errors = []

    try:
        Base.metadata.create_all(engine)

        with Session(engine) as db:
            user = UserAccount(
                full_name="Concurrency Test",
                phone_number=f"+201{suffix}",
                email=f"retry-{suffix}@example.com",
                national_id=f"9{suffix}000",
                role=UserRole.CUSTOMER,
                verification_level=VerificationLevel.BASIC,
                is_active=True,
                is_blocked=False,
            )

            template = NotificationTemplate(
                code=f"RETRY_TEST_{suffix}",
                channel=NotificationChannel.SMS,
                locale="en",
                subject=None,
                body="Payment {reference} completed.",
                is_active=True,
            )

            db.add_all([user, template])
            db.commit()

            provider = MockSmsProvider()
            provider.should_fail = True

            notification = NotificationService(
                {NotificationChannel.SMS: provider}
            ).send(
                db,
                user.id,
                NotificationChannel.SMS,
                template.code,
                "en",
                {"reference": "CONCURRENT-1"},
            )

            assert notification.status == NotificationStatus.PENDING

            notification.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()

            notification_id = notification.id

        blocking_provider = BlockingProvider()
        worker = NotificationRetryService(
            {NotificationChannel.SMS: blocking_provider}
        )

        def run_first_worker():
            try:
                with Session(engine) as db:
                    worker.process_due(db)
            except Exception as exc:
                worker_errors.append(exc)

        first_thread = threading.Thread(target=run_first_worker)
        first_thread.start()

        assert blocking_provider.started.wait(timeout=10)

        try:
            with Session(engine) as second_db:
                second_result = worker.process_due(second_db)

            assert second_result.processed == 0
            assert blocking_provider.calls == 1

        finally:
            blocking_provider.release.set()
            first_thread.join(timeout=15)

        assert not first_thread.is_alive()
        assert worker_errors == []
        assert blocking_provider.calls == 1

        with Session(engine) as db:
            final_notification = db.get(
                type(notification),
                notification_id,
            )

            assert final_notification.status == NotificationStatus.SENT
            assert final_notification.retry_count == 1

    finally:
        engine.dispose()
