"""A user's posts and comments listed together."""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import String, UnaryExpression, literal_column, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.comments import COMMENT_ENTRY_RELATIONS
from endless_moe.data.posts import _RELATIONS
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post


@dataclass(frozen=True)
class UserItemPage:
    """
    One page of a user's posts and comments, newest first. `next_after` is the position of the
    last item on this page, `None` when this is the last page. `prev_before` is the position of
    the first item, `None` on the first page.
    """

    items: list[Post | Comment]
    next_after: TimeCursor | None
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
    Return up to `limit` posts and comments by user `user_id`, loaded as in `list_user_posts`
    and `list_user_comments`, ordered by creation time descending, ties by posts first, then by
    id descending. Each kind's removed and admin-deleted items are included only with its
    `include_hidden_*` flag; items their author deleted are left out. With `after`, only items
    created before its time. With `before`, in place of `after`, the `limit` items created after
    its time nearest to it; when fewer than `limit + 1` items come after it, the first page is
    returned instead.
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
