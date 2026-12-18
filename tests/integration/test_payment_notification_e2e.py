import os
import uuid
from datetime import date
from decimal import Decimal

import pika
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.integrations.billers.base import (
    BillerInquiryResult,
    BillerPaymentResult,
)
from app.models.biller import Biller, BillerCategory
from app.models.biller_service import BillerService
from app.models.fee_rule import FeeRule, FeeType
from app.models.ledger import (
    AccountType,
    LedgerDirection,
    LedgerEntry,
    LedgerEntryType,
    ReferenceType,
)
from app.models.notification_log import NotificationLog, NotificationStatus
from app.models.notification_template import NotificationChannel
from app.models.outbox_event import OutboxEvent
from app.models.service_input_field import InputDataType, ServiceInputField
from app.models.user import UserAccount, UserRole
from app.models.wallet import Wallet, WalletStatus
from app.services import payment_service
from app.services.events.rabbitmq_publisher import RabbitMQPublisher
from app.services.notifications.notification_service import NotificationService
from app.services.notifications.providers.mock import (
    MockPushProvider,
    MockSmsProvider,
)
from app.workers.notification_event_consumer import process_event
from app.workers.outbox_publisher_worker import process_batch


class E2EAdapter:
    def inquire(self, request):
        return BillerInquiryResult(
            bill_amount=Decimal("100.00"),
            biller_reference="E2E-BILL-001",
            raw={"status": "OK"},
        )

    def pay(self, request):
        return BillerPaymentResult(
            outcome="COMPLETED",
            biller_reference="E2E-PAY-001",
            raw={"status": "PAID"},
        )


class E2EGateway:
    def __init__(self):
        self.adapter = E2EAdapter()

    def get_adapter(self, biller):
        return self.adapter


def test_payment_outbox_rabbitmq_notification_e2e():
    database_url = os.getenv("PAYLINK_E2E_DATABASE_URL")
    rabbitmq_url = os.getenv("RABBITMQ_URL")

    if not database_url or not rabbitmq_url:
        pytest.skip("E2E database and RabbitMQ URLs are required")

    engine = create_engine(
        database_url,
        pool_pre_ping=True,
    )

    SessionLocal = sessionmaker(
        bind=engine,
        expire_on_commit=False,
    )

    publisher = RabbitMQPublisher(rabbitmq_url)
    connection = None

    unique = uuid.uuid4().hex
    event_id = None

    try:
        # 1. Create isolated customer, wallet, biller and service.
        with SessionLocal() as db:
            customer = UserAccount(
                full_name="E2E Payment Customer",
                phone_number=f"010{unique[:8]}",
                email=f"e2e-{unique}@example.com",
                national_id=unique[:14],
                role=UserRole.CUSTOMER,
                is_active=True,
                is_blocked=False,
            )
            db.add(customer)
            db.flush()

            wallet = Wallet(
                user_id=customer.id,
                currency="EGP",
                status=WalletStatus.ACTIVE,
            )
            db.add(wallet)
            db.flush()

            biller = Biller(
                code=f"E2E-{unique[:8]}",
                name="E2E Electricity",
                category=BillerCategory.ELECTRICITY,
                is_active=True,
            )
            db.add(biller)
            db.flush()

            service = BillerService(
                biller_id=biller.id,
                code=f"E2E-SVC-{unique[:8]}",
                name="E2E Test Service",
                min_amount=Decimal("5.00"),
                max_amount=Decimal("10000.00"),
                is_active=True,
            )
            db.add(service)
            db.flush()

            db.add(
                ServiceInputField(
                    service_id=service.id,
                    field_key="meter_number",
                    label="Meter Number",
                    data_type=InputDataType.METER,
                    is_required=True,
                    display_order=1,
                )
            )

            db.add(
                FeeRule(
                    service_id=service.id,
                    fee_type=FeeType.FIXED,
                    fixed_amount=Decimal("0.00"),
                    effective_from=date(2000, 1, 1),
                    effective_to=None,
                    is_active=True,
                )
            )

            topup_reference = uuid.uuid4()

            db.add(
                LedgerEntry(
                    entry_group_id=topup_reference,
                    wallet_id=wallet.id,
                    hold_id=None,
                    account_type=AccountType.USER_WALLET,
                    entry_type=LedgerEntryType.TOPUP,
                    direction=LedgerDirection.CREDIT,
                    amount=Decimal("500.00"),
                    running_balance=Decimal("500.00"),
                    reference_type=ReferenceType.TOPUP,
                    reference_id=topup_reference,
                    idempotency_key=f"e2e-topup-{unique}",
                )
            )

            db.commit()

            customer_id = customer.id
            service_id = service.id

        gateway = E2EGateway()

        # 2. Create bill inquiry using the real payment service.
        with SessionLocal() as db:
            customer = db.get(UserAccount, customer_id)

            inquiry = payment_service.create_bill_inquiry(
                db,
                customer=customer,
                service_id=service_id,
                input_values={
                    "meter_number": f"M-{unique[:8]}",
                },
                gateway=gateway,
            )

        # 3. Execute the actual payment lifecycle.
        with SessionLocal() as db:
            customer = db.get(UserAccount, customer_id)

            result = payment_service.create_payment(
                db,
                customer=customer,
                inquiry_reference=inquiry["reference"],
                idempotency_key=f"e2e-payment-{unique}",
                gateway=gateway,
            )

            assert result["status"] == "Completed"

            payment_id = result["id"]

        # 4. Verify the committed outbox event.
        with SessionLocal() as db:
            event = db.scalar(
                select(OutboxEvent).where(
                    OutboxEvent.aggregate_id == payment_id,
                    OutboxEvent.event_type == "payment.completed",
                )
            )

            assert event is not None
            assert event.published_at is None

            event_id = event.id

        # 5. Connect to the real RabbitMQ broker.
        publisher.connect()

        connection = pika.BlockingConnection(pika.URLParameters(rabbitmq_url))

        channel = connection.channel()

        # Ensure the test does not consume an unrelated old message.
        queue_info = channel.queue_declare(
            queue="paylink.payment.events",
            passive=True,
        )

        assert queue_info.method.message_count == 0, (
            "Payment queue must be empty before the isolated E2E test"
        )

        # 6. Publish exactly the test event from PostgreSQL.
        with SessionLocal() as db:
            published = process_batch(
                db,
                publisher,
                batch_size=1,
            )

        assert published == 1

        # 7. Retrieve the message published by the Outbox Publisher.
        method, properties, body = channel.basic_get(
            queue="paylink.payment.events",
            auto_ack=False,
        )

        assert method is not None
        assert properties.message_id == str(event_id)
        assert method.routing_key == "payment.completed"

        # 8. Process using the actual NotificationService.
        notification_service = NotificationService(
            {
                NotificationChannel.SMS: MockSmsProvider(),
                NotificationChannel.PUSH: MockPushProvider(),
            }
        )

        process_event(
            body,
            properties,
            method.routing_key,
            notification_service,
            SessionLocal,
        )

        # ACK only after successful processing.
        channel.basic_ack(
            delivery_tag=method.delivery_tag,
        )

        # 9. Replay the same event to verify notification idempotency.
        process_event(
            body,
            properties,
            method.routing_key,
            notification_service,
            SessionLocal,
        )

        # 10. Verify exactly one SMS and one PUSH notification.
        with SessionLocal() as db:
            logs = db.scalars(
                select(NotificationLog).where(
                    NotificationLog.source_event_key.in_(
                        [
                            f"{event_id}:SMS",
                            f"{event_id}:PUSH",
                        ]
                    )
                )
            ).all()

            assert len(logs) == 2

            assert {log.channel for log in logs} == {
                NotificationChannel.SMS,
                NotificationChannel.PUSH,
            }

            assert all(log.status == NotificationStatus.SENT for log in logs)

            saved_event = db.get(OutboxEvent, event_id)

            assert saved_event is not None
            assert saved_event.published_at is not None

    finally:
        if connection is not None and connection.is_open:
            connection.close()

        publisher.close()
        engine.dispose()
