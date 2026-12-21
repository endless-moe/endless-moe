"""
Add post_ignores: each user's ignored posts

Revision ID: e12eb619c135
Revises: 0f1056267260
Create Date: 2026-12-21 17:10:17.678396+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e12eb619c135"
down_revision: str | Sequence[str] | None = "0f1056267260"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "post_ignores",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["post_id"],
            ["posts.id"],
            name=op.f("fk_post_ignores_post_id_posts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_post_ignores_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("user_id", "post_id", name=op.f("pk_post_ignores")),
    )
    op.create_index(
        "ix_post_ignores_user_id_created_at",
        "post_ignores",
        ["user_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_post_ignores_user_id_created_at", table_name="post_ignores")
    op.drop_table("post_ignores")
