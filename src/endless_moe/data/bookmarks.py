"""Users' bookmarked posts and comments: adding, deleting and looking them up."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import String, UnaryExpression, delete, literal_column, select, union_all
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.comments import COMMENT_ENTRY_RELATIONS
from endless_moe.data.posts import _RELATIONS
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.bookmark import CommentBookmark, PostBookmark
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post


@dataclass(frozen=True)
class BookmarkedPostPage:
    """
    One page of a user's bookmarked posts, newest bookmark first. `next_after` is the position
    of the last post on this page, `None` when this is the last page. `prev_before` is the
    position of the first post, `None` on the first page.
    """

    posts: list[Post]
    next_after: TimeCursor | None
    prev_before: TimeCursor | None = None


@dataclass(frozen=True)
class BookmarkedCommentPage:
    """
    One page of a user's bookmarked comments, newest bookmark first. `next_after` is the
    position of the last comment on this page, `None` when this is the last page. `prev_before`
    is the position of the first comment, `None` on the first page.
    """

    comments: list[Comment]
    next_after: TimeCursor | None
    prev_before: TimeCursor | None = None


@dataclass(frozen=True)
class BookmarkedItemPage:
    """
    One page of a user's bookmarked posts and comments, newest bookmark first. `next_after` is
    the position of the last item on this page, `None` when this is the last page. `prev_before`
    is the position of the first item, `None` on the first page.
    """

    items: list[Post | Comment]
    next_after: TimeCursor | None
    prev_before: TimeCursor | None = None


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
    session: AsyncSession,
    *,
    user_id: int,
    limit: int,
    after: TimeCursor | None,
    before: TimeCursor | None,
) -> BookmarkedPostPage:
    """
    Return up to `limit` posts user `user_id` bookmarked, with group, author and remover
    loaded, ordered by bookmark time descending, ties by post id descending. Removed and
    deleted posts are included. With `after`, only bookmarks made before its time; two
    bookmarks made in the same microsecond can straddle a page break, and the later page
    then skips one of them. With `before`, in place of `after`, the `limit` bookmarks made after
    its time nearest to it; when fewer than `limit + 1` bookmarks come after it, the first page
    is returned instead.
    """
    query = (
        select(Post, PostBookmark.created_at)
        .join(PostBookmark, PostBookmark.post_id == Post.id)
        .where(PostBookmark.user_id == user_id)
        .options(*_RELATIONS)
        # one extra row tells whether a next page exists
        .limit(limit + 1)
    )
    if before is not None:
        # read backwards from the cursor, then put back in display order
        query = query.where(PostBookmark.created_at > before.at).order_by(
            PostBookmark.created_at.asc(), PostBookmark.post_id.asc()
        )
        rows = (await session.execute(query)).all()
        if len(rows) <= limit:
            return await list_bookmarked_posts(
                session, user_id=user_id, limit=limit, after=None, before=None
            )
        shown = rows[:limit][::-1]
        return BookmarkedPostPage(
            [post for post, _ in shown], TimeCursor(shown[-1][1]), TimeCursor(shown[0][1])
        )
    query = query.order_by(PostBookmark.created_at.desc(), PostBookmark.post_id.desc())
    if after is not None:
        query = query.where(PostBookmark.created_at < after.at)
    rows = (await session.execute(query)).all()
    posts = [post for post, _ in rows[:limit]]
    prev_before = TimeCursor(rows[0][1]) if after is not None and rows else None
    if len(rows) > limit:
        _, at = rows[limit - 1]
        return BookmarkedPostPage(posts, TimeCursor(at), prev_before)
    return BookmarkedPostPage(posts, None, prev_before)


async def list_bookmarked_comments(
    session: AsyncSession,
    *,
    user_id: int,
    limit: int,
    after: TimeCursor | None,
    before: TimeCursor | None,
) -> BookmarkedCommentPage:
    """
    Return up to `limit` comments user `user_id` bookmarked, with author, remover and post
    (with its group, author and remover) loaded, ordered by bookmark time descending, ties by
    comment id descending. Removed and deleted comments are included. With `after` or `before`,
    paged as in `list_bookmarked_posts`.
    """
    query = (
        select(Comment, CommentBookmark.created_at)
        .join(CommentBookmark, CommentBookmark.comment_id == Comment.id)
        .where(CommentBookmark.user_id == user_id)
        .options(*COMMENT_ENTRY_RELATIONS)
        # one extra row tells whether a next page exists
        .limit(limit + 1)
    )
    if before is not None:
        # read backwards from the cursor, then put back in display order
        query = query.where(CommentBookmark.created_at > before.at).order_by(
            CommentBookmark.created_at.asc(), CommentBookmark.comment_id.asc()
        )
        rows = (await session.execute(query)).all()
        if len(rows) <= limit:
            return await list_bookmarked_comments(
                session, user_id=user_id, limit=limit, after=None, before=None
            )
        shown = rows[:limit][::-1]
        return BookmarkedCommentPage(
            [comment for comment, _ in shown], TimeCursor(shown[-1][1]), TimeCursor(shown[0][1])
        )
    query = query.order_by(CommentBookmark.created_at.desc(), CommentBookmark.comment_id.desc())
    if after is not None:
        query = query.where(CommentBookmark.created_at < after.at)
    rows = (await session.execute(query)).all()
    comments = [comment for comment, _ in rows[:limit]]
    prev_before = TimeCursor(rows[0][1]) if after is not None and rows else None
    if len(rows) > limit:
        _, at = rows[limit - 1]
        return BookmarkedCommentPage(comments, TimeCursor(at), prev_before)
    return BookmarkedCommentPage(comments, None, prev_before)


async def list_bookmarked_items(
    session: AsyncSession,
    *,
    user_id: int,
    limit: int,
    after: TimeCursor | None,
    before: TimeCursor | None,
) -> BookmarkedItemPage:
    """
    Return up to `limit` posts and comments user `user_id` bookmarked, loaded as in
    `list_bookmarked_posts` and `list_bookmarked_comments`, ordered by bookmark time descending,
    ties by posts first, then by id descending. Removed and deleted items are included. With
    `after` or `before`, paged as in `list_bookmarked_posts`.
    """
    posts = select(
        literal_column("'post'", String).label("kind"),
        PostBookmark.post_id.label("id"),
        PostBookmark.created_at,
    ).where(PostBookmark.user_id == user_id)
    comments = select(
        literal_column("'comment'", String).label("kind"),
        CommentBookmark.comment_id.label("id"),
        CommentBookmark.created_at,
    ).where(CommentBookmark.user_id == user_id)
    if after is not None:
        posts = posts.where(PostBookmark.created_at < after.at)
        comments = comments.where(CommentBookmark.created_at < after.at)
    if before is not None:
        posts = posts.where(PostBookmark.created_at > before.at)
        comments = comments.where(CommentBookmark.created_at > before.at)
    # 'post' sorts after 'comment', so descending puts posts first. A `before` page reads
    # backwards from the cursor; its rows are put back in display order below.
    order: list[UnaryExpression[Any]] = [
        literal_column(name).asc() if before is not None else literal_column(name).desc()
        for name in ("created_at", "kind", "id")
    ]
    # one extra row tells whether a next page exists
    query = union_all(posts, comments).order_by(*order).limit(limit + 1)
    rows = (await session.execute(query)).all()
    if before is not None:
        if len(rows) <= limit:
            return await list_bookmarked_items(
                session, user_id=user_id, limit=limit, after=None, before=None
            )
        shown = rows[:limit][::-1]
    else:
        shown = rows[:limit]
    post_ids = [item_id for kind, item_id, _ in shown if kind == "post"]
    comment_ids = [item_id for kind, item_id, _ in shown if kind == "comment"]
    loaded: dict[tuple[str, int], Post | Comment] = {}
    if post_ids:
        for post in await session.scalars(
            select(Post).where(Post.id.in_(post_ids)).options(*_RELATIONS)
        ):
            loaded["post", post.id] = post
    if comment_ids:
        for comment in await session.scalars(
            select(Comment).where(Comment.id.in_(comment_ids)).options(*COMMENT_ENTRY_RELATIONS)
        ):
            loaded["comment", comment.id] = comment
    # an item deleted from the table between the two queries is left out
    items = [loaded[kind, item_id] for kind, item_id, _ in shown if (kind, item_id) in loaded]
    if before is not None:
        return BookmarkedItemPage(items, TimeCursor(shown[-1][2]), TimeCursor(shown[0][2]))
    prev_before = TimeCursor(shown[0][2]) if after is not None and shown else None
    if len(rows) > limit:
        return BookmarkedItemPage(items, TimeCursor(shown[-1][2]), prev_before)
    return BookmarkedItemPage(items, None, prev_before)
