"""add missing positive ledger constraint

Revision ID: 33d708402e3a
Revises: 70d0e258cdda
Create Date: 2026-12-12 03:47:13.513842

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '33d708402e3a'
down_revision: Union[str, Sequence[str], None] = '70d0e258cdda'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
