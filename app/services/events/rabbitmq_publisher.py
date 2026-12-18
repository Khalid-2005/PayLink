
import json
import os
import uuid

import pika


class RabbitMQPublisher:
    EXCHANGE = "paylink.events"
    DEAD_LETTER_EXCHANGE = "paylink.events.dlx"

    PAYMENT_QUEUE = "paylink.payment.events"
    PAYMENT_DLQ = "paylink.payment.events.dlq"

    RECONCILIATION_QUEUE = "paylink.reconciliation.events"
    RECONCILIATION_DLQ = "paylink.reconciliation.events.dlq"

    def __init__(self, url: str | None = None) -> None:
        self.url = url or os.getenv(
            "RABBITMQ_URL",
            "amqp://paylink:paylink_dev@localhost:5672/%2F",
        )
        self.connection = None
        self.channel = None

    def connect(self) -> None:
        if (
            self.connection is not None
            and self.connection.is_open
            and self.channel is not None
            and self.channel.is_open
        ):
            return

        self.close()

        params = pika.URLParameters(self.url)
        params.connection_attempts = 3
        params.retry_delay = 2
        params.socket_timeout = 5
        params.blocked_connection_timeout = 10

        self.connection = pika.BlockingConnection(params)
        self.channel = self.connection.channel()

        # Publisher confirms: do not mark an event published
        # unless RabbitMQ confirms receiving it.
        self.channel.confirm_delivery()

        self.channel.exchange_declare(
            exchange=self.EXCHANGE,
            exchange_type="topic",
            durable=True,
        )

        self.channel.exchange_declare(
            exchange=self.DEAD_LETTER_EXCHANGE,
            exchange_type="direct",
            durable=True,
        )

        # Payment dead-letter queue.
        self.channel.queue_declare(
            queue=self.PAYMENT_DLQ,
            durable=True,
        )

        self.channel.queue_bind(
            queue=self.PAYMENT_DLQ,
            exchange=self.DEAD_LETTER_EXCHANGE,
            routing_key="payment.dead",
        )

        # Payment events queue.
        self.channel.queue_declare(
            queue=self.PAYMENT_QUEUE,
            durable=True,
            arguments={
                "x-dead-letter-exchange": self.DEAD_LETTER_EXCHANGE,
                "x-dead-letter-routing-key": "payment.dead",
            },
        )

        self.channel.queue_bind(
            queue=self.PAYMENT_QUEUE,
            exchange=self.EXCHANGE,
            routing_key="payment.*",
        )

        # Reconciliation dead-letter queue.
        self.channel.queue_declare(
            queue=self.RECONCILIATION_DLQ,
            durable=True,
        )

        self.channel.queue_bind(
            queue=self.RECONCILIATION_DLQ,
            exchange=self.DEAD_LETTER_EXCHANGE,
            routing_key="reconciliation.dead",
        )

        # Reconciliation events queue.
        self.channel.queue_declare(
            queue=self.RECONCILIATION_QUEUE,
            durable=True,
            arguments={
                "x-dead-letter-exchange": self.DEAD_LETTER_EXCHANGE,
                "x-dead-letter-routing-key": "reconciliation.dead",
            },
        )

        self.channel.queue_bind(
            queue=self.RECONCILIATION_QUEUE,
            exchange=self.EXCHANGE,
            routing_key="reconciliation.requested",
        )

    def publish(
        self,
        event_id: uuid.UUID,
        event_type: str,
        payload: dict,
    ) -> None:
        self.connect()

        if event_type not in {
            "payment.completed",
            "payment.failed",
            "reconciliation.requested",
        }:
            raise ValueError(f"Unsupported event type: {event_type}")

        body = json.dumps(
            payload,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")

        confirmed = self.channel.basic_publish(
            exchange=self.EXCHANGE,
            routing_key=event_type,
            body=body,
            properties=pika.BasicProperties(
                delivery_mode=2,
                content_type="application/json",
                content_encoding="utf-8",
                message_id=str(event_id),
                type=event_type,
                headers={
                    "event_id": str(event_id),
                    "event_version": payload.get("event_version", 1),
                },
            ),
            mandatory=True,
        )

        if confirmed is False:
            raise RuntimeError(
                f"RabbitMQ did not confirm event {event_id}"
            )

    def close(self) -> None:
        if (
            self.channel is not None
            and self.channel.is_open
        ):
            self.channel.close()

        if (
            self.connection is not None
            and self.connection.is_open
        ):
            self.connection.close()

        self.channel = None
        self.connection = None
