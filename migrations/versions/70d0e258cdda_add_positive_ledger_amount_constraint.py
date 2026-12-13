
"""add positive ledger amount constraint

Revision ID: 70d0e258cdda
Revises: 65c94d6f819e
"""

from alembic import op


revision = "70d0e258cdda"
down_revision = "65c94d6f819e"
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
