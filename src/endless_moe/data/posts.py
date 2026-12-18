"""
Post input normalization, creation, deletion, purging, and listing and post page queries.

Also the versions edits save: adding, listing and purging them.
"""

import re
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, cast

from sqlalchemy import CursorResult, delete, func, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.db import insert_with_slug
from endless_moe.errors import NotFound
from endless_moe.lib.slug import is_slug
from endless_moe.models.comment import Comment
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

# comments at this depth or deeper don't count as post activity
ACTIVITY_MAX_DEPTH = 5


class PostSort(StrEnum):
    ACTIVITY = "activity"
    NEW = "new"
    OLD = "old"
    COMMENTS = "comments"


_SORT_COLUMNS = {
    PostSort.ACTIVITY: Post.last_activity_at,
    PostSort.NEW: Post.created_at,
    PostSort.OLD: Post.created_at,
    PostSort.COMMENTS: Post.comment_count,
}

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
    `after` returns the next page. `None` when this is the last page. `new_comments` maps post
    ids to the viewer's new comment counts; posts without new comments are left out.
    """

    posts: list[Post]
    next_after: str | None
    new_comments: dict[int, int] = field(default_factory=dict)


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
    user_id: int,
    title: str,
    link: str | None,
    text: str | None,
    tags: list[str],
) -> Post:
    """Insert a post by user `user_id`; `group` is set on it as already loaded."""
    post = await insert_with_slug(
        session,
        Post,
        group_id=group.id,
        user_id=user_id,
        title=title,
        link=link,
        text=text,
        tags=tags,
    )
    set_committed_value(post, "group", group)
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
        .values(
            title=None,
            link=None,
            text=None,
            text_html=None,
            excerpt=None,
            tags=[],
            removal_reason=None,
        )
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount


async def get_post(session: AsyncSession, slug: str, *, lock: bool = False) -> Post | None:
    """
    Return the post with `slug`, case-insensitively, with its group, author and remover loaded.

    With `lock`, the post's row is locked until the transaction ends, and the returned post has
    the row's current values even if the session already held it.
    """
    slug = slug.lower()
    # skips the query when the input can't be a slug, including input with NUL, which
    # Postgres rejects in text parameters
    if not is_slug(slug):
        return None
    query = select(Post).where(Post.slug == slug)
    if lock:
        query = (
            query.options(
                joinedload(Post.group, innerjoin=True),
                joinedload(Post.user, innerjoin=True),
                joinedload(Post.removed_by),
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
    sort: PostSort = PostSort.NEW,
    since: datetime | None = None,
) -> PostPage:
    """
    Return up to `limit` posts ordered by `sort`, with group, author and remover loaded; removed
    posts are left out unless `include_removed`, and deleted posts unless
    `include_admin_deleted` and an admin deleted them (purged or not). Posts their author
    deleted are left out for every viewer.

    With `group`, only posts in that group or a group under it (`anime` covers
    `anime.episodes`). With `user`, only that user's posts. `after` is a post slug,
    case-insensitive: the page starts with the post ordered right after it, deleted or removed
    or not.
    `sort` orders by last activity, comment count or creation time, descending, except `OLD`,
    which is creation time ascending. Ties break on `id` in the same direction, so every post
    has one position. When the cursor post's `last_activity_at` or `comment_count` changed since
    the previous page was served, the next page starts from its new position, so posts can
    repeat or be skipped. With `since`, only posts created at or after it.
    Raises `PostNotFound` for an unknown `after`.
    """
    column = _SORT_COLUMNS[sort]
    ascending = sort is PostSort.OLD
    # one extra row tells whether a next page exists
    query = (
        select(Post)
        .where(
            or_(Post.deleted_at.is_(None), Post.admin_deleted)
            if include_admin_deleted
            else Post.deleted_at.is_(None)
        )
        .options(*_RELATIONS)
        .order_by(
            *((column.asc(), Post.id.asc()) if ascending else (column.desc(), Post.id.desc()))
        )
        .limit(limit + 1)
    )
    if since is not None:
        query = query.where(Post.created_at >= since)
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
                await session.execute(
                    select(column.label("value"), Post.id).where(Post.slug == slug)
                )
            ).one_or_none()
        if cursor is None:
            raise PostNotFound(after)
        position = tuple_(column, Post.id)
        cursor_position = tuple_(cursor.value, cursor.id)
        query = query.where(position > cursor_position if ascending else position < cursor_position)

    rows = list(await session.scalars(query))
    if len(rows) > limit:
        return PostPage(rows[:limit], rows[limit - 1].slug)
    return PostPage(rows, None)


async def refresh_post_activity(session: AsyncSession, post_ids: Collection[int]) -> None:
    """
    Recompute `comment_count` and `last_activity_at` of the posts in `post_ids` from their
    comments.

    Every path that changes a comment's visibility (creating, deleting, removing or restoring
    one) must call it, in the same transaction. Locks the post rows, in id order, before the
    recompute; callers hold their comment row locks first.
    """
    if not post_ids:
        return
    ids = sorted(post_ids)
    await session.execute(
        select(Post.id).where(Post.id.in_(ids)).order_by(Post.id).with_for_update(key_share=True)
    )
    visible = (
        (Comment.post_id == Post.id) & Comment.deleted_at.is_(None) & Comment.removed_at.is_(None)
    )
    await session.execute(
        update(Post)
        .where(Post.id.in_(ids))
        .values(
            comment_count=select(func.count(Comment.id)).where(visible).scalar_subquery(),
            last_activity_at=func.greatest(
                Post.created_at,
                func.coalesce(
                    select(func.max(Comment.created_at))
                    .where(visible, Comment.depth < ACTIVITY_MAX_DEPTH)
                    .scalar_subquery(),
                    Post.created_at,
                ),
            ),
        )
        .execution_options(synchronize_session=False)
    )
