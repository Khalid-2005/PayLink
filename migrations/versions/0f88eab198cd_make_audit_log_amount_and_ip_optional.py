
"""Make audit log amount and IP optional

Revision ID: 0f88eab198cd
Revises: d4e8a7c91b20
"""

import sqlalchemy as sa
from alembic import op

revision = "0f88eab198cd"
down_revision = "d4e8a7c91b20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "audit_log",
        "amount",
        existing_type=sa.Numeric(12, 2),
        nullable=True,
    )

    op.alter_column(
        "audit_log",
        "ip_address",
        existing_type=sa.String(length=45),
        nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "audit_log",
        "ip_address",
        existing_type=sa.String(length=45),
        nullable=False,
    )

    op.alter_column(
        "audit_log",
        "amount",
        existing_type=sa.Numeric(12, 2),
        nullable=False,
    )
