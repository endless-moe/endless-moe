"""
Add comments.depth, posts.last_activity_at and posts.comment_count, with listing indexes

Backfill:
- `comments.depth`: 0 for a top-level comment, parent's depth + 1 otherwise.
- `posts.comment_count`: comments with `deleted_at IS NULL AND removed_at IS NULL`, any depth.
- `posts.last_activity_at`: the later of the post's `created_at` and the newest `created_at`
  among its comments with `deleted_at IS NULL AND removed_at IS NULL AND depth < 5`.

Revision ID: 6c894ec8735e
Revises: 04f376d8ac8a
Create Date: 2026-11-28 15:04:27.245898+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "6c894ec8735e"
down_revision: str | Sequence[str] | None = "04f376d8ac8a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("comments", sa.Column("depth", sa.SmallInteger(), nullable=True))
    op.execute(
        """
        WITH RECURSIVE tree (id, depth) AS (
            SELECT id, 0 FROM comments WHERE parent_id IS NULL
            UNION ALL
            SELECT c.id, tree.depth + 1 FROM comments c JOIN tree ON c.parent_id = tree.id
        )
        UPDATE comments SET depth = tree.depth FROM tree WHERE comments.id = tree.id
        """
    )
    op.alter_column("comments", "depth", nullable=False)

    op.add_column(
        "posts",
        sa.Column(
            "last_activity_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.add_column(
        "posts", sa.Column("comment_count", sa.Integer(), server_default="0", nullable=False)
    )
    op.execute(
        """
        UPDATE posts SET comment_count = counts.n
        FROM (
            SELECT post_id, count(*) AS n FROM comments
            WHERE deleted_at IS NULL AND removed_at IS NULL
            GROUP BY post_id
        ) counts
        WHERE posts.id = counts.post_id
        """
    )
    # the column default is the migration time, so every existing row is set explicitly
    op.execute(
        """
        UPDATE posts SET last_activity_at = greatest(
            posts.created_at,
            coalesce(
                (
                    SELECT max(c.created_at) FROM comments c
                    WHERE c.post_id = posts.id
                    AND c.deleted_at IS NULL AND c.removed_at IS NULL AND c.depth < 5
                ),
                posts.created_at
            )
        )
        """
    )

    op.create_index(
        "ix_posts_last_activity_at_id",
        "posts",
        [sa.literal_column("last_activity_at DESC"), sa.literal_column("id DESC")],
    )
    op.create_index(
        "ix_posts_group_id_last_activity_at_id",
        "posts",
        ["group_id", sa.literal_column("last_activity_at DESC"), sa.literal_column("id DESC")],
    )
    op.create_index(
        "ix_posts_comment_count_id",
        "posts",
        [sa.literal_column("comment_count DESC"), sa.literal_column("id DESC")],
    )
    op.create_index(
        "ix_posts_group_id_comment_count_id",
        "posts",
        ["group_id", sa.literal_column("comment_count DESC"), sa.literal_column("id DESC")],
    )


def downgrade() -> None:
    op.drop_index("ix_posts_group_id_comment_count_id", table_name="posts")
    op.drop_index("ix_posts_comment_count_id", table_name="posts")
    op.drop_index("ix_posts_group_id_last_activity_at_id", table_name="posts")
    op.drop_index("ix_posts_last_activity_at_id", table_name="posts")
    op.drop_column("posts", "comment_count")
    op.drop_column("posts", "last_activity_at")
    op.drop_column("comments", "depth")
