"""Add effective_from, effective_to, and created_at to limit_rule.

Revision ID: c5f1a9e24d10
Revises: b4e8c1d93f20
"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from alembic import op

revision = "c5f1a9e24d10"
down_revision = "b4e8c1d93f20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "limit_rule",
        sa.Column("effective_from", sa.Date(), nullable=True),
    )
    op.add_column(
        "limit_rule",
        sa.Column("effective_to", sa.Date(), nullable=True),
    )
    op.add_column(
        "limit_rule",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )

    egypt_today = (
        datetime.now(timezone.utc)
        .astimezone(ZoneInfo("Africa/Cairo"))
        .date()
    )
    limit_rule = sa.table(
        "limit_rule",
        sa.column("effective_from", sa.Date()),
    )
    op.execute(
        limit_rule.update()
        .where(limit_rule.c.effective_from.is_(None))
        .values(effective_from=egypt_today)
    )

    op.alter_column(
        "limit_rule",
        "effective_from",
        existing_type=sa.Date(),
        nullable=False,
    )


def downgrade() -> None:
    op.drop_column("limit_rule", "created_at")
    op.drop_column("limit_rule", "effective_to")
    op.drop_column("limit_rule", "effective_from")
