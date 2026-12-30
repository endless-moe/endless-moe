"""
Add functions and indexes to filter posts by tag and link domain

Revision ID: 905646259ce6
Revises: b7d41f0e6a92
Create Date: 2026-12-30 00:29:26.094060+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# changing one of these functions later means rebuilding the index that uses it

# `ltree` only takes letters, digits, "_" and "-" in a label. titles can have other characters.
# apostrophes are dropped and other punctuation becomes "_", so "re:zero" and "re zero" match
TAG_PATH = r"""
create function tag_path(tag text) returns ltree
language sql immutable strict parallel safe
return (
  select string_agg(
    coalesce(nullif(trim(both '_' from regexp_replace(
      regexp_replace(part, '[''’]', '', 'g'), '[^[:alnum:]]+', '_', 'g')), ''), '_'),
    '.' order by n)
  from unnest(string_to_array(tag, '.')) with ordinality u(part, n)
)::ltree
"""  # noqa: RUF001

TAG_PATHS = r"""
create function tag_paths(tags text[]) returns ltree[]
language sql immutable strict parallel safe
return (
  select coalesce(array_agg(tag_path(t) order by n), '{}'::ltree[])
  from unnest(tags) with ordinality u(t, n)
)
"""

# `Post.link_domain` finds the host for display. both have to give the same result. dots at the
# end are removed because browsers open "example.com." as "example.com". "www." is only removed if a
# dot follows later, so "www.com" stays whole
LINK_HOST = r"""
create function link_host(link text) returns text
language sql immutable strict parallel safe
return regexp_replace(
  regexp_replace(
    translate(substring(link from '^[a-z]+://(?:[^/?#]*@)?(\[[^]]*\]|[^/?#:]*)'), '[]', ''),
    '([^.])\.+$', '\1'),
  '^(www\.)+(?=.*\.)', '')
"""

# reversed, so that "blog.example.com" is below "example.com". long paths don't fit on an index page
# and can keep other posts from being saved. hosts of new links have at most 253 characters. links
# from before that limit can have longer ones, so only the end of the host is used
DOMAIN_PATH = r"""
create function domain_path(host text) returns ltree
language sql immutable strict parallel safe
return (
  select string_agg(
    coalesce(nullif(regexp_replace(part, '[^[:alnum:]_-]+', '_', 'g'), ''), '_'),
    '.' order by n desc)
  from unnest(string_to_array(right(host, 253), '.')) with ordinality u(part, n)
)::ltree
"""

revision: str = "905646259ce6"
down_revision: str | Sequence[str] | None = "b7d41f0e6a92"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS ltree")
    # asyncpg runs one statement at a time
    op.execute(TAG_PATH)
    op.execute(TAG_PATHS)
    op.execute(LINK_HOST)
    op.execute(DOMAIN_PATH)
    op.create_index(
        "ix_posts_link_domain_path",
        "posts",
        [sa.literal_column("domain_path(link_host(link))")],
        unique=False,
        postgresql_using="gist",
    )
    op.create_index(
        "ix_posts_tag_paths",
        "posts",
        [sa.literal_column("tag_paths(tags)")],
        unique=False,
        postgresql_using="gist",
    )


def downgrade() -> None:
    op.drop_index("ix_posts_tag_paths", table_name="posts", postgresql_using="gist")
    op.drop_index("ix_posts_link_domain_path", table_name="posts", postgresql_using="gist")
    op.execute("DROP FUNCTION domain_path(text)")
    op.execute("DROP FUNCTION link_host(text)")
    op.execute("DROP FUNCTION tag_paths(text[])")
    op.execute("DROP FUNCTION tag_path(text)")
    op.execute("DROP EXTENSION ltree")
