"""
post text html

Revision ID: 46d0c7b614b7
Revises: ee252bae8b31
Create Date: 2026-10-24 04:51:29.201383+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "46d0c7b614b7"
down_revision: str | Sequence[str] | None = "ee252bae8b31"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("posts", sa.Column("text_html", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("posts", "text_html")
