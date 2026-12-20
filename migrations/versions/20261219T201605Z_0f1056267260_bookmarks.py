"""
Add post_bookmarks and comment_bookmarks: each user's bookmarked posts and comments

Revision ID: 0f1056267260
Revises: 5cb9c75621b0
Create Date: 2026-12-19 20:16:05.895623+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0f1056267260"
down_revision: str | Sequence[str] | None = "5cb9c75621b0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "post_bookmarks",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["post_id"],
            ["posts.id"],
            name=op.f("fk_post_bookmarks_post_id_posts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_post_bookmarks_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("user_id", "post_id", name=op.f("pk_post_bookmarks")),
    )
    op.create_index(
        "ix_post_bookmarks_user_id_created_at",
        "post_bookmarks",
        ["user_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "comment_bookmarks",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("comment_id", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["comment_id"],
            ["comments.id"],
            name=op.f("fk_comment_bookmarks_comment_id_comments"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_comment_bookmarks_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("user_id", "comment_id", name=op.f("pk_comment_bookmarks")),
    )
    op.create_index(
        "ix_comment_bookmarks_user_id_created_at",
        "comment_bookmarks",
        ["user_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_comment_bookmarks_user_id_created_at", table_name="comment_bookmarks")
    op.drop_table("comment_bookmarks")
    op.drop_index("ix_post_bookmarks_user_id_created_at", table_name="post_bookmarks")
    op.drop_table("post_bookmarks")
