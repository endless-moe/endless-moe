"""
Add conversations.post_id and comment_id: the item appealed in a team conversation

One conversation per item; a conversation carries at most one reference.

Revision ID: 40650d78a84a
Revises: 1f233bfa50c8
Create Date: 2026-11-26 05:13:32.857206+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "40650d78a84a"
down_revision: str | Sequence[str] | None = "1f233bfa50c8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("post_id", sa.BigInteger(), nullable=True))
    op.add_column("conversations", sa.Column("comment_id", sa.BigInteger(), nullable=True))
    op.create_index(
        "uq_conversations_comment_id",
        "conversations",
        ["comment_id"],
        unique=True,
        postgresql_where=sa.text("comment_id IS NOT NULL"),
    )
    op.create_index(
        "uq_conversations_post_id",
        "conversations",
        ["post_id"],
        unique=True,
        postgresql_where=sa.text("post_id IS NOT NULL"),
    )
    op.create_foreign_key(
        op.f("fk_conversations_post_id_posts"),
        "conversations",
        "posts",
        ["post_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        op.f("fk_conversations_comment_id_comments"),
        "conversations",
        "comments",
        ["comment_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        op.f("ck_conversations_one_reference"),
        "conversations",
        "num_nonnulls(post_id, comment_id, ban_id, report_id) <= 1",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_conversations_one_reference"), "conversations", type_="check")
    op.drop_constraint(
        op.f("fk_conversations_comment_id_comments"), "conversations", type_="foreignkey"
    )
    op.drop_constraint(op.f("fk_conversations_post_id_posts"), "conversations", type_="foreignkey")
    op.drop_index(
        "uq_conversations_post_id",
        table_name="conversations",
        postgresql_where=sa.text("post_id IS NOT NULL"),
    )
    op.drop_index(
        "uq_conversations_comment_id",
        table_name="conversations",
        postgresql_where=sa.text("comment_id IS NOT NULL"),
    )
    op.drop_column("conversations", "comment_id")
    op.drop_column("conversations", "post_id")
