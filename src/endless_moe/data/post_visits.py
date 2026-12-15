from collections.abc import Collection
from datetime import datetime
from typing import Any, cast

from sqlalchemy import and_, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.models.comment import Comment
from endless_moe.models.post_visit import PostVisit


async def record_post_visit(
    session: AsyncSession, *, user_id: int, post_id: int, at: datetime
) -> datetime | None:
    """
    Record user `user_id` visiting post `post_id` at `at`, keeping the visit it replaces as the
    previous one; return that previous visit's time, or `None` for a first visit.
    """
    # in DO UPDATE, PostVisit.visited_at is the existing row's value
    return await session.scalar(
        insert(PostVisit)
        .values(user_id=user_id, post_id=post_id, visited_at=at)
        .on_conflict_do_update(
            index_elements=["user_id", "post_id"],
            set_={"visited_at": at, "previous_visited_at": PostVisit.visited_at},
        )
        .returning(PostVisit.previous_visited_at)
    )


async def get_previous_post_visit(
    session: AsyncSession, *, user_id: int, post_id: int
) -> datetime | None:
    """
    Return the time of user `user_id`'s visit to post `post_id` before their last one; `None`
    if they have visited once or never.
    """
    return await session.scalar(
        select(PostVisit.previous_visited_at).where(
            PostVisit.user_id == user_id, PostVisit.post_id == post_id
        )
    )


async def count_new_comments(
    session: AsyncSession, *, user_id: int, post_ids: Collection[int]
) -> dict[int, int]:
    """
    Return, per post in `post_ids`, how many comments by other users were posted since user
    `user_id`'s last visit and are neither deleted nor removed. Posts never visited, and posts
    with none, are left out.
    """
    if not post_ids:
        return {}
    result = await session.execute(
        select(Comment.post_id, func.count())
        .join(
            PostVisit,
            and_(PostVisit.post_id == Comment.post_id, PostVisit.user_id == user_id),
        )
        .where(
            Comment.post_id.in_(post_ids),
            Comment.created_at > PostVisit.visited_at,
            Comment.user_id != user_id,
            Comment.deleted_at.is_(None),
            Comment.removed_at.is_(None),
        )
        .group_by(Comment.post_id)
    )
    return {post_id: count for post_id, count in result.all()}


async def delete_user_post_visits(session: AsyncSession, *, user_id: int) -> None:
    """Delete every visit row of user `user_id`."""
    await session.execute(delete(PostVisit).where(PostVisit.user_id == user_id))


async def delete_old_post_visits(session: AsyncSession, *, before: datetime) -> int:
    """Delete visit rows last visited before `before`; return how many."""
    result = await session.execute(
        delete(PostVisit)
        .where(PostVisit.visited_at < before)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount
