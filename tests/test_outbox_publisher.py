from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select

from app.models.outbox_event import OutboxEvent
from app.workers.outbox_publisher_worker import process_batch


class SuccessfulPublisher:
    def __init__(self):
        self.published = []

    def publish(self, event_id, event_type, payload):
        self.published.append((event_id, event_type, payload))


class FailedPublisher:
    def publish(self, event_id, event_type, payload):
        raise ConnectionError("RabbitMQ unavailable")


def create_event(db, available_at=None):
    event = OutboxEvent(
        event_key=f"test:{uuid4()}",
        event_type="payment.completed",
        aggregate_type="payment",
        aggregate_id=uuid4(),
        payload={"event_version": 1, "status": "Completed"},
        available_at=available_at or datetime.now(UTC) - timedelta(seconds=1),
    )
    db.add(event)
    db.commit()
    db.refresh(event)
    return event


def test_publisher_marks_event_published_after_confirmation(payment_env):
    env = payment_env
    publisher = SuccessfulPublisher()
    with env.SessionLocal() as db:
        event = create_event(db)
        event_id = event.id
        assert process_batch(db, publisher) == 1
        assert len(publisher.published) == 1
    with env.SessionLocal() as db:
        event = db.get(OutboxEvent, event_id)
        assert event.published_at is not None
        assert event.last_error is None


def test_publisher_keeps_event_pending_when_broker_fails(payment_env):
    env = payment_env
    with env.SessionLocal() as db:
        event = create_event(db)
        event_id = event.id
        assert process_batch(db, FailedPublisher()) == 0
    with env.SessionLocal() as db:
        event = db.get(OutboxEvent, event_id)
        assert event.published_at is None
        assert event.attempts == 1
        assert event.last_error == "RabbitMQ unavailable"
        assert event.available_at is not None


def test_publisher_ignores_not_due_events(payment_env):
    env = payment_env
    publisher = SuccessfulPublisher()
    with env.SessionLocal() as db:
        event = create_event(db, datetime.now(UTC) + timedelta(minutes=5))
        assert process_batch(db, publisher) == 0
        assert publisher.published == []
        db.refresh(event)
        assert event.published_at is None


def test_publisher_respects_batch_size(payment_env):
    env = payment_env
    publisher = SuccessfulPublisher()
    with env.SessionLocal() as db:
        create_event(db)
        create_event(db)
        create_event(db)
        assert process_batch(db, publisher, batch_size=2) == 2
        pending = db.scalars(
            select(OutboxEvent).where(OutboxEvent.published_at.is_(None))
        ).all()
        assert len(pending) == 1
