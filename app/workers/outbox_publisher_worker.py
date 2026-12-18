import logging
import os
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.models.outbox_event import OutboxEvent
from app.services.events.rabbitmq_publisher import RabbitMQPublisher

logger = logging.getLogger("paylink.outbox_publisher")


def process_batch(db, publisher, batch_size: int = 50) -> int:
    now = datetime.now(UTC)
    events = db.scalars(
        select(OutboxEvent)
        .where(OutboxEvent.published_at.is_(None), OutboxEvent.available_at <= now)
        .order_by(OutboxEvent.created_at, OutboxEvent.id)
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    ).all()
    published = 0
    for event in events:
        try:
            publisher.publish(event.id, event.event_type, event.payload)
            event.published_at = datetime.now(UTC)
            event.last_error = None
            published += 1
        except Exception as exc:  # broker outage must not lose the durable event
            event.attempts += 1
            event.last_error = str(exc)[:2000]
            delay = min(900, 2 ** min(event.attempts, 10))
            event.available_at = datetime.now(UTC) + timedelta(seconds=delay)
            logger.warning(
                "Outbox event %s publish failed; retry in %ss",
                event.id,
                delay,
                exc_info=True,
            )
    db.commit()
    return published


def run() -> None:
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL environment variable is not set")
    engine = create_engine(database_url, pool_pre_ping=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    publisher = RabbitMQPublisher()
    interval = max(1, int(os.getenv("OUTBOX_POLL_SECONDS", "2")))
    batch_size = max(1, int(os.getenv("OUTBOX_BATCH_SIZE", "50")))
    try:
        while True:
            try:
                with factory() as db:
                    count = process_batch(db, publisher, batch_size)
                if count:
                    logger.info("Published %s outbox events", count)
                else:
                    time.sleep(interval)
            except Exception:
                logger.exception("Outbox publisher batch failed")
                time.sleep(interval)
    finally:
        publisher.close()
        engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    run()
