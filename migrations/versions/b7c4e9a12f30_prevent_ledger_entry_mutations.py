
"""Prevent updates and deletions of ledger entries."""

from alembic import op

revision = "b7c4e9a12f30"
down_revision = "a84cb5b6d256"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_ledger_entry_mutation()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION 'ledger entries are immutable';
        END;
        $$ LANGUAGE plpgsql;
        """
    )

    op.execute(
        """
        CREATE TRIGGER trg_ledger_entry_prevent_update
        BEFORE UPDATE ON ledger_entry
        FOR EACH ROW
        EXECUTE FUNCTION prevent_ledger_entry_mutation();
        """
    )

    op.execute(
        """
        CREATE TRIGGER trg_ledger_entry_prevent_delete
        BEFORE DELETE ON ledger_entry
        FOR EACH ROW
        EXECUTE FUNCTION prevent_ledger_entry_mutation();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TRIGGER IF EXISTS trg_ledger_entry_prevent_update
        ON ledger_entry;
        """
    )

    op.execute(
        """
        DROP TRIGGER IF EXISTS trg_ledger_entry_prevent_delete
        ON ledger_entry;
        """
    )

    op.execute(
        """
        DROP FUNCTION IF EXISTS prevent_ledger_entry_mutation();
        """
    )
