"""
Add removal and lock columns to posts and comments, and comment_id to mod_actions

Revision ID: 099b08667dab
Revises: 84fb029dd790
Create Date: 2026-11-18 16:21:49.938658+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "099b08667dab"
down_revision: str | Sequence[str] | None = "84fb029dd790"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_REMOVED_BY = "(removed_at IS NULL) = (removed_by_id IS NULL)"
_REMOVAL_REASON = "removal_reason IS NULL OR removed_at IS NOT NULL"


def upgrade() -> None:
    for table in ("posts", "comments"):
        op.add_column(table, sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True))
        op.add_column(table, sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True))
        op.add_column(table, sa.Column("removed_by_id", sa.BigInteger(), nullable=True))
        op.add_column(table, sa.Column("removal_reason", sa.String(length=500), nullable=True))
        op.create_foreign_key(
            op.f(f"fk_{table}_removed_by_id_users"),
            table,
            "users",
            ["removed_by_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        op.create_check_constraint(
            op.f(f"ck_{table}_removed_by_with_removed_at"), table, _REMOVED_BY
        )
        op.create_check_constraint(
            op.f(f"ck_{table}_removal_reason_needs_removal"), table, _REMOVAL_REASON
        )
    op.add_column("comments", sa.Column("lock_reason", sa.String(length=500), nullable=True))
    op.create_check_constraint(
        op.f("ck_comments_lock_reason_needs_lock"),
        "comments",
        "lock_reason IS NULL OR locked_at IS NOT NULL",
    )
    op.add_column("mod_actions", sa.Column("comment_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        op.f("fk_mod_actions_comment_id_comments"),
        "mod_actions",
        "comments",
        ["comment_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_mod_actions_comment_id_created_at",
        "mod_actions",
        ["comment_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_mod_actions_comment_id_created_at", table_name="mod_actions")
    op.drop_constraint(
        op.f("fk_mod_actions_comment_id_comments"), "mod_actions", type_="foreignkey"
    )
    op.drop_column("mod_actions", "comment_id")
    op.drop_constraint(op.f("ck_comments_lock_reason_needs_lock"), "comments", type_="check")
    op.drop_column("comments", "lock_reason")
    for table in ("posts", "comments"):
        op.drop_constraint(op.f(f"ck_{table}_removal_reason_needs_removal"), table, type_="check")
        op.drop_constraint(op.f(f"ck_{table}_removed_by_with_removed_at"), table, type_="check")
        op.drop_constraint(op.f(f"fk_{table}_removed_by_id_users"), table, type_="foreignkey")
        op.drop_column(table, "removal_reason")
        op.drop_column(table, "removed_by_id")
        op.drop_column(table, "removed_at")
        op.drop_column(table, "locked_at")
