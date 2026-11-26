"""
Post input normalization, creation, deletion, purging, and listing and post page queries.

Also the versions edits save: adding, listing and purging them.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, delete, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.db import insert_with_slug
from endless_moe.errors import NotFound
from endless_moe.lib.slug import is_slug
from endless_moe.models.group import Group
from endless_moe.models.post import Post
from endless_moe.models.post_edit import PostEdit
from endless_moe.models.user import User

# Post's relationships are lazy="raise"; every query that returns posts loads them. Inner
# joins for group and author: both foreign keys are NOT NULL.
_RELATIONS = (
    joinedload(Post.group, innerjoin=True),
    joinedload(Post.user, innerjoin=True),
    joinedload(Post.removed_by),
)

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
    """Insert a post; `group` and `user` are set on it as already loaded."""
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


async def delete_user_posts(session: AsyncSession, *, user: User, at: datetime) -> None:
    """Mark every post by `user` not already deleted as deleted at `at`."""
    await session.execute(
        update(Post).where(Post.user_id == user.id, Post.deleted_at.is_(None)).values(deleted_at=at)
    )


async def purge_deleted_posts(session: AsyncSession, *, before: datetime) -> int:
    """
    Erase the content and removal reason of posts deleted before `before` and not purged yet;
    return how many.

    The rows stay. Every live post has a title, so a NULL title marks a purged one.
    """
    result = await session.execute(
        update(Post)
        .where(Post.deleted_at < before, Post.title.is_not(None))
        .values(title=None, link=None, text=None, text_html=None, tags=[], removal_reason=None)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount


async def get_post(session: AsyncSession, slug: str, *, lock: bool = False) -> Post | None:
    """
    Return the post with `slug`, case-insensitively, with its group, author and remover loaded.

    With `lock`, the post's row is locked until the transaction ends, and the returned post has
    the row's current values even if the session already held it; the grants and open ban of
    the author and the remover are loaded too.
    """
    slug = slug.lower()
    # skips the query when the input can't be a slug, including input with NUL, which
    # Postgres rejects in text parameters
    if not is_slug(slug):
        return None
    query = select(Post).where(Post.slug == slug)
    if lock:
        # populate_existing reloads the author and remover too; when either is the current user,
        # a reload without grant_rows and open_ban would leave them unloaded for the page
        # rendered afterwards
        query = (
            query.options(
                joinedload(Post.group, innerjoin=True),
                joinedload(Post.user, innerjoin=True).options(
                    selectinload(User.grant_rows), selectinload(User.open_ban)
                ),
                joinedload(Post.removed_by).options(
                    selectinload(User.grant_rows), selectinload(User.open_ban)
                ),
            )
            # OF posts: the joined group and user rows stay unlocked, and Postgres can't lock
            # the nullable side of the remover's outer join
            .with_for_update(of=Post)
            .execution_options(populate_existing=True)
        )
    else:
        query = query.options(*_RELATIONS)
    return await session.scalar(query)


def add_post_edit(session: AsyncSession, post: Post, *, at: datetime) -> None:
    """Save `post`'s current text and tags as a version replaced at `at`; call before changing."""
    session.add(PostEdit(post_id=post.id, created_at=at, text=post.text, tags=list(post.tags)))


async def list_post_edits(session: AsyncSession, post: Post) -> list[PostEdit]:
    """Return the saved versions of `post`, newest first."""
    query = (
        select(PostEdit)
        .where(PostEdit.post_id == post.id)
        .order_by(PostEdit.created_at.desc(), PostEdit.id.desc())
    )
    return list(await session.scalars(query))


async def purge_post_edits(session: AsyncSession, *, before: datetime) -> int:
    """Delete post versions replaced before `before`; return how many."""
    result = await session.execute(
        delete(PostEdit)
        .where(PostEdit.created_at < before)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount


async def list_posts(
    session: AsyncSession,
    *,
    limit: int,
    group: Group | None = None,
    user: User | None = None,
    after: str | None = None,
    include_removed: bool = False,
    include_admin_deleted: bool = False,
) -> PostPage:
    """
    Return up to `limit` posts, newest first, with group, author and remover loaded; removed
    posts are left out unless `include_removed`, and deleted posts unless
    `include_admin_deleted` and an admin deleted them (purged or not). Posts their author
    deleted are left out for every viewer.

    With `group`, only posts in that group or a group under it (`anime` covers
    `anime.episodes`). With `user`, only that user's posts. `after` is a post slug,
    case-insensitive: the page starts with the post ordered right after it, deleted or removed
    or not.
    Ties on `created_at` break on `id`, so every post has one position.
    Raises `PostNotFound` for an unknown `after`.
    """
    # one extra row tells whether a next page exists
    query = (
        select(Post)
        .where(
            or_(Post.deleted_at.is_(None), Post.admin_deleted)
            if include_admin_deleted
            else Post.deleted_at.is_(None)
        )
        .options(*_RELATIONS)
        .order_by(Post.created_at.desc(), Post.id.desc())
        .limit(limit + 1)
    )
    if not include_removed:
        query = query.where(Post.removed_at.is_(None))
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
        # the cursor post may have been deleted or removed since the page linking here was
        # served; either way, its position is where the next page starts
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
