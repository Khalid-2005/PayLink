
"""Add missing positive ledger constraint."""

from alembic import op

revision = "a84cb5b6d256"
down_revision = "33d708402e3a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_check_constraint(
        "ck_ledger_amount_positive",
        "ledger_entry",
        "amount > 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_ledger_amount_positive",
        "ledger_entry",
        type_="check",
    )
