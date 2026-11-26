"""
Add conversations.ban_id: the ban that started a team conversation, one conversation per ban

Revision ID: 1f233bfa50c8
Revises: 91e55daefc4c
Create Date: 2026-11-26 03:49:08.427906+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "1f233bfa50c8"
down_revision: str | Sequence[str] | None = "91e55daefc4c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("ban_id", sa.BigInteger(), nullable=True))
    op.create_index(
        "uq_conversations_ban_id",
        "conversations",
        ["ban_id"],
        unique=True,
        postgresql_where=sa.text("ban_id IS NOT NULL"),
    )
    op.create_foreign_key(
        op.f("fk_conversations_ban_id_bans"),
        "conversations",
        "bans",
        ["ban_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("fk_conversations_ban_id_bans"), "conversations", type_="foreignkey")
    op.drop_index(
        "uq_conversations_ban_id",
        table_name="conversations",
        postgresql_where=sa.text("ban_id IS NOT NULL"),
    )
    op.drop_column("conversations", "ban_id")
