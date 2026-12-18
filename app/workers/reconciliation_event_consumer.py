import json
import logging
import os
import time
from datetime import date
from io import StringIO
from uuid import UUID

import pika
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.models.reconciliation_report import ReconciliationReport
from app.models.settlement_file import SettlementFile
from app.services.reconciliation.csv_parser import SettlementCSVParser
from app.services.reconciliation.reconciliation_service import (
    ReconciliationService,
)

logger = logging.getLogger("paylink.reconciliation_consumer")

EXCHANGE = "paylink.events"
DLX = "paylink.events.dlx"

QUEUE = "paylink.reconciliation.events"
DLQ = "paylink.reconciliation.events.dlq"

ROUTING_KEY = "reconciliation.requested"
DLQ_ROUTING_KEY = "reconciliation.dead"

RETRY_QUEUE_PREFIX = "paylink.reconciliation.retry"
MAX_RETRIES = 3
RETRY_DELAYS_SECONDS = (2, 4, 8)
MAX_CSV_BYTES = 5_000_000


class InvalidReconciliationEvent(ValueError):
    """Event cannot be processed because its payload is invalid."""


def validate_event(event: dict) -> tuple[UUID, UUID, date, str, str]:
    if not isinstance(event, dict):
        raise InvalidReconciliationEvent("Event must be a JSON object")

    required = (
        "event_id",
        "biller_id",
        "file_name",
        "settlement_date",
        "csv_content",
    )

    if any(key not in event or event[key] is None for key in required):
        raise InvalidReconciliationEvent(
            "Reconciliation event is missing required fields"
        )

    try:
        event_id = UUID(str(event["event_id"]))
        biller_id = UUID(str(event["biller_id"]))
        settlement_date = date.fromisoformat(event["settlement_date"])
    except (TypeError, ValueError) as exc:
        raise InvalidReconciliationEvent(
            "Invalid reconciliation event identifiers or date"
        ) from exc

    file_name = event["file_name"]
    csv_content = event["csv_content"]

    if not isinstance(file_name, str) or not file_name.strip() or len(file_name) > 255:
        raise InvalidReconciliationEvent("Invalid settlement file name")

    if (
        not isinstance(csv_content, str)
        or not csv_content.strip()
        or len(csv_content.encode("utf-8")) > MAX_CSV_BYTES
    ):
        raise InvalidReconciliationEvent("CSV content is empty or exceeds 5 MB")

    # Validate CSV before attempting database processing.
    try:
        rows = SettlementCSVParser().parse(StringIO(csv_content))
    except ValueError as exc:
        raise InvalidReconciliationEvent(f"Invalid settlement CSV: {exc}") from exc

    if not rows:
        raise InvalidReconciliationEvent("Settlement CSV contains no data rows")

    return (
        event_id,
        biller_id,
        settlement_date,
        file_name,
        csv_content,
    )


def process_reconciliation_event(
    body: bytes,
    session_factory,
) -> None:
    try:
        event = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise InvalidReconciliationEvent("Invalid event JSON") from exc

    (
        event_id,
        biller_id,
        settlement_date,
        file_name,
        csv_content,
    ) = validate_event(event)

    with session_factory() as db:
        existing = db.scalar(
            select(SettlementFile).where(
                SettlementFile.biller_id == biller_id,
                SettlementFile.file_name == file_name,
                SettlementFile.settlement_date == settlement_date,
            )
        )

        if existing is not None:
            report = db.scalar(
                select(ReconciliationReport).where(
                    ReconciliationReport.settlement_file_id == existing.id
                )
            )

            if report is not None:
                logger.info(
                    "Reconciliation event %s already completed",
                    event_id,
                )
                return

            raise RuntimeError("Settlement file exists without a reconciliation report")

        ReconciliationService().reconcile(
            db=db,
            biller_id=biller_id,
            file_name=file_name,
            settlement_date=settlement_date,
            source=StringIO(csv_content),
        )

    logger.info(
        "Reconciliation completed: event=%s file=%s",
        event_id,
        file_name,
    )


def declare_topology(channel) -> None:
    channel.exchange_declare(
        exchange=EXCHANGE,
        exchange_type="topic",
        durable=True,
    )

    channel.exchange_declare(
        exchange=DLX,
        exchange_type="direct",
        durable=True,
    )

    channel.queue_declare(
        queue=DLQ,
        durable=True,
    )

    channel.queue_bind(
        queue=DLQ,
        exchange=DLX,
        routing_key=DLQ_ROUTING_KEY,
    )

    channel.queue_declare(
        queue=QUEUE,
        durable=True,
        arguments={
            "x-dead-letter-exchange": DLX,
            "x-dead-letter-routing-key": DLQ_ROUTING_KEY,
        },
    )

    channel.queue_bind(
        queue=QUEUE,
        exchange=EXCHANGE,
        routing_key=ROUTING_KEY,
    )

    # Dedicated delayed retry queues.
    # Expired messages return to the original reconciliation queue.
    for delay in RETRY_DELAYS_SECONDS:
        retry_queue = f"{RETRY_QUEUE_PREFIX}.{delay}"

        channel.queue_declare(
            queue=retry_queue,
            durable=True,
            arguments={
                "x-message-ttl": delay * 1000,
                "x-dead-letter-exchange": EXCHANGE,
                "x-dead-letter-routing-key": ROUTING_KEY,
            },
        )


def publish_confirmed(
    channel,
    *,
    exchange: str,
    routing_key: str,
    body: bytes,
    properties,
) -> None:
    confirmed = channel.basic_publish(
        exchange=exchange,
        routing_key=routing_key,
        body=body,
        properties=properties,
        mandatory=True,
    )

    if confirmed is False:
        raise RuntimeError("RabbitMQ did not confirm message publication")


def publish_retry_or_dead_letter(
    channel,
    properties,
    body: bytes,
    error: Exception,
) -> None:
    headers = dict(properties.headers or {})
    retries = int(headers.get("x-paylink-retries", 0))

    if retries >= MAX_RETRIES:
        retry_properties = pika.BasicProperties(
            delivery_mode=2,
            content_type="application/json",
            message_id=properties.message_id,
            type=ROUTING_KEY,
            headers=headers,
        )

        publish_confirmed(
            channel,
            exchange=DLX,
            routing_key=DLQ_ROUTING_KEY,
            body=body,
            properties=retry_properties,
        )

        logger.error(
            "Event %s moved to DLQ after %s retries",
            properties.message_id,
            retries,
        )
        return

    retries += 1
    delay = RETRY_DELAYS_SECONDS[retries - 1]

    headers["x-paylink-retries"] = retries
    headers["x-paylink-last-error"] = str(error)[:500]

    retry_properties = pika.BasicProperties(
        delivery_mode=2,
        content_type="application/json",
        message_id=properties.message_id,
        type=ROUTING_KEY,
        headers=headers,
    )

    retry_queue = f"{RETRY_QUEUE_PREFIX}.{delay}"

    publish_confirmed(
        channel,
        exchange="",
        routing_key=retry_queue,
        body=body,
        properties=retry_properties,
    )

    logger.warning(
        "Event %s scheduled for retry %s/%s in %s seconds",
        properties.message_id,
        retries,
        MAX_RETRIES,
        delay,
    )


def run() -> None:
    database_url = os.getenv("DATABASE_URL")
    rabbitmq_url = os.getenv("RABBITMQ_URL")

    if not database_url or not rabbitmq_url:
        raise RuntimeError("DATABASE_URL and RABBITMQ_URL are required")

    engine = create_engine(
        database_url,
        pool_pre_ping=True,
    )

    factory = sessionmaker(
        bind=engine,
        expire_on_commit=False,
    )

    params = pika.URLParameters(rabbitmq_url)
    params.connection_attempts = 5
    params.retry_delay = 2
    params.socket_timeout = 5
    params.blocked_connection_timeout = 10

    try:
        while True:
            connection = None

            try:
                connection = pika.BlockingConnection(params)
                channel = connection.channel()

                channel.confirm_delivery()
                channel.basic_qos(prefetch_count=5)

                declare_topology(channel)

                def handle(ch, method, properties, body):
                    try:
                        process_reconciliation_event(
                            body,
                            factory,
                        )

                    except InvalidReconciliationEvent as exc:
                        logger.error(
                            "Invalid event %s: %s",
                            properties.message_id,
                            exc,
                        )

                        try:
                            retry_properties = pika.BasicProperties(
                                delivery_mode=2,
                                content_type="application/json",
                                message_id=properties.message_id,
                                type=ROUTING_KEY,
                            )

                            publish_confirmed(
                                ch,
                                exchange=DLX,
                                routing_key=DLQ_ROUTING_KEY,
                                body=body,
                                properties=retry_properties,
                            )

                            ch.basic_ack(delivery_tag=method.delivery_tag)

                        except Exception:
                            logger.exception("Could not publish invalid event to DLQ")

                            ch.basic_nack(
                                delivery_tag=method.delivery_tag,
                                requeue=True,
                            )

                    except Exception as exc:
                        logger.exception("Reconciliation processing failed")

                        try:
                            publish_retry_or_dead_letter(
                                ch,
                                properties,
                                body,
                                exc,
                            )

                            # ACK original only after retry/DLQ is confirmed.
                            ch.basic_ack(delivery_tag=method.delivery_tag)

                        except Exception:
                            logger.exception(
                                "Retry publication failed; requeueing original"
                            )

                            ch.basic_nack(
                                delivery_tag=method.delivery_tag,
                                requeue=True,
                            )

                    else:
                        ch.basic_ack(delivery_tag=method.delivery_tag)

                channel.basic_consume(
                    queue=QUEUE,
                    on_message_callback=handle,
                )

                logger.info("Reconciliation consumer started")

                channel.start_consuming()

            except KeyboardInterrupt:
                logger.info("Reconciliation consumer stopping")
                break

            except Exception:
                logger.exception("Reconciliation consumer connection failed")
                time.sleep(5)

            finally:
                if connection is not None and connection.is_open:
                    connection.close()

    finally:
        engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    run()
