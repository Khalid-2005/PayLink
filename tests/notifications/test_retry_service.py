from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database.base import Base
from app.models.notification_log import NotificationStatus
from app.models.notification_template import NotificationChannel, NotificationTemplate
from app.models.user import UserAccount, UserRole, VerificationLevel
from app.services.notifications.notification_service import NotificationService
from app.services.notifications.providers.mock import (
    MockSmsProvider,
)
from app.services.notifications.retry_service import NotificationRetryService


def _db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = Session(engine)
    user = UserAccount(
        full_name="Retry User",
        phone_number="+201000000010",
        email="retry@example.com",
        national_id="12345678901235",
        role=UserRole.CUSTOMER,
        verification_level=VerificationLevel.BASIC,
        is_active=True,
        is_blocked=False,
    )
    template = NotificationTemplate(
        code="PAYMENT_COMPLETED",
        channel=NotificationChannel.SMS,
        locale="en",
        subject=None,
        body="Payment {reference} completed.",
        is_active=True,
    )
    session.add_all([user, template])
    session.commit()
    return engine, session, user, template


def test_retry_worker_retries_due_notification_and_marks_sent():
    engine, db, user, template = _db()
    try:
        provider = MockSmsProvider()
        provider.should_fail = True
        service = NotificationService({NotificationChannel.SMS: provider})
        log = service.send(
            db,
            user.id,
            NotificationChannel.SMS,
            "PAYMENT_COMPLETED",
            "en",
            {"reference": "P-1"},
        )
        assert log.status == NotificationStatus.PENDING
        provider.should_fail = False
        due = datetime.now(UTC) + timedelta(seconds=61)
        worker = NotificationRetryService({NotificationChannel.SMS: provider})
        results = worker.process_due(db, now=due)
        db.refresh(log)
        assert results.sent == 1
        assert log.status == NotificationStatus.SENT
        assert log.retry_count == 1
        assert log.sent_at is not None
    finally:
        db.close()
        engine.dispose()


def test_retry_worker_marks_undelivered_after_three_additional_attempts():
    engine, db, user, template = _db()
    try:
        provider = MockSmsProvider()
        provider.should_fail = True
        service = NotificationService({NotificationChannel.SMS: provider})
        log = service.send(
            db,
            user.id,
            NotificationChannel.SMS,
            "PAYMENT_COMPLETED",
            "en",
            {"reference": "P-2"},
        )
        worker = NotificationRetryService({NotificationChannel.SMS: provider})
        now = datetime.now(UTC) + timedelta(days=1)
        for expected_retry in (1, 2, 3):
            worker.process_due(db, now=now)
            db.refresh(log)
            assert log.retry_count == expected_retry
            if expected_retry < 3:
                assert log.status == NotificationStatus.PENDING
                now = log.next_retry_at + timedelta(seconds=1)
        assert log.status == NotificationStatus.UNDELIVERED
        assert log.next_retry_at is None
    finally:
        db.close()
        engine.dispose()


def test_retry_worker_ignores_not_due_notifications():
    engine, db, user, template = _db()
    try:
        provider = MockSmsProvider()
        provider.should_fail = True
        service = NotificationService({NotificationChannel.SMS: provider})
        log = service.send(
            db,
            user.id,
            NotificationChannel.SMS,
            "PAYMENT_COMPLETED",
            "en",
            {"reference": "P-3"},
        )
        worker = NotificationRetryService({NotificationChannel.SMS: provider})
        results = worker.process_due(db, now=datetime.now(UTC) - timedelta(days=1))
        assert results.processed == 0
        db.refresh(log)
        assert log.retry_count == 0
    finally:
        db.close()
        engine.dispose()
