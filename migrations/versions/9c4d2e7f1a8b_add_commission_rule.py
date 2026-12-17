"""Add commission_rule table and seed the default agent commission rate.

Revision ID: 9c4d2e7f1a8b
Revises: a7c4e9b21f63

Note:
    Default per-service ``fee_rule`` and ``fee_tier`` rows depend on biller and
    service records created dynamically via the admin catalog API and are
    therefore seeded idempotently via ``python -m app.scripts.seed_fees``
    rather than inside this schema migration.
"""

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from alembic import op

revision = "9c4d2e7f1a8b"
down_revision = "a7c4e9b21f63"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "commission_rule",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("rate", sa.Numeric(6, 4), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    commission_rule = sa.table(
        "commission_rule",
        sa.column("id", sa.Uuid()),
        sa.column("rate", sa.Numeric(6, 4)),
        sa.column("effective_from", sa.Date()),
        sa.column("effective_to", sa.Date()),
        sa.column("is_active", sa.Boolean()),
    )

    connection = op.get_bind()
    default_rate = Decimal("0.4000")
    exists = connection.execute(
        sa.select(commission_rule.c.id)
        .where(
            commission_rule.c.rate == default_rate,
            commission_rule.c.is_active.is_(True),
        )
        .limit(1)
    ).first()

    if exists is None:
        egypt_today = (
            datetime.now(timezone.utc)
            .astimezone(ZoneInfo("Africa/Cairo"))
            .date()
        )
        op.bulk_insert(
            commission_rule,
            [
                {
                    "id": uuid.uuid4(),
                    "rate": default_rate,
                    "effective_from": egypt_today,
                    "effective_to": None,
                    "is_active": True,
                }
            ],
        )


def downgrade() -> None:
    op.drop_table("commission_rule")
