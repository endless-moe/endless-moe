"""
groups and posts

Revision ID: 51cbc81e82f9
Revises: 5b5636ed1481
Create Date: 2026-10-19 16:42:32.043037+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "51cbc81e82f9"
down_revision: str | Sequence[str] | None = "5b5636ed1481"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# initial groups; later ones get their own migrations until an admin UI exists
SEED_GROUP_PATHS = (
    "anime",
    "anime.episodes",
    "anime.rewatches",
    "animation",
    "manga",
    "light_novels",
    "meta",
    "sports",
    "games",
    "technology",
)


def upgrade() -> None:
    groups = op.create_table(
        "groups",
        sa.Column("path", sa.String(length=64), nullable=False),
        sa.Column("short_description", sa.String(length=200), nullable=True),
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "path ~ '\\A[a-z0-9]+(_[a-z0-9]+)*(\\.[a-z0-9]+(_[a-z0-9]+)*)*\\Z'",
            name=op.f("ck_groups_path_shape"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_groups")),
        sa.UniqueConstraint("path", name=op.f("uq_groups_path")),
    )
    op.bulk_insert(groups, [{"path": path} for path in SEED_GROUP_PATHS])
    op.create_table(
        "posts",
        sa.Column("group_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("link", sa.String(length=2000), nullable=True),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column(
            "tags", postgresql.ARRAY(sa.String()), server_default=sa.text("'{}'"), nullable=False
        ),
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("slug", sa.String(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("cardinality(tags) <= 10", name=op.f("ck_posts_tags_count")),
        sa.CheckConstraint("length(text) <= 50000", name=op.f("ck_posts_text_length")),
        sa.CheckConstraint("length(trim(title)) > 0", name=op.f("ck_posts_title_not_blank")),
        sa.ForeignKeyConstraint(
            ["group_id"], ["groups.id"], name=op.f("fk_posts_group_id_groups"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_posts_user_id_users"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_posts")),
    )
    op.create_index(
        "ix_posts_created_at_id",
        "posts",
        [sa.literal_column("created_at DESC"), sa.literal_column("id DESC")],
        unique=False,
    )
    op.create_index(
        "ix_posts_group_id_created_at_id",
        "posts",
        ["group_id", sa.literal_column("created_at DESC"), sa.literal_column("id DESC")],
        unique=False,
    )
    op.create_index(op.f("ix_posts_slug"), "posts", ["slug"], unique=True)
    op.create_index("ix_posts_tags", "posts", ["tags"], unique=False, postgresql_using="gin")
    op.create_index(op.f("ix_posts_user_id"), "posts", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_posts_user_id"), table_name="posts")
    op.drop_index("ix_posts_tags", table_name="posts", postgresql_using="gin")
    op.drop_index(op.f("ix_posts_slug"), table_name="posts")
    op.drop_index("ix_posts_group_id_created_at_id", table_name="posts")
    op.drop_index("ix_posts_created_at_id", table_name="posts")
    op.drop_table("posts")
    op.drop_table("groups")
