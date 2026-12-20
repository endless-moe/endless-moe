"""Users' bookmarked posts and comments: adding, deleting and looking them up."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Self

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from endless_moe.data.posts import _RELATIONS
from endless_moe.models.bookmark import CommentBookmark, PostBookmark
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class BookmarkCursor:
    """
    A position on a bookmarks page: a bookmark's time. Written in URLs as microseconds since
    the epoch.
    """

    at: datetime

    @classmethod
    def parse(cls, value: str) -> Self | None:
        """Return the cursor `str` wrote as `value`; `None` for a value `str` never writes."""
        # isdigit alone accepts non-ASCII digits, which int() also reads; int() refuses over
        # 4300 digits, and 20 is past any datetime
        if not (value.isascii() and value.isdigit() and len(value) <= 20):
            return None
        try:
            return cls(_EPOCH + timedelta(microseconds=int(value)))
        except OverflowError:
            return None

    def __str__(self) -> str:
        return str((self.at - _EPOCH) // timedelta(microseconds=1))


@dataclass(frozen=True)
class BookmarkedPostPage:
    """
    One page of a user's bookmarked posts, newest bookmark first. `next_after` is the position
    of the last post on this page, `None` when this is the last page.
    """

    posts: list[Post]
    next_after: BookmarkCursor | None


@dataclass(frozen=True)
class BookmarkedCommentPage:
    """
    One page of a user's bookmarked comments, newest bookmark first. `next_after` is the
    position of the last comment on this page, `None` when this is the last page.
    """

    comments: list[Comment]
    next_after: BookmarkCursor | None


async def add_post_bookmark(
    session: AsyncSession, *, user_id: int, post_id: int, at: datetime
) -> None:
    """Bookmark post `post_id` for user `user_id` at `at`; an existing one stays as is."""
    await session.execute(
        insert(PostBookmark)
        .values(user_id=user_id, post_id=post_id, created_at=at)
        .on_conflict_do_nothing(index_elements=["user_id", "post_id"])
    )


async def delete_post_bookmark(session: AsyncSession, *, user_id: int, post_id: int) -> None:
    """Delete user `user_id`'s bookmark of post `post_id`, if there is one."""
    await session.execute(
        delete(PostBookmark).where(PostBookmark.user_id == user_id, PostBookmark.post_id == post_id)
    )


async def add_comment_bookmark(
    session: AsyncSession, *, user_id: int, comment_id: int, at: datetime
) -> None:
    """Bookmark comment `comment_id` for user `user_id` at `at`; an existing one stays as is."""
    await session.execute(
        insert(CommentBookmark)
        .values(user_id=user_id, comment_id=comment_id, created_at=at)
        .on_conflict_do_nothing(index_elements=["user_id", "comment_id"])
    )


async def delete_comment_bookmark(session: AsyncSession, *, user_id: int, comment_id: int) -> None:
    """Delete user `user_id`'s bookmark of comment `comment_id`, if there is one."""
    await session.execute(
        delete(CommentBookmark).where(
            CommentBookmark.user_id == user_id, CommentBookmark.comment_id == comment_id
        )
    )


async def list_bookmarked_post_ids(
    session: AsyncSession, *, user_id: int, post_ids: Collection[int]
) -> set[int]:
    """Return those of `post_ids` that user `user_id` has bookmarked."""
    if not post_ids:
        return set()
    return set(
        await session.scalars(
            select(PostBookmark.post_id).where(
                PostBookmark.user_id == user_id, PostBookmark.post_id.in_(post_ids)
            )
        )
    )


async def list_bookmarked_comment_ids(
    session: AsyncSession, *, user_id: int, comment_ids: Collection[int]
) -> set[int]:
    """Return those of `comment_ids` that user `user_id` has bookmarked."""
    if not comment_ids:
        return set()
    return set(
        await session.scalars(
            select(CommentBookmark.comment_id).where(
                CommentBookmark.user_id == user_id, CommentBookmark.comment_id.in_(comment_ids)
            )
        )
    )


async def delete_user_bookmarks(session: AsyncSession, *, user_id: int) -> None:
    """Delete every post and comment bookmark of user `user_id`."""
    await session.execute(delete(PostBookmark).where(PostBookmark.user_id == user_id))
    await session.execute(delete(CommentBookmark).where(CommentBookmark.user_id == user_id))


async def list_bookmarked_posts(
    session: AsyncSession, *, user_id: int, limit: int, after: BookmarkCursor | None
) -> BookmarkedPostPage:
    """
    Return up to `limit` posts user `user_id` bookmarked, with group, author and remover
    loaded, ordered by bookmark time descending, ties by post id descending. Removed and
    deleted posts are included. With `after`, only bookmarks made before its time; two
    bookmarks made in the same microsecond can straddle a page break, and the later page
    then skips one of them.
    """
    query = (
        select(Post, PostBookmark.created_at)
        .join(PostBookmark, PostBookmark.post_id == Post.id)
        .where(PostBookmark.user_id == user_id)
        .options(*_RELATIONS)
        .order_by(PostBookmark.created_at.desc(), PostBookmark.post_id.desc())
        # one extra row tells whether a next page exists
        .limit(limit + 1)
    )
    if after is not None:
        query = query.where(PostBookmark.created_at < after.at)
    rows = (await session.execute(query)).all()
    posts = [post for post, _ in rows[:limit]]
    if len(rows) > limit:
        _, at = rows[limit - 1]
        return BookmarkedPostPage(posts, BookmarkCursor(at))
    return BookmarkedPostPage(posts, None)


async def list_bookmarked_comments(
    session: AsyncSession, *, user_id: int, limit: int, after: BookmarkCursor | None
) -> BookmarkedCommentPage:
    """
    Return up to `limit` comments user `user_id` bookmarked, with author, remover and post
    (with its group, author and remover) loaded, ordered by bookmark time descending, ties by
    comment id descending. Removed and deleted comments are included. With `after`, only
    bookmarks made before its time, as in `list_bookmarked_posts`.
    """
    query = (
        select(Comment, CommentBookmark.created_at)
        .join(CommentBookmark, CommentBookmark.comment_id == Comment.id)
        .where(CommentBookmark.user_id == user_id)
        .options(
            joinedload(Comment.user, innerjoin=True),
            joinedload(Comment.removed_by),
            joinedload(Comment.post, innerjoin=True).options(*_RELATIONS),
        )
        .order_by(CommentBookmark.created_at.desc(), CommentBookmark.comment_id.desc())
        # one extra row tells whether a next page exists
        .limit(limit + 1)
    )
    if after is not None:
        query = query.where(CommentBookmark.created_at < after.at)
    rows = (await session.execute(query)).all()
    comments = [comment for comment, _ in rows[:limit]]
    if len(rows) > limit:
        _, at = rows[limit - 1]
        return BookmarkedCommentPage(comments, BookmarkCursor(at))
    return BookmarkedCommentPage(comments, None)
