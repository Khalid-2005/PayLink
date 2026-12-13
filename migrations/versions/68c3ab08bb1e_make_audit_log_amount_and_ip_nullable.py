
"""Make audit log amount and IP nullable

Revision ID: 68c3ab08bb1e
Revises: 0f88eab198cd
"""

import sqlalchemy as sa
from alembic import op

revision = "68c3ab08bb1e"
down_revision = "0f88eab198cd"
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
