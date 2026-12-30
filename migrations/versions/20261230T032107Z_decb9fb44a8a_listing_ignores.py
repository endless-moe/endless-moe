"""
Add listing_ignores: the tags and link domains each user ignores

Revision ID: decb9fb44a8a
Revises: 905646259ce6
Create Date: 2026-12-30 03:21:07.328201+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "decb9fb44a8a"
down_revision: str | Sequence[str] | None = "905646259ce6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "listing_ignores",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_listing_ignores_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("user_id", "kind", "value", name=op.f("pk_listing_ignores")),
    )


def downgrade() -> None:
    op.drop_table("listing_ignores")
