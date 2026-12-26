"""
Add group_listing_defaults and the home listing default in user_preferences

Revision ID: c6090d1b0de2
Revises: a906c9158197
Create Date: 2026-12-25 05:19:37.181428+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c6090d1b0de2"
down_revision: str | Sequence[str] | None = "a906c9158197"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "group_listing_defaults",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("group_id", sa.BigInteger(), nullable=False),
        sa.Column("sort", sa.String(), nullable=False),
        sa.Column("period", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["groups.id"],
            name=op.f("fk_group_listing_defaults_group_id_groups"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_group_listing_defaults_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("user_id", "group_id", name=op.f("pk_group_listing_defaults")),
    )
    op.add_column(
        "user_preferences",
        sa.Column("home_sort", sa.String(), server_default="activity", nullable=False),
    )
    op.add_column(
        "user_preferences",
        sa.Column("home_period", sa.String(), server_default="all", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("user_preferences", "home_period")
    op.drop_column("user_preferences", "home_sort")
    op.drop_table("group_listing_defaults")
