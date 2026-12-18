
"""Repair notification event idempotency schema.

Revision ID: e8b7c6d5a432
Revises: d7e6b8c4a291
"""

import sqlalchemy as sa
from alembic import op

revision = "e8b7c6d5a432"
down_revision = "d7e6b8c4a291"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    columns = {
        column["name"]
        for column in inspector.get_columns("notification_log")
    }

    if "source_event_key" not in columns:
        op.add_column(
            "notification_log",
            sa.Column("source_event_key", sa.String(255), nullable=True),
        )

    inspector = sa.inspect(bind)

    constraints = inspector.get_unique_constraints("notification_log")
    indexes = inspector.get_indexes("notification_log")

    already_unique = any(
        item.get("column_names") == ["source_event_key"]
        for item in constraints
    ) or any(
        item.get("column_names") == ["source_event_key"]
        and item.get("unique")
        for item in indexes
    )

    if not already_unique:
        op.create_unique_constraint(
            "uq_notification_log_source_event_key",
            "notification_log",
            ["source_event_key"],
        )


def downgrade() -> None:
    op.drop_constraint(
        "uq_notification_log_source_event_key",
        "notification_log",
        type_="unique",
    )
    op.drop_column("notification_log", "source_event_key")
