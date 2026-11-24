"""
Add conversations.report_id: the report a team conversation replies to

Revision ID: a4ffed68a928
Revises: df8dc6c3c71a
Create Date: 2026-11-24 04:45:10.217780+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a4ffed68a928"
down_revision: str | Sequence[str] | None = "df8dc6c3c71a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("report_id", sa.BigInteger(), nullable=True))
    op.create_index(
        op.f("ix_conversations_report_id"), "conversations", ["report_id"], unique=False
    )
    op.create_foreign_key(
        op.f("fk_conversations_report_id_reports"),
        "conversations",
        "reports",
        ["report_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_conversations_report_id_reports"), "conversations", type_="foreignkey"
    )
    op.drop_index(op.f("ix_conversations_report_id"), table_name="conversations")
    op.drop_column("conversations", "report_id")
