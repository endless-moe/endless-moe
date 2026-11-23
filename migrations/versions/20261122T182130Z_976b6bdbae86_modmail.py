"""
Add modmail: team state, team participant rows, team message kinds

Revision ID: 976b6bdbae86
Revises: 0af33a2c3266
Create Date: 2026-11-22 18:21:30.713711+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "976b6bdbae86"
down_revision: str | Sequence[str] | None = "0af33a2c3266"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "conversation_participants",
        sa.Column("is_team", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.drop_constraint(
        op.f("uq_conversation_participants_conversation_id_user_id"),
        "conversation_participants",
        type_="unique",
    )
    op.create_unique_constraint(
        op.f("uq_conversation_participants_conversation_id_user_id_is_team"),
        "conversation_participants",
        ["conversation_id", "user_id", "is_team"],
    )
    op.add_column("conversations", sa.Column("team_state", sa.String(), nullable=True))
    op.create_index(
        "ix_conversations_team_state_last_activity_at_id",
        "conversations",
        ["team_state", "last_activity_at", "id"],
        unique=False,
        postgresql_where=sa.text("team_state IS NOT NULL"),
    )
    op.add_column("messages", sa.Column("team_kind", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "team_kind")
    op.drop_index(
        "ix_conversations_team_state_last_activity_at_id",
        table_name="conversations",
        postgresql_where=sa.text("team_state IS NOT NULL"),
    )
    op.drop_column("conversations", "team_state")
    op.drop_constraint(
        op.f("uq_conversation_participants_conversation_id_user_id_is_team"),
        "conversation_participants",
        type_="unique",
    )
    # a holder who wrote to the team from their own account has a row on each side, which the
    # narrower constraint refuses
    op.execute("DELETE FROM conversation_participants WHERE is_team")
    op.create_unique_constraint(
        op.f("uq_conversation_participants_conversation_id_user_id"),
        "conversation_participants",
        ["conversation_id", "user_id"],
    )
    op.drop_column("conversation_participants", "is_team")
