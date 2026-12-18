"""Create transactional outbox events table.

Revision ID: d7e6b8c4a291
Revises: 5f2c8a1d9e40, c5f1a9e24d10
"""

import sqlalchemy as sa
from alembic import op

revision = "d7e6b8c4a291"
down_revision = ("5f2c8a1d9e40", "c5f1a9e24d10")
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # Create the outbox table only when it does not already exist.
    if not inspector.has_table("outbox_event"):
        op.create_table(
            "outbox_event",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("event_key", sa.String(255), nullable=False),
            sa.Column("event_type", sa.String(100), nullable=False),
            sa.Column("aggregate_type", sa.String(100), nullable=False),
            sa.Column("aggregate_id", sa.Uuid(), nullable=False),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column(
                "attempts",
                sa.Integer(),
                server_default="0",
                nullable=False,
            ),
            sa.Column(
                "available_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "published_at",
                sa.DateTime(timezone=True),
                nullable=True,
            ),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "event_key",
                name="uq_outbox_event_event_key",
            ),
        )
    else:
        # Validate an existing table before adopting it.
        inspector = sa.inspect(bind)
        existing_columns = {
            column["name"] for column in inspector.get_columns("outbox_event")
        }

        required_columns = {
            "id",
            "event_key",
            "event_type",
            "aggregate_type",
            "aggregate_id",
            "payload",
            "attempts",
            "available_at",
            "published_at",
            "last_error",
            "created_at",
        }

        missing_columns = required_columns - existing_columns

        if missing_columns:
            raise RuntimeError(
                "Existing outbox_event table is incomplete. "
                f"Missing columns: {sorted(missing_columns)}"
            )

        unique_constraints = inspector.get_unique_constraints("outbox_event")

        unique_indexes = inspector.get_indexes("outbox_event")

        event_key_is_unique = any(
            constraint.get("column_names") == ["event_key"]
            for constraint in unique_constraints
        ) or any(
            index.get("column_names") == ["event_key"] and index.get("unique")
            for index in unique_indexes
        )

        if not event_key_is_unique:
            op.create_unique_constraint(
                "uq_outbox_event_event_key",
                "outbox_event",
                ["event_key"],
            )

    # Create the pending-event index only when missing.
    inspector = sa.inspect(bind)

    existing_indexes = {
        index["name"] for index in inspector.get_indexes("outbox_event")
    }

    if "ix_outbox_event_pending" not in existing_indexes:
        op.create_index(
            "ix_outbox_event_pending",
            "outbox_event",
            ["published_at", "available_at", "created_at"],
        )

    # Add notification idempotency key only when missing.
    inspector = sa.inspect(bind)

    notification_columns = {
        column["name"] for column in inspector.get_columns("notification_log")
    }

    if "source_event_key" not in notification_columns:
        op.add_column(
            "notification_log",
            sa.Column(
                "source_event_key",
                sa.String(255),
                nullable=True,
            ),
        )

    # Add uniqueness only when no equivalent constraint/index exists.
    inspector = sa.inspect(bind)

    notification_unique_constraints = inspector.get_unique_constraints(
        "notification_log"
    )

    notification_unique_indexes = inspector.get_indexes("notification_log")

    source_key_is_unique = any(
        constraint.get("column_names") == ["source_event_key"]
        for constraint in notification_unique_constraints
    ) or any(
        index.get("column_names") == ["source_event_key"] and index.get("unique")
        for index in notification_unique_indexes
    )

    if not source_key_is_unique:
        op.create_unique_constraint(
            "uq_notification_log_source_event_key",
            "notification_log",
            ["source_event_key"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if inspector.has_table("notification_log"):
        columns = {
            column["name"] for column in inspector.get_columns("notification_log")
        }

        if "source_event_key" in columns:
            constraints = inspector.get_unique_constraints("notification_log")

            for constraint in constraints:
                if constraint.get("column_names") == ["source_event_key"]:
                    op.drop_constraint(
                        constraint["name"],
                        "notification_log",
                        type_="unique",
                    )
                    break

            op.drop_column(
                "notification_log",
                "source_event_key",
            )

    if inspector.has_table("outbox_event"):
        indexes = {index["name"] for index in inspector.get_indexes("outbox_event")}

        if "ix_outbox_event_pending" in indexes:
            op.drop_index(
                "ix_outbox_event_pending",
                table_name="outbox_event",
            )

        op.drop_table("outbox_event")
