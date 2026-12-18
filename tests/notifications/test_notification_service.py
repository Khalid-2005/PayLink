import uuid

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database.base import Base
from app.models.notification_delivery_payload import NotificationDeliveryPayload
from app.models.notification_log import NotificationLog, NotificationStatus
from app.models.notification_template import NotificationChannel, NotificationTemplate
from app.models.user import UserAccount, UserRole, VerificationLevel
from app.services.notifications.notification_service import NotificationService
from app.services.notifications.providers.mock import (
    MockEmailProvider,
    MockPushProvider,
    MockSmsProvider,
)
from app.services.notifications.template_renderer import TemplateRenderer


@pytest.fixture
def notification_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(
        engine,
        tables=[
            UserAccount.__table__,
            NotificationTemplate.__table__,
            NotificationLog.__table__,
            NotificationDeliveryPayload.__table__,
        ],
    )
    with Session(engine) as session:
        user = UserAccount(
            full_name="Test Customer",
            phone_number="+201000000001",
            email="customer@example.com",
            national_id="12345678901234",
            role=UserRole.CUSTOMER,
            verification_level=VerificationLevel.BASIC,
            is_active=True,
            is_blocked=False,
        )
        session.add(user)
        session.flush()
        templates = [
            NotificationTemplate(
                code="PAYMENT_COMPLETED",
                channel=NotificationChannel.SMS,
                locale="en",
                subject=None,
                body="Payment {payment_reference} completed. Amount: {amount} EGP.",
                is_active=True,
            ),
            NotificationTemplate(
                code="PAYMENT_COMPLETED",
                channel=NotificationChannel.PUSH,
                locale="en",
                subject="Payment completed",
                body="Your payment {payment_reference} was successful.",
                is_active=True,
            ),
            NotificationTemplate(
                code="PAYMENT_COMPLETED",
                channel=NotificationChannel.EMAIL,
                locale="en",
                subject="Payment {payment_reference} completed",
                body="Hello {customer_name}, your payment is complete.",
                is_active=True,
            ),
            NotificationTemplate(
                code="INACTIVE_TEMPLATE",
                channel=NotificationChannel.SMS,
                locale="en",
                subject=None,
                body="Inactive",
                is_active=False,
            ),
        ]
        session.add_all(templates)
        session.commit()
        yield session, user.id
    engine.dispose()


def make_service():
    providers = {
        NotificationChannel.SMS: MockSmsProvider(),
        NotificationChannel.PUSH: MockPushProvider(),
        NotificationChannel.EMAIL: MockEmailProvider(),
    }
    return NotificationService(providers), providers


def test_template_renderer_renders_body_and_optional_subject():
    template = NotificationTemplate(
        code="TEST",
        channel=NotificationChannel.EMAIL,
        locale="en",
        subject="Hello {name}",
        body="Payment {reference} is {status}.",
        is_active=True,
    )

    rendered = TemplateRenderer().render(
        template, {"name": "Sara", "reference": "P-1", "status": "paid"}
    )

    assert rendered.subject == "Hello Sara"
    assert rendered.body == "Payment P-1 is paid."


def test_template_renderer_rejects_missing_variables():
    template = NotificationTemplate(
        code="TEST",
        channel=NotificationChannel.SMS,
        locale="en",
        subject=None,
        body="Hello {customer_name}",
        is_active=True,
    )

    with pytest.raises(ValueError, match="customer_name"):
        TemplateRenderer().render(template, {})


def test_notification_service_sends_sms_and_persists_sent_log(notification_db):
    db, user_id = notification_db
    service, providers = make_service()

    result = service.send(
        db=db,
        user_id=user_id,
        channel=NotificationChannel.SMS,
        template_code="PAYMENT_COMPLETED",
        locale="en",
        context={"payment_reference": "PL-100", "amount": "352.50"},
    )

    assert result.status == NotificationStatus.SENT
    assert result.recipient == "+201000000001"
    assert result.sent_at is not None
    assert len(providers[NotificationChannel.SMS].sent_messages) == 1
    assert "PL-100" in providers[NotificationChannel.SMS].sent_messages[0].body
    assert (
        db.scalar(select(NotificationLog).where(NotificationLog.id == result.id))
        is not None
    )


def test_notification_service_sends_push_to_mock_user_recipient(notification_db):
    db, user_id = notification_db
    service, providers = make_service()

    result = service.send(
        db=db,
        user_id=user_id,
        channel=NotificationChannel.PUSH,
        template_code="PAYMENT_COMPLETED",
        locale="en",
        context={"payment_reference": "PL-101"},
    )

    assert result.status == NotificationStatus.SENT
    assert result.recipient == str(user_id)
    assert len(providers[NotificationChannel.PUSH].sent_messages) == 1


def test_notification_service_sends_email(notification_db):
    db, user_id = notification_db
    service, providers = make_service()

    result = service.send(
        db=db,
        user_id=user_id,
        channel=NotificationChannel.EMAIL,
        template_code="PAYMENT_COMPLETED",
        locale="en",
        context={"payment_reference": "PL-102", "customer_name": "Sara"},
    )

    assert result.status == NotificationStatus.SENT
    assert result.recipient == "customer@example.com"
    assert (
        providers[NotificationChannel.EMAIL].sent_messages[0].subject
        == "Payment PL-102 completed"
    )


def test_provider_failure_keeps_notification_pending_for_retry(notification_db):
    db, user_id = notification_db
    service, providers = make_service()
    providers[NotificationChannel.SMS].should_fail = True

    result = service.send(
        db=db,
        user_id=user_id,
        channel=NotificationChannel.SMS,
        template_code="PAYMENT_COMPLETED",
        locale="en",
        context={"payment_reference": "PL-103", "amount": "10.00"},
    )

    assert result.status == NotificationStatus.PENDING
    assert result.retry_count == 0
    assert result.last_error
    assert result.sent_at is None


def test_notification_service_rejects_inactive_or_missing_template(notification_db):
    db, user_id = notification_db
    service, _ = make_service()

    with pytest.raises(LookupError, match="active notification template"):
        service.send(
            db=db,
            user_id=user_id,
            channel=NotificationChannel.SMS,
            template_code="INACTIVE_TEMPLATE",
            locale="en",
            context={},
        )

    with pytest.raises(LookupError, match="active notification template"):
        service.send(
            db=db,
            user_id=user_id,
            channel=NotificationChannel.SMS,
            template_code="DOES_NOT_EXIST",
            locale="en",
            context={},
        )


def test_notification_service_rejects_unknown_user(notification_db):
    db, _ = notification_db
    service, _ = make_service()

    with pytest.raises(LookupError, match="user"):
        service.send(
            db=db,
            user_id=uuid.uuid4(),
            channel=NotificationChannel.SMS,
            template_code="PAYMENT_COMPLETED",
            locale="en",
            context={"payment_reference": "PL-104", "amount": "1.00"},
        )


def test_notification_event_key_prevents_duplicate_delivery(notification_db):
    db, user_id = notification_db
    service, providers = make_service()
    kwargs = dict(
        db=db,
        user_id=user_id,
        channel=NotificationChannel.SMS,
        template_code="PAYMENT_COMPLETED",
        locale="en",
        context={"payment_reference": "PL-IDEMPOTENT", "amount": "10.00"},
        source_event_key="event-123:SMS",
    )
    first = service.send(**kwargs)
    second = service.send(**kwargs)
    assert first.id == second.id
    assert len(providers[NotificationChannel.SMS].sent_messages) == 1
