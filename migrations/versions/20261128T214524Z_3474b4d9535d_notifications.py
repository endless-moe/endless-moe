"""
Add notifications

Revision ID: 3474b4d9535d
Revises: 6c894ec8735e
Create Date: 2026-11-28 21:45:24.772726+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "3474b4d9535d"
down_revision: str | Sequence[str] | None = "6c894ec8735e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "notifications",
        sa.Column("recipient_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("comment_id", sa.BigInteger(), nullable=True),
        sa.Column("post_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("slug", sa.String(), nullable=False),
        sa.CheckConstraint(
            "(comment_id IS NULL) <> (post_id IS NULL)", name=op.f("ck_notifications_one_item")
        ),
        sa.ForeignKeyConstraint(
            ["comment_id"],
            ["comments.id"],
            name=op.f("fk_notifications_comment_id_comments"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["post_id"],
            ["posts.id"],
            name=op.f("fk_notifications_post_id_posts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["recipient_id"],
            ["users.id"],
            name=op.f("fk_notifications_recipient_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notifications")),
    )
    op.create_index(
        "ix_notifications_recipient_id_read_at",
        "notifications",
        ["recipient_id", "read_at"],
        unique=False,
    )
    op.create_index(op.f("ix_notifications_slug"), "notifications", ["slug"], unique=True)
    op.create_index(
        "uq_notifications_comment_recipient",
        "notifications",
        ["comment_id", "recipient_id"],
        unique=True,
        postgresql_where=sa.text("comment_id IS NOT NULL"),
    )
    op.create_index(
        "uq_notifications_post_recipient",
        "notifications",
        ["post_id", "recipient_id"],
        unique=True,
        postgresql_where=sa.text("post_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_notifications_post_recipient",
        table_name="notifications",
        postgresql_where=sa.text("post_id IS NOT NULL"),
    )
    op.drop_index(
        "uq_notifications_comment_recipient",
        table_name="notifications",
        postgresql_where=sa.text("comment_id IS NOT NULL"),
    )
    op.drop_index(op.f("ix_notifications_slug"), table_name="notifications")
    op.drop_index("ix_notifications_recipient_id_read_at", table_name="notifications")
    op.drop_table("notifications")
