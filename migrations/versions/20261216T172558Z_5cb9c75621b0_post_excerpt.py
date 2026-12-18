"""
Add posts.excerpt, the plain-text preview of a post's text, filled for existing posts

Revision ID: 5cb9c75621b0
Revises: 480d414907c9
Create Date: 2026-12-16 17:25:58.609335+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from endless_moe.lib.markdown import plain_excerpt, render_markdown

revision: str = "5cb9c75621b0"
down_revision: str | Sequence[str] | None = "480d414907c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_posts = sa.table(
    "posts",
    sa.column("id", sa.BigInteger()),
    sa.column("slug", sa.String()),
    sa.column("text", sa.Text()),
    sa.column("text_html", sa.Text()),
    sa.column("excerpt", sa.Text()),
)


def upgrade() -> None:
    op.add_column("posts", sa.Column("excerpt", sa.Text(), nullable=True))
    connection = op.get_bind()
    rows = connection.execute(
        sa.select(_posts.c.id, _posts.c.slug, _posts.c.text, _posts.c.text_html).where(
            _posts.c.text.is_not(None)
        )
    ).all()
    for row in rows:
        # a NULL text_html renders live on view; without group paths, `~group` stays plain text,
        # the same text the excerpt gets from a link
        html = row.text_html or render_markdown(row.text, f"post-{row.slug}", set())
        connection.execute(
            sa.update(_posts).where(_posts.c.id == row.id).values(excerpt=plain_excerpt(html))
        )


def downgrade() -> None:
    op.drop_column("posts", "excerpt")
