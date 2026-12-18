"""Persist TopUpNet callback receipts for idempotent processing.

Revision ID: a1b2c3d4e5f6
Revises: f9c8d7e6b543
"""
import sqlalchemy as sa
from alembic import op

revision = "a1b2c3d4e5f6"
down_revision = "f9c8d7e6b543"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "topupnet_callback",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("callback_id", sa.String(length=100), nullable=False),
        sa.Column("payment_reference", sa.String(length=100), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duplicate_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("processing_result", sa.String(length=30), server_default="RECEIVED", nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("callback_id", name="uq_topupnet_callback_id"),
    )
    op.create_index("ix_topupnet_callback_payment_reference", "topupnet_callback", ["payment_reference"])


def downgrade() -> None:
    op.drop_index("ix_topupnet_callback_payment_reference", table_name="topupnet_callback")
    op.drop_table("topupnet_callback")
