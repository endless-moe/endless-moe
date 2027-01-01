"""Posts, their listings and the versions that edits save."""

import re
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast

from sqlalchemy import (
    ColumnElement,
    CursorResult,
    String,
    delete,
    exists,
    func,
    or_,
    select,
    tuple_,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.data.listing_ignores import not_ignored
from endless_moe.db import insert_with_slug
from endless_moe.errors import NotFound
from endless_moe.lib.cursors import TimeCursor
from endless_moe.lib.slug import is_slug
from endless_moe.models.comment import Comment
from endless_moe.models.group import Group
from endless_moe.models.ignore import PostIgnore
from endless_moe.models.listing import FilterKind, ListingFilter, PostSort
from endless_moe.models.post import Post
from endless_moe.models.post_edit import PostEdit
from endless_moe.models.user import User

# every query that returns posts has to load these because the relationships are lazy="raise".
# group_id and user_id are never NULL so those two can be inner joins
_RELATIONS = (
    joinedload(Post.group, innerjoin=True),
    joinedload(Post.user, innerjoin=True),
    joinedload(Post.removed_by),
)

# comments at this depth or deeper don't count as post activity
ACTIVITY_MAX_DEPTH = 5

_SORT_COLUMNS = {
    PostSort.ACTIVITY: Post.last_activity_at,
    PostSort.NEW: Post.created_at,
    PostSort.OLD: Post.created_at,
    PostSort.COMMENTS: Post.comment_count,
    PostSort.VOTES: Post.vote_count,
}

# an RFC 3986 scheme and "://". looking for "://" alone would also match inside a query string
_SCHEME_PREFIX = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")


class PostNotFound(NotFound):
    def __init__(self, slug: str) -> None:
        super().__init__(f"no post {slug}")
        self.slug = slug


@dataclass(frozen=True)
class PostPage:
    posts: list[Post]
    # the last post's slug or None on the last page
    next_after: str | None
    # number of comments new to the viewer by post id. posts without any are left out
    new_comments: dict[int, int] = field(default_factory=dict)
    # the first post's slug or None on the first page
    prev_before: str | None = None
    # whether any of the viewer's ignored tags or domains apply to this listing
    ignores_apply: bool = False


@dataclass(frozen=True)
class UserPostPage:
    # newest first
    posts: list[Post]
    # None on the last page
    next_after: TimeCursor | None
    # None on the first page
    prev_before: TimeCursor | None = None


def normalize_link(raw: str) -> str | None:
    """Trim a link and add `https://` if it has no scheme. A blank link becomes None."""
    link = raw.strip()
    if not link:
        return None
    return link if _SCHEME_PREFIX.match(link) else f"https://{link}"


def normalize_text(raw: str) -> str | None:
    """Normalize line breaks and drop trailing whitespace. Blank text becomes None."""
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
    await session.execute(
        update(Post).where(Post.user_id == user.id, Post.deleted_at.is_(None)).values(deleted_at=at)
    )


async def purge_deleted_posts(session: AsyncSession, *, before: datetime) -> int:
    """
    Erase the content of posts deleted before `before` and return how many.

    The rows stay. Only purged posts have a NULL title.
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
    Get a post with its group, author and remover loaded.

    With `lock`, the row stays locked until the transaction ends. Its values are read again even if
    the session already had the post.
    """
    slug = slug.lower()
    # skip the query when the input can't be a slug. Postgres rejects text containing NUL
    if not is_slug(slug):
        return None
    query = select(Post).where(Post.slug == slug).options(*_RELATIONS)
    if lock:
        # locked by its own query, without the joins. a locking query that waits for another
        # transaction checks the changed post against the group and user rows it joined before the
        # wait. a post moved in that time wouldn't be found because its old group no longer matches.
        # one removed in that time would come back without its remover
        await session.execute(select(Post.id).where(Post.slug == slug).with_for_update())
        query = query.execution_options(populate_existing=True)
    return await session.scalar(query)


def add_post_edit(session: AsyncSession, post: Post, *, at: datetime) -> None:
    """Save the current text and tags as a version replaced at `at`. Call before changing them."""
    session.add(PostEdit(post_id=post.id, created_at=at, text=post.text, tags=list(post.tags)))


async def list_post_edits(session: AsyncSession, post: Post) -> list[PostEdit]:
    """List a post's saved versions, newest first."""
    query = (
        select(PostEdit)
        .where(PostEdit.post_id == post.id)
        .order_by(PostEdit.created_at.desc(), PostEdit.id.desc())
    )
    return list(await session.scalars(query))


async def purge_post_edits(session: AsyncSession, *, before: datetime) -> int:
    """Delete post versions replaced before `before` and return how many."""
    result = await session.execute(
        delete(PostEdit)
        .where(PostEdit.created_at < before)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount


def _matches_filter(listing_filter: ListingFilter) -> ColumnElement[bool]:
    # these have to be the expressions of the indexes in models/post.py. `<@` is true for the same
    # path and for the ones below it
    if listing_filter.kind is FilterKind.TAG:
        return func.tag_paths(Post.tags).bool_op("<@")(func.tag_path(listing_filter.value))
    return func.domain_path(func.link_host(Post.link)).bool_op("<@")(
        func.domain_path(listing_filter.value)
    )


async def list_posts(
    session: AsyncSession,
    *,
    limit: int,
    group_ids: Collection[int] | None = None,
    after: str | None = None,
    before: str | None = None,
    include_removed: bool = False,
    include_admin_deleted: bool = False,
    sort: PostSort = PostSort.NEW,
    since: datetime | None = None,
    ignored_by: int | None = None,
    listing_ignores_of: int | None = None,
    listing_filter: ListingFilter | None = None,
) -> PostPage:
    """
    List a page of posts with group, author and remover loaded.

    Posts deleted by their author are always left out. `include_admin_deleted` adds the ones an
    admin deleted, even if they're purged. `group_ids` limits the page to those groups. An empty
    collection gives an empty page and None means every group.

    `ignored_by` is the id of a user whose ignored posts are left out. `listing_ignores_of` is the
    id of a user whose ignored tags and domains hide posts.

    `after` and `before` are post slugs. Give only one. The page starts right after the `after` post
    or ends right before the `before` post. If `limit` posts or fewer come before the `before` post,
    the first page is returned.

    Ties are ordered by id in the same direction as `sort` so that every post has one position. The
    cursor post moves if the value it's sorted by changed after its page was served. The next page
    starts from the new position, which can repeat or skip posts.
    """
    if group_ids is not None and not group_ids:
        return PostPage([], None)
    column = _SORT_COLUMNS[sort]
    # a `before` page reads backwards from its cursor, then is put back in display order
    ascending = (sort is PostSort.OLD) != (before is not None)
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
    if group_ids is not None:
        query = query.where(Post.group_id.in_(group_ids))
    if ignored_by is not None:
        query = query.where(
            ~exists().where(PostIgnore.user_id == ignored_by, PostIgnore.post_id == Post.id)
        )
    if listing_ignores_of is not None:
        query = query.where(not_ignored(user_id=listing_ignores_of, viewed=listing_filter))
    if listing_filter is not None:
        query = query.where(_matches_filter(listing_filter))
    cursor_slug = before if before is not None else after
    if cursor_slug is not None:
        slug = cursor_slug.lower()
        cursor = None
        # finds deleted, removed and ignored posts too. that can happen to the cursor post after the
        # page linking here was served and its position still works
        # skip the query when the input can't be a slug. Postgres rejects text containing NUL
        if is_slug(slug):
            cursor = (
                await session.execute(
                    select(column.label("value"), Post.id).where(Post.slug == slug)
                )
            ).one_or_none()
        if cursor is None:
            raise PostNotFound(cursor_slug)
        position = tuple_(column, Post.id)
        cursor_position = tuple_(cursor.value, cursor.id)
        query = query.where(position > cursor_position if ascending else position < cursor_position)

    rows = list(await session.scalars(query))
    if before is not None:
        if len(rows) <= limit:
            return await list_posts(
                session,
                limit=limit,
                group_ids=group_ids,
                include_removed=include_removed,
                include_admin_deleted=include_admin_deleted,
                sort=sort,
                since=since,
                ignored_by=ignored_by,
                listing_ignores_of=listing_ignores_of,
                listing_filter=listing_filter,
            )
        shown = rows[:limit][::-1]
        return PostPage(shown, shown[-1].slug, prev_before=shown[0].slug)
    prev_before = rows[0].slug if after is not None and rows else None
    if len(rows) > limit:
        return PostPage(rows[:limit], rows[limit - 1].slug, prev_before=prev_before)
    return PostPage(rows, None, prev_before=prev_before)


async def list_user_posts(
    session: AsyncSession,
    *,
    user_id: int,
    limit: int,
    after: TimeCursor | None,
    before: TimeCursor | None,
    include_hidden: bool,
) -> UserPostPage:
    """
    List a page of a user's posts, newest first, with group, author and remover loaded.

    `include_hidden` adds removed posts and those an admin deleted. Posts the user deleted are
    always left out.

    Give only one of `after` and `before`. `after` lists older posts than its time and
    `before` lists the closest newer ones. Posts created at exactly that time are left out. If
    `limit` posts or fewer are newer than `before`, the first page is returned.
    """
    query = (
        select(Post)
        .where(
            Post.user_id == user_id,
            or_(Post.deleted_at.is_(None), Post.admin_deleted)
            if include_hidden
            else Post.deleted_at.is_(None),
        )
        .options(*_RELATIONS)
        # one extra row tells whether a next page exists
        .limit(limit + 1)
    )
    if not include_hidden:
        query = query.where(Post.removed_at.is_(None))
    if before is not None:
        # read backwards from the cursor, then put back in display order
        query = query.where(Post.created_at > before.at).order_by(
            Post.created_at.asc(), Post.id.asc()
        )
        rows = list(await session.scalars(query))
        if len(rows) <= limit:
            return await list_user_posts(
                session,
                user_id=user_id,
                limit=limit,
                after=None,
                before=None,
                include_hidden=include_hidden,
            )
        shown = rows[:limit][::-1]
        return UserPostPage(
            shown, TimeCursor(shown[-1].created_at), TimeCursor(shown[0].created_at)
        )
    query = query.order_by(Post.created_at.desc(), Post.id.desc())
    if after is not None:
        query = query.where(Post.created_at < after.at)
    rows = list(await session.scalars(query))
    prev_before = TimeCursor(rows[0].created_at) if after is not None and rows else None
    if len(rows) > limit:
        return UserPostPage(rows[:limit], TimeCursor(rows[limit - 1].created_at), prev_before)
    return UserPostPage(rows, None, prev_before)


async def list_subtags_in_use(
    session: AsyncSession,
    *,
    parent: str,
    text: str,
    exclude: Collection[str],
    max_length: int,
    limit: int,
) -> list[str]:
    """
    List the sub-tags of `parent` that contain `text`, from posts that aren't deleted or removed.

    They come without the `parent.` prefix. The ones starting with `text` are first, then the most
    used. An empty `text` matches all of them.

    `exclude` has whole tags to leave out together with their sub-tags. `max_length` is for the
    part after the prefix.
    """
    prefix = f"{parent}."
    used = (
        select(func.unnest(Post.tags, type_=String).label("tag"))
        .where(Post.deleted_at.is_(None), Post.removed_at.is_(None))
        .subquery("used")
    )
    tag = used.c.tag
    subtag = func.substr(tag, len(prefix) + 1, type_=String)
    query = (
        select(tag)
        .where(
            tag.startswith(prefix, autoescape=True),
            subtag.contains(text, autoescape=True),
            func.length(subtag) <= max_length,
            # one condition per excluded tag. the "." keeps "video.old" from matching "video.older"
            *(~or_(tag == path, tag.startswith(f"{path}.", autoescape=True)) for path in exclude),
        )
        # grouping by `subtag` would fail. its bound parameters get new numbers in ORDER BY, so
        # Postgres wouldn't see the two as the same expression
        .group_by(tag)
        .order_by(subtag.startswith(text, autoescape=True).desc(), func.count().desc(), tag)
        .limit(limit)
    )
    return [found.removeprefix(prefix) for found in await session.scalars(query)]


async def refresh_post_activity(session: AsyncSession, post_ids: Collection[int]) -> None:
    """
    Recompute `comment_count` and `last_activity_at` from the posts' comments.

    Call it in the same transaction as any change that shows or hides a comment. Lock the comments
    before calling. Taking the locks in another order could deadlock with other callers.
    """
    if not post_ids:
        return
    # locked in id order so that two calls that share posts can't deadlock. the update can't take
    # these locks itself because after waiting for one it would miss comments committed meanwhile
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
