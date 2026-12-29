"""
Add listed_tags with the starting list

Revision ID: b7d41f0e6a92
Revises: c6090d1b0de2
Create Date: 2026-12-28 20:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# slug, path, hue and description. slugs are fixed so every database has the same ones
SEED_TAGS: tuple[tuple[str, str, int | None, str | None], ...] = (
    ("a4kw", "ask", 240, "A question for other users"),
    ("r8md", "ask.recommendation", None, None),
    ("j3vx", "ask.identification", None, "Find a series you can't name"),
    ("s6tq", "ask.survey", None, "Asking people to fill out a survey"),
    ("d2hn", "discussion", 270, None),
    ("w5rb", "discussion.rewatch", None, None),
    ("k9ye", "discussion.weekly", None, None),
    ("n7cz", "news", 75, None),
    ("m3fg", "official media", 180, "Trailers, key visuals and other official releases"),
    ("h8sj", "official media.short film", None, None),
    ("v4px", "video", 315, None),
    ("t6wa", "video.amv", None, None),
    ("c9qk", "video.compilation", None, None),
    ("p2nr", "video.clip", None, None),
    ("e5hd", "writing", 105, None),
    ("y7mv", "writing.essay", None, None),
    ("b3zt", "writing.review", None, None),
    ("g6xj", "writing.watch this", None, None),
    ("q8fc", "writing.club", None, None),
    ("f4rn", "fanart", 135, "Art made by fans"),
    ("x2bs", "cosplay", 345, None),
    ("z5gw", "humor", None, None),
    ("m9te", "humor.meme", None, None),
    ("a7yp", "humor.satire", None, None),
    ("k4dh", "event", 210, None),
    ("r3jq", "event.contest", None, None),
    ("w8vn", "event.survey", None, "An official survey"),
    ("d6cx", "event.awards", None, None),
    ("s2zk", "ama", 0, None),
    ("n5fb", "ama.live", None, None),
    ("h7gt", "ama.finished", None, None),
    ("v9ma", "infographic", 150, None),
    ("t3yr", "merch", None, None),
    ("c6wp", "original content", None, "Something you made yourself"),
    ("p8jd", "series", None, "The anime or other series a post is about"),
)
ANY_SUBTAG = frozenset({"series"})
MOD_ONLY = frozenset({"ama", "event.survey", "event.awards"})

revision: str = "b7d41f0e6a92"
down_revision: str | Sequence[str] | None = "c6090d1b0de2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    listed_tags = op.create_table(
        "listed_tags",
        sa.Column("path", sa.String(length=200), nullable=False),
        sa.Column("description", sa.String(length=200), nullable=True),
        sa.Column("hue", sa.Integer(), nullable=True),
        sa.Column("any_subtag", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("mod_only", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_listed_tags")),
    )
    op.create_index(op.f("ix_listed_tags_path"), "listed_tags", ["path"], unique=True)
    op.create_index(op.f("ix_listed_tags_slug"), "listed_tags", ["slug"], unique=True)
    op.bulk_insert(
        listed_tags,
        [
            {
                "slug": slug,
                "path": path,
                "hue": hue,
                "description": description,
                "any_subtag": path in ANY_SUBTAG,
                "mod_only": path in MOD_ONLY,
            }
            for slug, path, hue, description in SEED_TAGS
        ],
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_listed_tags_slug"), table_name="listed_tags")
    op.drop_index(op.f("ix_listed_tags_path"), table_name="listed_tags")
    op.drop_table("listed_tags")
