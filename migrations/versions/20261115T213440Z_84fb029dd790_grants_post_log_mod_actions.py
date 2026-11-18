"""
Add user_grants, post_log_entries and mod_actions tables, and pinned_tags and barred_tags
to posts

Revision ID: 84fb029dd790
Revises: 182d8c3d0dae
Create Date: 2026-11-15 21:34:40.826988+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "84fb029dd790"
down_revision: str | Sequence[str] | None = "182d8c3d0dae"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_grants",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("grant", sa.String(), nullable=False),
        sa.Column("group_id", sa.BigInteger(), nullable=True),
        sa.Column("granted_by_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["granted_by_id"],
            ["users.id"],
            name=op.f("fk_user_grants_granted_by_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["groups.id"],
            name=op.f("fk_user_grants_group_id_groups"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_grants_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_grants")),
    )
    op.create_index(
        "uq_user_grants_user_id_grant_sitewide",
        "user_grants",
        ["user_id", "grant"],
        unique=True,
        postgresql_where=sa.text("group_id IS NULL"),
    )
    op.create_table(
        "post_log_entries",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("actor_id", sa.BigInteger(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("redacted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("redacted_by_id", sa.BigInteger(), nullable=True),
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("slug", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name=op.f("fk_post_log_entries_actor_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["post_id"],
            ["posts.id"],
            name=op.f("fk_post_log_entries_post_id_posts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["redacted_by_id"],
            ["users.id"],
            name=op.f("fk_post_log_entries_redacted_by_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_post_log_entries")),
    )
    op.create_index(
        "ix_post_log_entries_post_id_created_at",
        "post_log_entries",
        ["post_id", "created_at"],
        unique=False,
    )
    op.create_index(op.f("ix_post_log_entries_slug"), "post_log_entries", ["slug"], unique=True)
    op.create_table(
        "mod_actions",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("actor_id", sa.BigInteger(), nullable=False),
        sa.Column("post_id", sa.BigInteger(), nullable=True),
        sa.Column("target_user_id", sa.BigInteger(), nullable=True),
        sa.Column("post_log_entry_id", sa.BigInteger(), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("slug", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name=op.f("fk_mod_actions_actor_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["post_id"],
            ["posts.id"],
            name=op.f("fk_mod_actions_post_id_posts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["post_log_entry_id"],
            ["post_log_entries.id"],
            name=op.f("fk_mod_actions_post_log_entry_id_post_log_entries"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["target_user_id"],
            ["users.id"],
            name=op.f("fk_mod_actions_target_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mod_actions")),
    )
    op.create_index("ix_mod_actions_created_at", "mod_actions", ["created_at"], unique=False)
    op.create_index(op.f("ix_mod_actions_slug"), "mod_actions", ["slug"], unique=True)
    op.add_column(
        "posts",
        sa.Column(
            "pinned_tags",
            postgresql.ARRAY(sa.String()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )
    op.add_column(
        "posts",
        sa.Column(
            "barred_tags",
            postgresql.ARRAY(sa.String()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("posts", "barred_tags")
    op.drop_column("posts", "pinned_tags")
    op.drop_index(op.f("ix_mod_actions_slug"), table_name="mod_actions")
    op.drop_index("ix_mod_actions_created_at", table_name="mod_actions")
    op.drop_table("mod_actions")
    op.drop_index(op.f("ix_post_log_entries_slug"), table_name="post_log_entries")
    op.drop_index("ix_post_log_entries_post_id_created_at", table_name="post_log_entries")
    op.drop_table("post_log_entries")
    op.drop_index(
        "uq_user_grants_user_id_grant_sitewide",
        table_name="user_grants",
        postgresql_where=sa.text("group_id IS NULL"),
    )
    op.drop_table("user_grants")
