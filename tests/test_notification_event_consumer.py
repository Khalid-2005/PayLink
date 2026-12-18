from uuid import uuid4

import pika
import pytest

from app.models.notification_template import NotificationChannel
from app.workers.notification_event_consumer import (
    InvalidPaymentEvent,
    process_event,
    publish_confirmed,
    publish_retry_or_dead_letter,
    validate_event,
)


class FakeChannel:
    def __init__(self, confirmed=True):
        self.confirmed = confirmed
        self.published = []

    def basic_publish(self, **kwargs):
        self.published.append(kwargs)
        return self.confirmed


class FakeService:
    def __init__(self):
        self.calls = []

    def send(self, db, **kwargs):
        self.calls.append(kwargs)


class FakeSession:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def valid_event():
    return {
        "event_version": 1,
        "payment_id": str(uuid4()),
        "customer_id": str(uuid4()),
        "payment_reference": "PAY-TEST-001",
        "status": "Completed",
        "amount": "100.00",
        "failure_reason": None,
    }


def test_validate_completed_event():
    event = valid_event()
    event_id = uuid4()

    result = validate_event(
        event,
        str(event_id),
        "payment.completed",
    )

    assert result == (
        event_id,
        __import__("uuid").UUID(event["payment_id"]),
        __import__("uuid").UUID(event["customer_id"]),
        "Completed",
    )


def test_reject_unsupported_event_type():
    with pytest.raises(InvalidPaymentEvent):
        validate_event(
            valid_event(),
            str(uuid4()),
            "payment.refunded",
        )


def test_reject_status_mismatch():
    event = valid_event()

    with pytest.raises(InvalidPaymentEvent):
        validate_event(
            event,
            str(uuid4()),
            "payment.failed",
        )


def test_process_event_sends_sms_and_push_with_distinct_keys():
    event = valid_event()
    event_id = uuid4()

    properties = pika.BasicProperties(
        message_id=str(event_id),
    )

    service = FakeService()

    process_event(
        __import__("json").dumps(event).encode(),
        properties,
        "payment.completed",
        service,
        FakeSession,
    )

    assert len(service.calls) == 2

    keys = {call["source_event_key"] for call in service.calls}

    assert keys == {
        f"{event_id}:SMS",
        f"{event_id}:PUSH",
    }

    channels = {call["channel"] for call in service.calls}

    assert channels == {
        NotificationChannel.SMS,
        NotificationChannel.PUSH,
    }


def test_retry_is_published_before_old_message_is_acked():
    channel = FakeChannel()
    properties = pika.BasicProperties(
        message_id=str(uuid4()),
        type="payment.completed",
        headers={},
    )

    publish_retry_or_dead_letter(
        channel,
        properties,
        b'{"status":"Completed"}',
        "payment.completed",
        RuntimeError("Temporary failure"),
    )

    assert len(channel.published) == 1

    published = channel.published[0]

    assert published["exchange"] == "paylink.events"
    assert published["routing_key"] == "payment.completed"
    assert published["properties"].headers["x-paylink-retries"] == 1


def test_retry_publish_failure_raises():
    channel = FakeChannel(confirmed=False)

    with pytest.raises(RuntimeError):
        publish_confirmed(
            channel,
            exchange="paylink.events",
            routing_key="payment.completed",
            body=b"{}",
            properties=pika.BasicProperties(
                message_id=str(uuid4()),
            ),
        )


def test_exhausted_retries_publish_to_dead_letter_queue():
    channel = FakeChannel()

    properties = pika.BasicProperties(
        message_id=str(uuid4()),
        type="payment.completed",
        headers={"x-paylink-retries": 3},
    )

    publish_retry_or_dead_letter(
        channel,
        properties,
        b'{"status":"Completed"}',
        "payment.completed",
        RuntimeError("Repeated failure"),
    )

    published = channel.published[0]

    assert published["exchange"] == "paylink.events.dlx"
    assert published["routing_key"] == "payment.dead"
