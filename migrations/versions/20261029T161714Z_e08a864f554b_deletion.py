"""
Add deletion columns to entity tables,
reserved username table to save hashes
of deleted usernames

Revision ID: e08a864f554b
Revises: 3823eb6091a1
Create Date: 2026-10-29 16:17:14.446516+00:00
"""

import hashlib
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e08a864f554b"
down_revision: str | Sequence[str] | None = "3823eb6091a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# lowercase already; the hash matches lib.usernames.username_hash
_RESERVED = [
    "admin",
    "administrator",
    "mod",
    "moderator",
    "staff",
    "support",
    "system",
    "root",
    "endless-moe",
    "endless_moe",
    "endlessmoe",
    "deleted",
    "removed",
]


def upgrade() -> None:
    reserved_usernames = op.create_table(
        "reserved_usernames",
        sa.Column("name_hash", sa.LargeBinary(length=32), nullable=False),
        sa.Column("reason", sa.String(length=20), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "reason IN ('deleted_account', 'reserved')",
            name=op.f("ck_reserved_usernames_reason_known"),
        ),
        sa.CheckConstraint(
            "octet_length(name_hash) = 32", name=op.f("ck_reserved_usernames_name_hash_length")
        ),
        sa.PrimaryKeyConstraint("name_hash", name=op.f("pk_reserved_usernames")),
    )
    op.bulk_insert(
        reserved_usernames,
        [
            {"name_hash": hashlib.sha256(name.encode()).digest(), "reason": "reserved"}
            for name in _RESERVED
        ],
    )

    op.add_column("comments", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.alter_column("comments", "text", existing_type=sa.TEXT(), nullable=True)
    op.create_check_constraint(
        op.f("ck_comments_content_until_deleted"),
        "comments",
        "text IS NOT NULL OR deleted_at IS NOT NULL",
    )

    op.add_column("posts", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.alter_column("posts", "title", existing_type=sa.VARCHAR(length=500), nullable=True)
    op.create_check_constraint(
        op.f("ck_posts_content_until_deleted"),
        "posts",
        "title IS NOT NULL OR deleted_at IS NOT NULL",
    )

    op.add_column("users", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.alter_column("users", "username", existing_type=sa.VARCHAR(length=25), nullable=True)
    op.alter_column("users", "password_hash", existing_type=sa.VARCHAR(), nullable=True)
    op.create_check_constraint(
        op.f("ck_users_deleted_identity"),
        "users",
        "(username IS NULL) = (deleted_at IS NOT NULL)"
        " AND (password_hash IS NULL) = (deleted_at IS NOT NULL)",
    )


def downgrade() -> None:
    # fails on the NOT NULL changes if any user is deleted or any post or comment is purged
    op.drop_constraint(op.f("ck_users_deleted_identity"), "users", type_="check")
    op.alter_column("users", "password_hash", existing_type=sa.VARCHAR(), nullable=False)
    op.alter_column("users", "username", existing_type=sa.VARCHAR(length=25), nullable=False)
    op.drop_column("users", "deleted_at")

    op.drop_constraint(op.f("ck_posts_content_until_deleted"), "posts", type_="check")
    op.alter_column("posts", "title", existing_type=sa.VARCHAR(length=500), nullable=False)
    op.drop_column("posts", "deleted_at")

    op.drop_constraint(op.f("ck_comments_content_until_deleted"), "comments", type_="check")
    op.alter_column("comments", "text", existing_type=sa.TEXT(), nullable=False)
    op.drop_column("comments", "deleted_at")

    op.drop_table("reserved_usernames")
