from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import (
    CursorResult,
    String,
    UnaryExpression,
    delete,
    func,
    literal_column,
    select,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.comments import COMMENT_ENTRY_RELATIONS
from endless_moe.data.posts import _RELATIONS
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post
from endless_moe.models.vote import CommentVote, PostVote


@dataclass(frozen=True)
class ClosedVoting:
    # items closed
    posts: int
    comments: int
    # votes deleted
    votes: int


@dataclass(frozen=True)
class VotedPostPage:
    # newest vote first
    posts: list[Post]
    # None on the last page
    next_after: TimeCursor | None
    # None on the first page
    prev_before: TimeCursor | None = None


@dataclass(frozen=True)
class VotedCommentPage:
    # newest vote first
    comments: list[Comment]
    # None on the last page
    next_after: TimeCursor | None
    # None on the first page
    prev_before: TimeCursor | None = None


@dataclass(frozen=True)
class VotedItemPage:
    # newest vote first
    items: list[Post | Comment]
    # None on the last page
    next_after: TimeCursor | None
    # None on the first page
    prev_before: TimeCursor | None = None


async def lock_item(session: AsyncSession, item: Post | Comment) -> None:
    """
    Lock a post or comment until the transaction ends.

    The columns that voting reads or sets are loaded again because they can change while waiting for
    the lock.
    """
    model = type(item)
    # new comments and votes can still reference the row under this kind of lock
    await session.execute(
        select(model.id).where(model.id == item.id).with_for_update(key_share=True)
    )
    # with an outdated `vote_count`, a new count equal to the old value wouldn't be saved
    await session.refresh(item, ["deleted_at", "removed_at", "voting_closed", "vote_count"])


async def add_vote(
    session: AsyncSession, item: Post | Comment, *, user_id: int, at: datetime
) -> None:
    """Vote on an item. If the user already voted on it, the old vote keeps its time."""
    if isinstance(item, Post):
        await session.execute(
            insert(PostVote)
            .values(post_id=item.id, user_id=user_id, created_at=at)
            .on_conflict_do_nothing(index_elements=["post_id", "user_id"])
        )
    else:
        await session.execute(
            insert(CommentVote)
            .values(comment_id=item.id, user_id=user_id, created_at=at)
            .on_conflict_do_nothing(index_elements=["comment_id", "user_id"])
        )


async def delete_vote(session: AsyncSession, item: Post | Comment, *, user_id: int) -> None:
    if isinstance(item, Post):
        await session.execute(
            delete(PostVote).where(PostVote.post_id == item.id, PostVote.user_id == user_id)
        )
    else:
        await session.execute(
            delete(CommentVote).where(
                CommentVote.comment_id == item.id, CommentVote.user_id == user_id
            )
        )


async def count_votes(session: AsyncSession, item: Post | Comment) -> int:
    """Count an item's vote rows. Closed items have none, so use their `vote_count`."""
    if isinstance(item, Post):
        query = select(func.count()).where(PostVote.post_id == item.id)
    else:
        query = select(func.count()).where(CommentVote.comment_id == item.id)
    return (await session.execute(query)).scalar_one()


async def list_voted_post_ids(
    session: AsyncSession, *, user_id: int, post_ids: Collection[int]
) -> set[int]:
    """Return which of `post_ids` the user has voted on."""
    if not post_ids:
        return set()
    return set(
        await session.scalars(
            select(PostVote.post_id).where(
                PostVote.user_id == user_id, PostVote.post_id.in_(post_ids)
            )
        )
    )


async def list_voted_comment_ids(
    session: AsyncSession, *, user_id: int, comment_ids: Collection[int]
) -> set[int]:
    """Return which of `comment_ids` the user has voted on."""
    if not comment_ids:
        return set()
    return set(
        await session.scalars(
            select(CommentVote.comment_id).where(
                CommentVote.user_id == user_id, CommentVote.comment_id.in_(comment_ids)
            )
        )
    )


async def list_voted_posts(
    session: AsyncSession,
    *,
    user_id: int,
    limit: int,
    after: TimeCursor | None,
    before: TimeCursor | None,
) -> VotedPostPage:
    """
    List a page of the posts a user voted on, newest vote first.

    Group, author and remover are loaded. Removed and deleted posts are left out.

    Give only one of `after` and `before`. `after` lists older votes than its time and `before`
    lists the closest newer ones. Votes made at exactly that time are left out. If `limit` votes
    or fewer are newer than `before`, the first page is returned.
    """
    query = (
        select(Post, PostVote.created_at)
        .join(PostVote, PostVote.post_id == Post.id)
        .where(PostVote.user_id == user_id, Post.deleted_at.is_(None), Post.removed_at.is_(None))
        .options(*_RELATIONS)
        # one extra row tells whether a next page exists
        .limit(limit + 1)
    )
    if before is not None:
        # read backwards from the cursor, then put back in display order
        query = query.where(PostVote.created_at > before.at).order_by(
            PostVote.created_at.asc(), PostVote.post_id.asc()
        )
        rows = (await session.execute(query)).all()
        if len(rows) <= limit:
            return await list_voted_posts(
                session, user_id=user_id, limit=limit, after=None, before=None
            )
        shown = rows[:limit][::-1]
        return VotedPostPage(
            [post for post, _ in shown], TimeCursor(shown[-1][1]), TimeCursor(shown[0][1])
        )
    query = query.order_by(PostVote.created_at.desc(), PostVote.post_id.desc())
    if after is not None:
        query = query.where(PostVote.created_at < after.at)
    rows = (await session.execute(query)).all()
    posts = [post for post, _ in rows[:limit]]
    prev_before = TimeCursor(rows[0][1]) if after is not None and rows else None
    if len(rows) > limit:
        _, at = rows[limit - 1]
        return VotedPostPage(posts, TimeCursor(at), prev_before)
    return VotedPostPage(posts, None, prev_before)


async def list_voted_comments(
    session: AsyncSession,
    *,
    user_id: int,
    limit: int,
    after: TimeCursor | None,
    before: TimeCursor | None,
) -> VotedCommentPage:
    """
    List a page of the comments a user voted on, newest vote first.

    `COMMENT_ENTRY_RELATIONS` are loaded. Removed and deleted comments are left out.

    Give only one of `after` and `before`. `after` lists older votes than its time and `before`
    lists the closest newer ones. Votes made at exactly that time are left out. If `limit` votes
    or fewer are newer than `before`, the first page is returned.
    """
    query = (
        select(Comment, CommentVote.created_at)
        .join(CommentVote, CommentVote.comment_id == Comment.id)
        .where(
            CommentVote.user_id == user_id,
            Comment.deleted_at.is_(None),
            Comment.removed_at.is_(None),
        )
        .options(*COMMENT_ENTRY_RELATIONS)
        # one extra row tells whether a next page exists
        .limit(limit + 1)
    )
    if before is not None:
        # read backwards from the cursor, then put back in display order
        query = query.where(CommentVote.created_at > before.at).order_by(
            CommentVote.created_at.asc(), CommentVote.comment_id.asc()
        )
        rows = (await session.execute(query)).all()
        if len(rows) <= limit:
            return await list_voted_comments(
                session, user_id=user_id, limit=limit, after=None, before=None
            )
        shown = rows[:limit][::-1]
        return VotedCommentPage(
            [comment for comment, _ in shown], TimeCursor(shown[-1][1]), TimeCursor(shown[0][1])
        )
    query = query.order_by(CommentVote.created_at.desc(), CommentVote.comment_id.desc())
    if after is not None:
        query = query.where(CommentVote.created_at < after.at)
    rows = (await session.execute(query)).all()
    comments = [comment for comment, _ in rows[:limit]]
    prev_before = TimeCursor(rows[0][1]) if after is not None and rows else None
    if len(rows) > limit:
        _, at = rows[limit - 1]
        return VotedCommentPage(comments, TimeCursor(at), prev_before)
    return VotedCommentPage(comments, None, prev_before)


async def list_voted_items(
    session: AsyncSession,
    *,
    user_id: int,
    limit: int,
    after: TimeCursor | None,
    before: TimeCursor | None,
) -> VotedItemPage:
    """
    List a page of the posts and comments a user voted on together, newest vote first.

    Posts come with their group, author and remover. Comments come with `COMMENT_ENTRY_RELATIONS`.
    Removed and deleted items are left out.

    Give only one of `after` and `before`. `after` lists older votes than its time and `before`
    lists the closest newer ones. Votes made at exactly that time are left out. If `limit` votes
    or fewer are newer than `before`, the first page is returned.
    """
    posts = (
        select(
            literal_column("'post'", String).label("kind"),
            PostVote.post_id.label("id"),
            PostVote.created_at,
        )
        .join(Post, Post.id == PostVote.post_id)
        .where(PostVote.user_id == user_id, Post.deleted_at.is_(None), Post.removed_at.is_(None))
    )
    comments = (
        select(
            literal_column("'comment'", String).label("kind"),
            CommentVote.comment_id.label("id"),
            CommentVote.created_at,
        )
        .join(Comment, Comment.id == CommentVote.comment_id)
        .where(
            CommentVote.user_id == user_id,
            Comment.deleted_at.is_(None),
            Comment.removed_at.is_(None),
        )
    )
    if after is not None:
        posts = posts.where(PostVote.created_at < after.at)
        comments = comments.where(CommentVote.created_at < after.at)
    if before is not None:
        posts = posts.where(PostVote.created_at > before.at)
        comments = comments.where(CommentVote.created_at > before.at)
    # 'post' sorts after 'comment' so descending order puts posts first in a tie. a `before` page
    # reads backwards from its cursor, then is put back in display order
    order: list[UnaryExpression[Any]] = [
        literal_column(name).asc() if before is not None else literal_column(name).desc()
        for name in ("created_at", "kind", "id")
    ]
    # one extra row tells whether a next page exists
    query = union_all(posts, comments).order_by(*order).limit(limit + 1)
    rows = (await session.execute(query)).all()
    if before is not None:
        if len(rows) <= limit:
            return await list_voted_items(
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
        return VotedItemPage(items, TimeCursor(shown[-1][2]), TimeCursor(shown[0][2]))
    prev_before = TimeCursor(shown[0][2]) if after is not None and shown else None
    if len(rows) > limit:
        return VotedItemPage(items, TimeCursor(shown[-1][2]), prev_before)
    return VotedItemPage(items, None, prev_before)


async def delete_user_votes(session: AsyncSession, *, user_id: int, open_after: datetime) -> None:
    """
    Delete a user's votes and recount the items that are still open.

    Those are the ones created after `open_after` that the daily job hasn't closed. The others keep
    their total.

    Call `lock_deletion_items` first. A vote committed during the recount would be missed without
    its locks.
    """
    comment_ids = list(
        await session.scalars(
            select(Comment.id).where(
                Comment.id.in_(
                    select(CommentVote.comment_id).where(CommentVote.user_id == user_id)
                ),
                Comment.voting_closed.is_(False),
                Comment.created_at > open_after,
            )
        )
    )
    post_ids = list(
        await session.scalars(
            select(Post.id).where(
                Post.id.in_(select(PostVote.post_id).where(PostVote.user_id == user_id)),
                Post.voting_closed.is_(False),
                Post.created_at > open_after,
            )
        )
    )
    await session.execute(delete(CommentVote).where(CommentVote.user_id == user_id))
    await session.execute(delete(PostVote).where(PostVote.user_id == user_id))
    if comment_ids:
        await session.execute(
            update(Comment)
            .where(Comment.id.in_(comment_ids))
            .values(
                vote_count=select(func.count())
                .where(CommentVote.comment_id == Comment.id)
                .scalar_subquery()
            )
            .execution_options(synchronize_session=False)
        )
    if post_ids:
        await session.execute(
            update(Post)
            .where(Post.id.in_(post_ids))
            .values(
                vote_count=select(func.count()).where(PostVote.post_id == Post.id).scalar_subquery()
            )
            .execution_options(synchronize_session=False)
        )


async def close_old_items(session: AsyncSession, *, before: datetime) -> ClosedVoting:
    """
    Close voting on items created at or before `before`, then delete the votes of closed items.

    Every `vote_count` stays as it is.
    """
    old_comments = (Comment.voting_closed.is_(False), Comment.created_at <= before)
    # locked in the same order as `lock_deletion_items` so that this can't deadlock with an account
    # deletion. the update locks rows in any order
    await session.execute(
        select(Comment.id).where(*old_comments).order_by(Comment.id).with_for_update(key_share=True)
    )
    comments = await session.execute(
        update(Comment)
        .where(*old_comments)
        .values(voting_closed=True)
        .execution_options(synchronize_session=False)
    )
    comment_votes = await session.execute(
        delete(CommentVote)
        .where(CommentVote.comment_id.in_(select(Comment.id).where(Comment.voting_closed)))
        .execution_options(synchronize_session=False)
    )
    old_posts = (Post.voting_closed.is_(False), Post.created_at <= before)
    await session.execute(
        select(Post.id).where(*old_posts).order_by(Post.id).with_for_update(key_share=True)
    )
    posts = await session.execute(
        update(Post)
        .where(*old_posts)
        .values(voting_closed=True)
        .execution_options(synchronize_session=False)
    )
    post_votes = await session.execute(
        delete(PostVote)
        .where(PostVote.post_id.in_(select(Post.id).where(Post.voting_closed)))
        .execution_options(synchronize_session=False)
    )
    return ClosedVoting(
        posts=cast(CursorResult[Any], posts).rowcount,
        comments=cast(CursorResult[Any], comments).rowcount,
        votes=cast(CursorResult[Any], comment_votes).rowcount
        + cast(CursorResult[Any], post_votes).rowcount,
    )
