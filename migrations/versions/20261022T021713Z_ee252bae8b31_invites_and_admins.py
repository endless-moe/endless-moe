"""
invites and admins

Revision ID: ee252bae8b31
Revises: 51cbc81e82f9
Create Date: 2026-10-22 02:17:13.943950+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "ee252bae8b31"
down_revision: str | Sequence[str] | None = "51cbc81e82f9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("is_admin", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    op.add_column(
        "users",
        sa.Column("invites_available", sa.Integer(), server_default="0", nullable=False),
    )
    # autogenerate doesn't detect CHECKs added to an existing table
    op.create_check_constraint(
        op.f("ck_users_invites_available_not_negative"), "users", "invites_available >= 0"
    )
    op.create_table(
        "invite_codes",
        sa.Column("code", sa.String(length=15), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("used_by_id", sa.BigInteger(), nullable=True),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.CheckConstraint(
            "code ~ '\\A[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{15}\\Z'",
            name=op.f("ck_invite_codes_code_shape"),
        ),
        sa.CheckConstraint(
            "(used_by_id IS NULL) = (used_at IS NULL)", name=op.f("ck_invite_codes_used_together")
        ),
        sa.ForeignKeyConstraint(
            ["used_by_id"],
            ["users.id"],
            name=op.f("fk_invite_codes_used_by_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_invite_codes_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invite_codes")),
        sa.UniqueConstraint("code", name=op.f("uq_invite_codes_code")),
        sa.UniqueConstraint("used_by_id", name=op.f("uq_invite_codes_used_by_id")),
    )
    op.create_index(op.f("ix_invite_codes_user_id"), "invite_codes", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_invite_codes_user_id"), table_name="invite_codes")
    op.drop_table("invite_codes")
    op.drop_constraint(op.f("ck_users_invites_available_not_negative"), "users", type_="check")
    op.drop_column("users", "invites_available")
    op.drop_column("users", "is_admin")
