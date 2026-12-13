
"""Prevent updates and deletions of audit log records."""

from alembic import op

revision = "e2f6a9c1d438"
down_revision = "f3a9c2d7e641"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_audit_log_mutation()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION 'audit log records are immutable';
        END;
        $$ LANGUAGE plpgsql;
        """
    )

    op.execute(
        """
        CREATE TRIGGER trg_audit_log_prevent_update
        BEFORE UPDATE ON audit_log
        FOR EACH ROW
        EXECUTE FUNCTION prevent_audit_log_mutation();
        """
    )

    op.execute(
        """
        CREATE TRIGGER trg_audit_log_prevent_delete
        BEFORE DELETE ON audit_log
        FOR EACH ROW
        EXECUTE FUNCTION prevent_audit_log_mutation();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TRIGGER IF EXISTS trg_audit_log_prevent_update
        ON audit_log;
        """
    )

    op.execute(
        """
        DROP TRIGGER IF EXISTS trg_audit_log_prevent_delete
        ON audit_log;
        """
    )

    op.execute(
        """
        DROP FUNCTION IF EXISTS prevent_audit_log_mutation();
        """
    )
