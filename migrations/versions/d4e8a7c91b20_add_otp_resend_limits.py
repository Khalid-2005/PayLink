
"""Add OTP resend cooldown and resend limit tracking."""

import sqlalchemy as sa
from alembic import op


revision = "d4e8a7c91b20"
down_revision = "c91f4a2d8e61"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "otp_verification",
        sa.Column(
            "resend_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )

    op.add_column(
        "otp_verification",
        sa.Column(
            "last_sent_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )

    # Existing OTP records use their creation time as the
    # most recent send time.
    op.execute(
        "UPDATE otp_verification "
        "SET last_sent_at = created_at "
        "WHERE last_sent_at IS NULL"
    )

    op.alter_column(
        "otp_verification",
        "last_sent_at",
        existing_type=sa.DateTime(timezone=True),
        nullable=False,
    )

    op.create_check_constraint(
        "ck_otp_resend_count_range",
        "otp_verification",
        "resend_count >= 0 AND resend_count <= 3",
    )


def downgrade():
    op.drop_constraint(
        "ck_otp_resend_count_range",
        "otp_verification",
        type_="check",
    )

    op.drop_column("otp_verification", "last_sent_at")
    op.drop_column("otp_verification", "resend_count")
