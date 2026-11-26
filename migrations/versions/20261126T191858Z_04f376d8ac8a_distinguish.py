"""
Add posts.distinguished_as, comments.distinguished_as and post_log_entries.comment_id

Downgrade deletes the post log entries about comments, after unlinking their `mod_actions`
rows: without `comment_id` the post log can't hide an entry whose comment the viewer can't see.

Revision ID: 04f376d8ac8a
Revises: ff3d09d382fb
Create Date: 2026-11-26 19:18:58.340131+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "04f376d8ac8a"
down_revision: str | Sequence[str] | None = "ff3d09d382fb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for table in ("posts", "comments"):
        op.add_column(table, sa.Column("distinguished_as", sa.String(), nullable=True))
    op.add_column("post_log_entries", sa.Column("comment_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        op.f("fk_post_log_entries_comment_id_comments"),
        "post_log_entries",
        "comments",
        ["comment_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.execute(
        "UPDATE mod_actions SET post_log_entry_id = NULL WHERE post_log_entry_id IN "
        "(SELECT id FROM post_log_entries WHERE comment_id IS NOT NULL)"
    )
    op.execute("DELETE FROM post_log_entries WHERE comment_id IS NOT NULL")
    op.drop_constraint(
        op.f("fk_post_log_entries_comment_id_comments"), "post_log_entries", type_="foreignkey"
    )
    op.drop_column("post_log_entries", "comment_id")
    for table in ("comments", "posts"):
        op.drop_column(table, "distinguished_as")
