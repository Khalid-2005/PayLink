"""store rendered notification payload for deterministic retries

Revision ID: 5f2c8a1d9e40
Revises: e2f6a9c1d438
"""
from alembic import op
import sqlalchemy as sa

revision = "5f2c8a1d9e40"
down_revision = "e2f6a9c1d438"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "notification_delivery_payload",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("notification_log_id", sa.Uuid(), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["notification_log_id"], ["notification_log.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("notification_log_id"),
    )


def downgrade() -> None:
    op.drop_table("notification_delivery_payload")
