"""A user's posts and comments together."""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import (
    ColumnElement,
    String,
    UnaryExpression,
    literal_column,
    or_,
    select,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.comments import COMMENT_ENTRY_RELATIONS
from endless_moe.data.posts import _RELATIONS
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post
from endless_moe.models.vote import CommentVote, PostVote


@dataclass(frozen=True)
class UserItemPage:
    # newest first
    items: list[Post | Comment]
    # None on the last page
    next_after: TimeCursor | None
    # None on the first page
    prev_before: TimeCursor | None = None


async def list_user_items(
    session: AsyncSession,
    *,
    user_id: int,
    limit: int,
    after: TimeCursor | None,
    before: TimeCursor | None,
    include_hidden_posts: bool,
    include_hidden_comments: bool,
) -> UserItemPage:
    """
    List a page of a user's posts and comments together, newest first.

    Posts come with their group, author and remover. Comments come with `COMMENT_ENTRY_RELATIONS`.

    `include_hidden_posts` and `include_hidden_comments` add removed items and those an admin
    deleted. Items the user deleted are always left out.

    Give only one of `after` and `before`. `after` lists older items than its time and `before`
    lists the closest newer ones. Items created at exactly that time are left out. If `limit` items
    or fewer are newer than `before`, the first page is returned.
    """
    posts = select(
        literal_column("'post'", String).label("kind"), Post.id.label("id"), Post.created_at
    ).where(
        Post.user_id == user_id,
        or_(Post.deleted_at.is_(None), Post.admin_deleted)
        if include_hidden_posts
        else Post.deleted_at.is_(None),
    )
    if not include_hidden_posts:
        posts = posts.where(Post.removed_at.is_(None))
    comments = select(
        literal_column("'comment'", String).label("kind"),
        Comment.id.label("id"),
        Comment.created_at,
    ).where(
        Comment.user_id == user_id,
        or_(Comment.deleted_at.is_(None), Comment.admin_deleted)
        if include_hidden_comments
        else Comment.deleted_at.is_(None),
    )
    if not include_hidden_comments:
        comments = comments.where(Comment.removed_at.is_(None))
    if after is not None:
        posts = posts.where(Post.created_at < after.at)
        comments = comments.where(Comment.created_at < after.at)
    if before is not None:
        posts = posts.where(Post.created_at > before.at)
        comments = comments.where(Comment.created_at > before.at)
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
            return await list_user_items(
                session,
                user_id=user_id,
                limit=limit,
                after=None,
                before=None,
                include_hidden_posts=include_hidden_posts,
                include_hidden_comments=include_hidden_comments,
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
        return UserItemPage(items, TimeCursor(shown[-1][2]), TimeCursor(shown[0][2]))
    prev_before = TimeCursor(shown[0][2]) if after is not None and shown else None
    if len(rows) > limit:
        return UserItemPage(items, TimeCursor(shown[-1][2]), prev_before)
    return UserItemPage(items, None, prev_before)


async def lock_deletion_items(
    session: AsyncSession, *, user_id: int, include_content: bool
) -> None:
    """
    Lock the posts and comments that deleting a user's account changes.

    Those are the ones they voted on. `include_content` adds the posts and comments they wrote and
    the posts they commented on. Lock the user first so that they can't add any meanwhile.
    """
    comments: ColumnElement[bool] = Comment.id.in_(
        select(CommentVote.comment_id).where(CommentVote.user_id == user_id)
    )
    posts: ColumnElement[bool] = Post.id.in_(
        select(PostVote.post_id).where(PostVote.user_id == user_id)
    )
    if include_content:
        own_comment = (Comment.user_id == user_id) & Comment.deleted_at.is_(None)
        comments = or_(comments, own_comment)
        posts = or_(
            posts,
            (Post.user_id == user_id) & Post.deleted_at.is_(None),
            Post.id.in_(select(Comment.post_id).where(own_comment)),
        )
    # all comments are locked before any post, each in id order. moderation, the voting job and
    # other account deletions also lock comments first, so they can't deadlock with this
    await session.execute(
        select(Comment.id).where(comments).order_by(Comment.id).with_for_update(key_share=True)
    )
    await session.execute(
        select(Post.id).where(posts).order_by(Post.id).with_for_update(key_share=True)
    )
