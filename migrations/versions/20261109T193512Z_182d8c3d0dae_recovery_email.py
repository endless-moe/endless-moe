"""
Add recovery email hash and note to users;
deleted users have neither

Revision ID: 182d8c3d0dae
Revises: 9dc883ae300c
Create Date: 2026-11-09 19:35:12.040362+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "182d8c3d0dae"
down_revision: str | Sequence[str] | None = "9dc883ae300c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_IDENTITY = (
    "(username IS NULL) = (deleted_at IS NOT NULL)"
    " AND (password_hash IS NULL) = (deleted_at IS NOT NULL)"
)


def upgrade() -> None:
    op.add_column("users", sa.Column("email_hash", sa.String(), nullable=True))
    op.add_column("users", sa.Column("email_note", sa.String(length=100), nullable=True))
    op.drop_constraint(op.f("ck_users_deleted_identity"), "users", type_="check")
    op.create_check_constraint(
        op.f("ck_users_deleted_identity"),
        "users",
        _IDENTITY + " AND (deleted_at IS NULL OR (email_hash IS NULL AND email_note IS NULL))",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_users_deleted_identity"), "users", type_="check")
    op.create_check_constraint(op.f("ck_users_deleted_identity"), "users", _IDENTITY)
    op.drop_column("users", "email_note")
    op.drop_column("users", "email_hash")
