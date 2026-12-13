
"""Fix audit log nullable columns

Revision ID: f3a9c2d7e641
Revises: 68c3ab08bb1e
"""

import sqlalchemy as sa
from alembic import op

revision = "f3a9c2d7e641"
down_revision = "68c3ab08bb1e"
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
