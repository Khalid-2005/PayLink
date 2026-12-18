"""Seed payment notification templates.

Revision ID: f9c8d7e6b543
Revises: e8b7c6d5a432
"""

import uuid

import sqlalchemy as sa
from alembic import op

revision = "f9c8d7e6b543"
down_revision = "e8b7c6d5a432"
branch_labels = None
depends_on = None


TEMPLATES = [
    {
        "id": "f9c8d7e6-b543-4000-8000-000000000001",
        "code": "PAYMENT_COMPLETED",
        "channel": "SMS",
        "locale": "en",
        "subject": None,
        "body": (
            "Your payment {reference} was completed successfully. Amount: {amount}."
        ),
    },
    {
        "id": "f9c8d7e6-b543-4000-8000-000000000002",
        "code": "PAYMENT_COMPLETED",
        "channel": "PUSH",
        "locale": "en",
        "subject": "Payment completed",
        "body": (
            "Your payment {reference} was completed successfully. Amount: {amount}."
        ),
    },
    {
        "id": "f9c8d7e6-b543-4000-8000-000000000003",
        "code": "PAYMENT_FAILED",
        "channel": "SMS",
        "locale": "en",
        "subject": None,
        "body": (
            "Your payment {reference} could not be completed. Reason: {failure_reason}."
        ),
    },
    {
        "id": "f9c8d7e6-b543-4000-8000-000000000004",
        "code": "PAYMENT_FAILED",
        "channel": "PUSH",
        "locale": "en",
        "subject": "Payment unsuccessful",
        "body": (
            "Your payment {reference} could not be completed. Reason: {failure_reason}."
        ),
    },
]


def upgrade() -> None:
    bind = op.get_bind()

    for item in TEMPLATES:
        bind.execute(
            sa.text(
                """
                INSERT INTO notification_template
                    (id, code, channel, locale, subject, body, is_active)
                VALUES
                    (:id, :code, CAST(:channel AS notification_channel),
                     :locale, :subject, :body, TRUE)
                ON CONFLICT (code, channel, locale) DO NOTHING
                """
            ),
            {
                **item,
                "id": uuid.UUID(item["id"]),
            },
        )


def downgrade() -> None:
    bind = op.get_bind()

    ids = [uuid.UUID(item["id"]) for item in TEMPLATES]

    bind.execute(
        sa.text("DELETE FROM notification_template WHERE id = ANY(:ids)"),
        {"ids": ids},
    )
