import logging
import os
import time

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.notification_template import NotificationChannel
from app.services.notifications.providers.mock import (
    MockEmailProvider,
    MockPushProvider,
    MockSmsProvider,
)
from app.services.notifications.retry_service import NotificationRetryService

logger = logging.getLogger("paylink.notification_retry")


def run() -> None:
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL environment variable is not set")
    engine = create_engine(database_url, pool_pre_ping=True)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    providers = {
        NotificationChannel.SMS: MockSmsProvider(),
        NotificationChannel.PUSH: MockPushProvider(),
        NotificationChannel.EMAIL: MockEmailProvider(),
    }
    service = NotificationRetryService(providers)
    interval = max(1, int(os.getenv("NOTIFICATION_RETRY_POLL_SECONDS", "10")))
    try:
        while True:
            try:
                with session_factory() as db:
                    result = service.process_due(db)
                if result.processed:
                    logger.info("Notification retry batch: %s", result)
            except Exception:
                logger.exception("Notification retry batch failed")
            time.sleep(interval)
    finally:
        engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    run()
