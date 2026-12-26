"""
Add group_subscriptions: each user's subscribed groups, backfilled for existing users

Revision ID: 165f7c834102
Revises: e12eb619c135
Create Date: 2026-12-23 01:41:58.110660+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "165f7c834102"
down_revision: str | Sequence[str] | None = "e12eb619c135"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "group_subscriptions",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("group_id", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["groups.id"],
            name=op.f("fk_group_subscriptions_group_id_groups"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_group_subscriptions_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("user_id", "group_id", name=op.f("pk_group_subscriptions")),
    )
    op.execute(
        "INSERT INTO group_subscriptions (user_id, group_id, created_at) "
        "SELECT users.id, groups.id, now() FROM users CROSS JOIN groups "
        "WHERE users.deleted_at IS NULL"
    )


def downgrade() -> None:
    op.drop_table("group_subscriptions")
