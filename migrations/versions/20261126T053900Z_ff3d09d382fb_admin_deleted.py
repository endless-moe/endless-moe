"""
Add posts.admin_deleted and comments.admin_deleted: set when an admin deleted the item

No backfill: earlier admin deletions read as author deletions.

Revision ID: ff3d09d382fb
Revises: 40650d78a84a
Create Date: 2026-11-26 05:39:00.019541+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "ff3d09d382fb"
down_revision: str | Sequence[str] | None = "40650d78a84a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for table in ("posts", "comments"):
        op.add_column(
            table,
            sa.Column(
                "admin_deleted", sa.Boolean(), server_default=sa.text("false"), nullable=False
            ),
        )
        op.create_check_constraint(
            op.f(f"ck_{table}_admin_deleted_needs_deleted"),
            table,
            "NOT admin_deleted OR deleted_at IS NOT NULL",
        )


def downgrade() -> None:
    for table in ("comments", "posts"):
        op.drop_constraint(op.f(f"ck_{table}_admin_deleted_needs_deleted"), table, type_="check")
        op.drop_column(table, "admin_deleted")
