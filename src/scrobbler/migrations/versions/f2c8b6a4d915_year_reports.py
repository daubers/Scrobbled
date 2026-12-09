"""year reports

Revision ID: f2c8b6a4d915
Revises: d4a7c1e93b52
Create Date: 2026-12-09 10:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision = "f2c8b6a4d915"
down_revision = "d4a7c1e93b52"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "users",
        sa.Column("timezone", sa.String(length=64), nullable=False, server_default="UTC"),
    )
    op.create_table(
        "year_reports",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("share_token_hash", sa.String(length=64), nullable=True),
        sa.Column("shared_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("share_token_hash"),
        sa.UniqueConstraint("user_id", "year", name="uq_year_reports_user_year"),
    )
    op.create_index("ix_year_reports_user_id", "year_reports", ["user_id"])


def downgrade():
    op.drop_index("ix_year_reports_user_id", table_name="year_reports")
    op.drop_table("year_reports")
    op.drop_column("users", "timezone")
