"""
Add groups.restricted, set for anime.episodes and the new meta.announcements

Revision ID: a906c9158197
Revises: 165f7c834102
Create Date: 2026-12-24 01:54:46.655665+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a906c9158197"
down_revision: str | Sequence[str] | None = "165f7c834102"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "groups",
        sa.Column("restricted", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.execute("UPDATE groups SET restricted = true WHERE path = 'anime.episodes'")
    op.execute("INSERT INTO groups (path, restricted) VALUES ('meta.announcements', true)")
    op.execute(
        "INSERT INTO group_subscriptions (user_id, group_id, created_at) "
        "SELECT users.id, groups.id, now() FROM users CROSS JOIN groups "
        "WHERE users.deleted_at IS NULL AND groups.path = 'meta.announcements'"
    )


def downgrade() -> None:
    # fails once meta.announcements has posts: posts.group_id is ON DELETE RESTRICT
    op.execute(
        "DELETE FROM group_subscriptions USING groups "
        "WHERE groups.id = group_subscriptions.group_id AND groups.path = 'meta.announcements'"
    )
    op.execute("DELETE FROM groups WHERE path = 'meta.announcements'")
    op.drop_column("groups", "restricted")
