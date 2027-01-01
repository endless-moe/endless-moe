"""
Add post_votes and comment_votes, and vote_count and voting_closed on posts and comments

Revision ID: 77d9b432ace4
Revises: decb9fb44a8a
Create Date: 2026-12-30 19:10:56.799075+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "77d9b432ace4"
down_revision: str | Sequence[str] | None = "decb9fb44a8a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "post_votes",
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["post_id"], ["posts.id"], name=op.f("fk_post_votes_post_id_posts"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_post_votes_user_id_users"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("post_id", "user_id", name=op.f("pk_post_votes")),
    )
    op.create_index(
        "ix_post_votes_user_id_created_at", "post_votes", ["user_id", "created_at"], unique=False
    )
    op.create_table(
        "comment_votes",
        sa.Column("comment_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["comment_id"],
            ["comments.id"],
            name=op.f("fk_comment_votes_comment_id_comments"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_comment_votes_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("comment_id", "user_id", name=op.f("pk_comment_votes")),
    )
    op.create_index(
        "ix_comment_votes_user_id_created_at",
        "comment_votes",
        ["user_id", "created_at"],
        unique=False,
    )
    op.add_column(
        "comments", sa.Column("vote_count", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column(
        "comments",
        sa.Column("voting_closed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "posts", sa.Column("vote_count", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column(
        "posts",
        sa.Column("voting_closed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_index(
        "ix_posts_group_id_vote_count_id",
        "posts",
        ["group_id", sa.literal_column("vote_count DESC"), sa.literal_column("id DESC")],
        unique=False,
    )
    op.create_index(
        "ix_posts_vote_count_id",
        "posts",
        [sa.literal_column("vote_count DESC"), sa.literal_column("id DESC")],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_posts_vote_count_id", table_name="posts")
    op.drop_index("ix_posts_group_id_vote_count_id", table_name="posts")
    op.drop_column("posts", "voting_closed")
    op.drop_column("posts", "vote_count")
    op.drop_column("comments", "voting_closed")
    op.drop_column("comments", "vote_count")
    op.drop_index("ix_comment_votes_user_id_created_at", table_name="comment_votes")
    op.drop_table("comment_votes")
    op.drop_index("ix_post_votes_user_id_created_at", table_name="post_votes")
    op.drop_table("post_votes")
