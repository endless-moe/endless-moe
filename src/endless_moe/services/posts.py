"""Post input normalization, creation, and listing and post page queries."""

import re
import unicodedata
from dataclasses import dataclass

from sqlalchemy import or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.db import insert_with_slug
from endless_moe.errors import NotFound
from endless_moe.lib.slug import is_slug
from endless_moe.models.group import Group
from endless_moe.models.post import Post
from endless_moe.models.user import User

# Post's relationships are lazy="raise"; every query that returns posts loads both. Inner
# joins: both foreign keys are NOT NULL.
_RELATIONS = (joinedload(Post.group, innerjoin=True), joinedload(Post.user, innerjoin=True))

# RFC 3986 scheme followed by "://"; a bare "://" check also matches inside a query string
_SCHEME_PREFIX = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")


class PostNotFound(NotFound):
    def __init__(self, slug: str) -> None:
        super().__init__(f"no post {slug}")
        self.slug = slug


@dataclass(frozen=True)
class PostPage:
    """
    One page of a listing.

    `next_after` is the slug of the last post on this page; passing it as `list_posts`'
    `after` returns the next page. `None` when this is the last page.
    """

    posts: list[Post]
    next_after: str | None


def normalize_link(raw: str) -> str | None:
    """Return `raw` trimmed, with `https://` added when it has no scheme; `None` if empty."""
    link = raw.strip()
    if not link:
        return None
    return link if _SCHEME_PREFIX.match(link) else f"https://{link}"


def normalize_text(raw: str) -> str | None:
    """Return `raw` with `\\n` line breaks and no trailing whitespace; `None` if blank."""
    # browsers submit textareas with \r\n
    text = raw.replace("\r\n", "\n").replace("\r", "\n").rstrip()
    return text or None


def normalize_tags(raw: str) -> list[str]:
    """
    Return the tags in `raw`, one per line, in first-seen order without duplicates.

    Each is NFKC-normalized and lowercased, with `_` read as a space, whitespace runs in each
    `.`-separated part collapsed to one space, and the parts trimmed. Blank lines are dropped.
    """
    tags: list[str] = []
    for line in raw.splitlines():
        folded = unicodedata.normalize("NFKC", line).lower().replace("_", " ")
        tag = ".".join(" ".join(part.split()) for part in folded.split("."))
        if tag and tag not in tags:
            tags.append(tag)
    return tags


async def create_post(
    session: AsyncSession,
    *,
    group: Group,
    user: User,
    title: str,
    link: str | None,
    text: str | None,
    tags: list[str],
) -> Post:
    """Insert a post; `group` and `user` are set on it as loaded, so no query loads them."""
    post = await insert_with_slug(
        session,
        Post,
        group_id=group.id,
        user_id=user.id,
        title=title,
        link=link,
        text=text,
        tags=tags,
    )
    set_committed_value(post, "group", group)
    set_committed_value(post, "user", user)
    return post


async def get_post(session: AsyncSession, slug: str) -> Post | None:
    """Return the post with `slug`, case-insensitively, with its group and author loaded."""
    slug = slug.lower()
    # skips the query for input no slug matches, including NUL, which Postgres rejects in
    # text parameters
    if not is_slug(slug):
        return None
    return await session.scalar(select(Post).where(Post.slug == slug).options(*_RELATIONS))


async def list_posts(
    session: AsyncSession,
    *,
    limit: int,
    group: Group | None = None,
    user: User | None = None,
    after: str | None = None,
) -> PostPage:
    """
    Return up to `limit` posts, newest first, with group and author loaded.

    With `group`, only posts in that group or a group under it (`anime` covers
    `anime.episodes`). With `user`, only that user's posts. `after` is a post slug,
    case-insensitive: the page starts with the post ordered right after it. Ties on
    `created_at` break on `id`, so every post has one position.
    Raises `PostNotFound` for an unknown `after`.
    """
    # one extra row tells whether a next page exists
    query = (
        select(Post)
        .options(*_RELATIONS)
        .order_by(Post.created_at.desc(), Post.id.desc())
        .limit(limit + 1)
    )
    if group is not None:
        # autoescape: "_" in a path is a LIKE wildcard otherwise
        subtree = select(Group.id).where(
            or_(
                Group.path == group.path,
                Group.path.startswith(f"{group.path}.", autoescape=True),
            )
        )
        query = query.where(Post.group_id.in_(subtree))
    if user is not None:
        query = query.where(Post.user_id == user.id)
    if after is not None:
        slug = after.lower()
        cursor = None
        # as in get_post
        if is_slug(slug):
            cursor = (
                await session.execute(select(Post.created_at, Post.id).where(Post.slug == slug))
            ).one_or_none()
        if cursor is None:
            raise PostNotFound(after)
        query = query.where(tuple_(Post.created_at, Post.id) < tuple_(cursor.created_at, cursor.id))

    rows = list(await session.scalars(query))
    if len(rows) > limit:
        return PostPage(rows[:limit], rows[limit - 1].slug)
    return PostPage(rows, None)
