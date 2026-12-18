"""Add payment processing tables and columns for FR-8 through FR-13.

Revision ID: a7c4e9b21f63
Revises: e2f6a9c1d438
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a7c4e9b21f63"
down_revision = "e2f6a9c1d438"
branch_labels = None
depends_on = None


payment_status_enum = postgresql.ENUM(
    "Initiated",
    "FundsHeld",
    "Rejected",
    "SentToBiller",
    "Completed",
    "Failed",
    "Unknown",
    "Refunded",
    name="payment_status",
    create_type=False,
)


def upgrade() -> None:
    op.create_table(
        "bill_inquiry",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("reference", sa.String(length=100), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("biller_id", sa.Uuid(), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("input_values", sa.JSON(), nullable=False),
        sa.Column("bill_amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("fee_amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("total_amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("promotion_id", sa.Uuid(), nullable=True),
        sa.Column("biller_reference", sa.String(length=255), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "ACTIVE",
                "CONSUMED",
                "EXPIRED",
                "FAILED",
                name="bill_inquiry_status",
            ),
            nullable=False,
        ),
        sa.Column("raw_response", sa.JSON(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["biller_id"], ["biller.id"]),
        sa.ForeignKeyConstraint(["customer_id"], ["user_account.id"]),
        sa.ForeignKeyConstraint(["promotion_id"], ["promotion.id"]),
        sa.ForeignKeyConstraint(["service_id"], ["biller_service.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("reference"),
    )
    op.create_index(
        "ix_bill_inquiry_customer_id",
        "bill_inquiry",
        ["customer_id"],
        unique=False,
    )

    op.add_column(
        "payment",
        sa.Column("inquiry_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "payment",
        sa.Column("failure_reason", sa.String(length=500), nullable=True),
    )
    op.add_column(
        "payment",
        sa.Column("unknown_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "payment",
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_payment_inquiry_id",
        "payment",
        "bill_inquiry",
        ["inquiry_id"],
        ["id"],
    )
    op.create_unique_constraint(
        "uq_payment_inquiry_id",
        "payment",
        ["inquiry_id"],
    )
    op.create_index(
        "ix_payment_customer_id",
        "payment",
        ["customer_id"],
        unique=False,
    )
    op.create_index(
        "ix_payment_status",
        "payment",
        ["status"],
        unique=False,
    )
    op.create_index(
        "ix_payment_next_retry_at",
        "payment",
        ["next_retry_at"],
        unique=False,
    )

    op.create_table(
        "payment_status_history",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("from_status", payment_status_enum, nullable=True),
        sa.Column("to_status", payment_status_enum, nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("actor_role", sa.String(length=30), nullable=False),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["user_account.id"]),
        sa.ForeignKeyConstraint(["payment_id"], ["payment.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_payment_status_history_payment_id",
        "payment_status_history",
        ["payment_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_payment_status_history_payment_id",
        table_name="payment_status_history",
    )
    op.drop_table("payment_status_history")

    op.drop_index("ix_payment_next_retry_at", table_name="payment")
    op.drop_index("ix_payment_status", table_name="payment")
    op.drop_index("ix_payment_customer_id", table_name="payment")
    op.drop_constraint(
        "uq_payment_inquiry_id",
        "payment",
        type_="unique",
    )
    op.drop_constraint(
        "fk_payment_inquiry_id",
        "payment",
        type_="foreignkey",
    )
    op.drop_column("payment", "next_retry_at")
    op.drop_column("payment", "unknown_at")
    op.drop_column("payment", "failure_reason")
    op.drop_column("payment", "inquiry_id")

    op.drop_index(
        "ix_bill_inquiry_customer_id",
        table_name="bill_inquiry",
    )
    op.drop_table("bill_inquiry")
    sa.Enum(name="bill_inquiry_status").drop(op.get_bind(), checkfirst=True)
