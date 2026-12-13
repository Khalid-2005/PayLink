
"""Preserve migration history after duplicate ledger constraint fix."""

revision = "a84cb5b6d256"
down_revision = "33d708402e3a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """The positive ledger constraint is created by an earlier migration."""
    pass


def downgrade() -> None:
    """The earlier migration owns removal of the constraint."""
    pass
