"""Users' ignored posts: adding, deleting and looking them up."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.posts import _RELATIONS
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.ignore import PostIgnore
from endless_moe.models.post import Post


@dataclass(frozen=True)
class IgnoredPostPage:
    """
    One page of a user's ignored posts, newest ignore first. `next_after` is the position of
    the last post on this page, `None` when this is the last page. `prev_before` is the
    position of the first post, `None` on the first page.
    """

    posts: list[Post]
    next_after: TimeCursor | None
    prev_before: TimeCursor | None = None


async def add_post_ignore(
    session: AsyncSession, *, user_id: int, post_id: int, at: datetime
) -> None:
    """Ignore post `post_id` for user `user_id` at `at`; an existing ignore stays as is."""
    await session.execute(
        insert(PostIgnore)
        .values(user_id=user_id, post_id=post_id, created_at=at)
        .on_conflict_do_nothing(index_elements=["user_id", "post_id"])
    )


async def delete_post_ignore(session: AsyncSession, *, user_id: int, post_id: int) -> None:
    """Delete user `user_id`'s ignore of post `post_id`, if there is one."""
    await session.execute(
        delete(PostIgnore).where(PostIgnore.user_id == user_id, PostIgnore.post_id == post_id)
    )


async def list_ignored_post_ids(
    session: AsyncSession, *, user_id: int, post_ids: Collection[int]
) -> set[int]:
    """Return those of `post_ids` that user `user_id` has ignored."""
    if not post_ids:
        return set()
    return set(
        await session.scalars(
            select(PostIgnore.post_id).where(
                PostIgnore.user_id == user_id, PostIgnore.post_id.in_(post_ids)
            )
        )
    )


async def delete_user_ignores(session: AsyncSession, *, user_id: int) -> None:
    """Delete every post ignore of user `user_id`."""
    await session.execute(delete(PostIgnore).where(PostIgnore.user_id == user_id))


async def list_ignored_posts(
    session: AsyncSession,
    *,
    user_id: int,
    limit: int,
    after: TimeCursor | None,
    before: TimeCursor | None,
) -> IgnoredPostPage:
    """
    Return up to `limit` posts user `user_id` ignored, with group, author and remover loaded,
    ordered by ignore time descending, ties by post id descending. Removed and deleted posts
    are included. With `after`, only ignores made before its time; two ignores made in the same
    microsecond can straddle a page break, and the later page then skips one of them. With
    `before`, in place of `after`, the `limit` ignores made after its time nearest to it; when
    fewer than `limit + 1` ignores come after it, the first page is returned instead.
    """
    query = (
        select(Post, PostIgnore.created_at)
        .join(PostIgnore, PostIgnore.post_id == Post.id)
        .where(PostIgnore.user_id == user_id)
        .options(*_RELATIONS)
        # one extra row tells whether a next page exists
        .limit(limit + 1)
    )
    if before is not None:
        # read backwards from the cursor, then put back in display order
        query = query.where(PostIgnore.created_at > before.at).order_by(
            PostIgnore.created_at.asc(), PostIgnore.post_id.asc()
        )
        rows = (await session.execute(query)).all()
        if len(rows) <= limit:
            return await list_ignored_posts(
                session, user_id=user_id, limit=limit, after=None, before=None
            )
        shown = rows[:limit][::-1]
        return IgnoredPostPage(
            [post for post, _ in shown], TimeCursor(shown[-1][1]), TimeCursor(shown[0][1])
        )
    query = query.order_by(PostIgnore.created_at.desc(), PostIgnore.post_id.desc())
    if after is not None:
        query = query.where(PostIgnore.created_at < after.at)
    rows = (await session.execute(query)).all()
    posts = [post for post, _ in rows[:limit]]
    prev_before = TimeCursor(rows[0][1]) if after is not None and rows else None
    if len(rows) > limit:
        _, at = rows[limit - 1]
        return IgnoredPostPage(posts, TimeCursor(at), prev_before)
    return IgnoredPostPage(posts, None, prev_before)
