"""
Add post_visits: each user's last visit per post; user_preferences.collapse_old_comments,
on by default

Revision ID: 480d414907c9
Revises: 64cc63877526
Create Date: 2026-12-15 03:52:36.162007+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "480d414907c9"
down_revision: str | Sequence[str] | None = "64cc63877526"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "post_visits",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("visited_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("previous_visited_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["post_id"],
            ["posts.id"],
            name=op.f("fk_post_visits_post_id_posts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_post_visits_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("user_id", "post_id", name=op.f("pk_post_visits")),
    )
    op.create_index("ix_post_visits_visited_at", "post_visits", ["visited_at"], unique=False)
    op.add_column(
        "user_preferences",
        sa.Column("collapse_old_comments", sa.Boolean(), server_default=sa.true(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("user_preferences", "collapse_old_comments")
    op.drop_index("ix_post_visits_visited_at", table_name="post_visits")
    op.drop_table("post_visits")
