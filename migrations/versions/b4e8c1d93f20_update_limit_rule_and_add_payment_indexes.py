"""Update limit_rule for verification-level/global limits and add payment indexes.

Revision ID: b4e8c1d93f20
Revises: 9c4d2e7f1a8b
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "b4e8c1d93f20"
down_revision = "9c4d2e7f1a8b"
branch_labels = None
depends_on = None


verification_level_enum = postgresql.ENUM(
    "BASIC",
    "VERIFIED",
    name="verification_level",
    create_type=False,
)


def upgrade() -> None:
    op.alter_column(
        "limit_rule",
        "service_id",
        existing_type=sa.Uuid(),
        nullable=True,
    )
    op.add_column(
        "limit_rule",
        sa.Column(
            "min_single_payment",
            sa.Numeric(12, 2),
            server_default="5.00",
            nullable=False,
        ),
    )
    op.add_column(
        "limit_rule",
        sa.Column(
            "verification_level",
            verification_level_enum,
            nullable=True,
        ),
    )

    op.create_index(
        "ix_payment_customer_id_created_at",
        "payment",
        ["customer_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_payment_customer_id_status_completed_at",
        "payment",
        ["customer_id", "status", "completed_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_payment_customer_id_status_completed_at",
        table_name="payment",
    )
    op.drop_index(
        "ix_payment_customer_id_created_at",
        table_name="payment",
    )

    op.drop_column("limit_rule", "verification_level")
    op.drop_column("limit_rule", "min_single_payment")
    op.alter_column(
        "limit_rule",
        "service_id",
        existing_type=sa.Uuid(),
        nullable=False,
    )
