
import json
import logging
import os
import time
from uuid import UUID

import pika
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.notification_template import NotificationChannel
from app.services.notifications.notification_service import NotificationService
from app.services.notifications.providers.mock import (
    MockEmailProvider,
    MockPushProvider,
    MockSmsProvider,
)

logger = logging.getLogger("paylink.notification_consumer")

EXCHANGE = "paylink.events"
DLX = "paylink.events.dlx"
QUEUE = "paylink.payment.events"
DLQ = "paylink.payment.events.dlq"
MAX_RETRIES = 3


class InvalidPaymentEvent(ValueError):
    """An event that cannot be processed or retried successfully."""


def build_service() -> NotificationService:
    return NotificationService(
        {
            NotificationChannel.SMS: MockSmsProvider(),
            NotificationChannel.PUSH: MockPushProvider(),
            NotificationChannel.EMAIL: MockEmailProvider(),
        }
    )


def validate_event(
    event: dict,
    message_id: str | None,
    routing_key: str,
) -> tuple[UUID, UUID, UUID, str]:
    if not isinstance(event, dict):
        raise InvalidPaymentEvent("Event payload must be an object")

    if routing_key not in {"payment.completed", "payment.failed"}:
        raise InvalidPaymentEvent(
            f"Unsupported event type: {routing_key}"
        )

    if not message_id:
        raise InvalidPaymentEvent("Message ID is required")

    try:
        event_id = UUID(message_id)
        payment_id = UUID(event["payment_id"])
        customer_id = UUID(event["customer_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise InvalidPaymentEvent(
            "Event contains missing or invalid identifiers"
        ) from exc

    expected_status = (
        "Completed"
        if routing_key == "payment.completed"
        else "Failed"
    )

    if event.get("status") != expected_status:
        raise InvalidPaymentEvent(
            f"Event status does not match {routing_key}"
        )

    if not event.get("payment_reference"):
        raise InvalidPaymentEvent("Payment reference is required")

    if event.get("event_version") != 1:
        raise InvalidPaymentEvent("Unsupported event version")

    return event_id, payment_id, customer_id, expected_status


def publish_confirmed(
    channel,
    *,
    exchange: str,
    routing_key: str,
    body: bytes,
    properties: pika.BasicProperties,
) -> None:
    """Publish and wait for RabbitMQ publisher confirmation."""

    confirmed = channel.basic_publish(
        exchange=exchange,
        routing_key=routing_key,
        body=body,
        properties=properties,
        mandatory=True,
    )

    if confirmed is False:
        raise RuntimeError("RabbitMQ did not confirm republished event")


def publish_retry_or_dead_letter(
    channel,
    properties,
    body: bytes,
    routing_key: str,
    error: Exception,
) -> None:
    headers = dict(properties.headers or {})
    retries = int(headers.get("x-paylink-retries", 0))

    if retries >= MAX_RETRIES:
        target_exchange = DLX
        target_routing_key = "payment.dead"
        logger.error(
            "Event %s exhausted retries and is going to DLQ",
            properties.message_id,
        )
    else:
        retries += 1
        headers["x-paylink-retries"] = retries
        headers["x-paylink-last-error"] = str(error)[:500]
        target_exchange = EXCHANGE
        target_routing_key = routing_key

        logger.warning(
            "Retrying event %s, attempt %s/%s",
            properties.message_id,
            retries,
            MAX_RETRIES,
        )

    retry_properties = pika.BasicProperties(
        delivery_mode=2,
        content_type="application/json",
        content_encoding="utf-8",
        message_id=properties.message_id,
        type=routing_key,
        headers=headers,
        correlation_id=properties.correlation_id,
        timestamp=properties.timestamp,
    )

    publish_confirmed(
        channel,
        exchange=target_exchange,
        routing_key=target_routing_key,
        body=body,
        properties=retry_properties,
    )


def process_event(
    body: bytes,
    properties,
    routing_key: str,
    service: NotificationService,
    session_factory,
) -> None:
    try:
        event = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise InvalidPaymentEvent("Invalid event JSON") from exc

    event_id, payment_id, customer_id, status = validate_event(
        event,
        properties.message_id,
        routing_key,
    )

    template_code = (
        "PAYMENT_COMPLETED"
        if status == "Completed"
        else "PAYMENT_FAILED"
    )

    context = {
        "reference": event["payment_reference"],
        "amount": event.get("amount", ""),
        "status": status,
        "failure_reason": event.get("failure_reason") or "",
    }

    for destination in (
        NotificationChannel.SMS,
        NotificationChannel.PUSH,
    ):
        source_key = f"{event_id}:{destination.value}"

        with session_factory() as db:
            service.send(
                db,
                user_id=customer_id,
                channel=destination,
                template_code=template_code,
                locale=os.getenv("NOTIFICATION_LOCALE", "en"),
                context=context,
                payment_id=payment_id,
                source_event_key=source_key,
            )


def run() -> None:
    database_url = os.getenv("DATABASE_URL")
    rabbitmq_url = os.getenv("RABBITMQ_URL")

    if not database_url or not rabbitmq_url:
        raise RuntimeError(
            "DATABASE_URL and RABBITMQ_URL are required"
        )

    engine = create_engine(
        database_url,
        pool_pre_ping=True,
    )

    factory = sessionmaker(
        bind=engine,
        expire_on_commit=False,
    )

    service = build_service()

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

                # Enable publisher confirms for retry and DLQ publishing.
                channel.confirm_delivery()

                channel.basic_qos(prefetch_count=10)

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
                    routing_key="payment.dead",
                )

                channel.queue_declare(
                    queue=QUEUE,
                    durable=True,
                    arguments={
                        "x-dead-letter-exchange": DLX,
                        "x-dead-letter-routing-key": "payment.dead",
                    },
                )

                channel.queue_bind(
                    queue=QUEUE,
                    exchange=EXCHANGE,
                    routing_key="payment.*",
                )

                def handle(ch, method, properties, body):
                    routing_key = method.routing_key

                    try:
                        process_event(
                            body,
                            properties,
                            routing_key,
                            service,
                            factory,
                        )

                    except InvalidPaymentEvent as exc:
                        logger.error(
                            "Invalid event %s: %s",
                            properties.message_id,
                            exc,
                        )

                        try:
                            publish_confirmed(
                                ch,
                                exchange=DLX,
                                routing_key="payment.dead",
                                body=body,
                                properties=properties,
                            )
                            ch.basic_ack(
                                delivery_tag=method.delivery_tag
                            )
                        except Exception:
                            logger.exception(
                                "Could not move invalid event to DLQ"
                            )
                            ch.basic_nack(
                                delivery_tag=method.delivery_tag,
                                requeue=True,
                            )

                    except LookupError as exc:
                        # Missing user or notification template is not
                        # repaired by immediately retrying the same event.
                        logger.error(
                            "Permanent notification configuration error: %s",
                            exc,
                        )

                        try:
                            publish_confirmed(
                                ch,
                                exchange=DLX,
                                routing_key="payment.dead",
                                body=body,
                                properties=properties,
                            )
                            ch.basic_ack(
                                delivery_tag=method.delivery_tag
                            )
                        except Exception:
                            logger.exception("DLQ publish failed")
                            ch.basic_nack(
                                delivery_tag=method.delivery_tag,
                                requeue=True,
                            )

                    except Exception as exc:
                        logger.exception(
                            "Notification event processing failed"
                        )

                        try:
                            publish_retry_or_dead_letter(
                                ch,
                                properties,
                                body,
                                routing_key,
                                exc,
                            )
                            # ACK only after confirmed republishing.
                            ch.basic_ack(
                                delivery_tag=method.delivery_tag
                            )
                        except Exception:
                            logger.exception(
                                "Retry/DLQ publish failed; requeueing original"
                            )
                            ch.basic_nack(
                                delivery_tag=method.delivery_tag,
                                requeue=True,
                            )

                    else:
                        ch.basic_ack(
                            delivery_tag=method.delivery_tag
                        )

                channel.basic_consume(
                    queue=QUEUE,
                    on_message_callback=handle,
                )

                logger.info("Notification consumer started")
                channel.start_consuming()

            except KeyboardInterrupt:
                logger.info("Notification consumer stopping")
                break

            except Exception:
                logger.exception(
                    "Notification consumer connection failed"
                )
                time.sleep(5)

            finally:
                if connection is not None and connection.is_open:
                    connection.close()

    finally:
        engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO")
    )
    run()
