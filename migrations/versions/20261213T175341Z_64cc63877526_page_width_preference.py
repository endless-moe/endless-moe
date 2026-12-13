"""
Add user_preferences.page_width: narrow, wide or full

Revision ID: 64cc63877526
Revises: eecedad1319e
Create Date: 2026-12-13 17:53:41.392397+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "64cc63877526"
down_revision: str | Sequence[str] | None = "eecedad1319e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "user_preferences",
        sa.Column("page_width", sa.String(), server_default="narrow", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("user_preferences", "page_width")
