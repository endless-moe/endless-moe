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
    Record a visit to a post and return the time of the one before it.

    None if this is the user's first visit.
    """
    # in DO UPDATE, PostVisit.visited_at is still the value from before the update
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
    Get the time of a user's second to last visit to a post.

    None if they've visited it once or never.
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
    Count the comments posted since the user's last visit to each post, keyed by post id.

    Their own comments and deleted or removed ones don't count. Posts without new comments and
    posts the user never visited are left out.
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
    await session.execute(delete(PostVisit).where(PostVisit.user_id == user_id))


async def delete_old_post_visits(session: AsyncSession, *, before: datetime) -> int:
    """Delete visits to posts the user last visited before `before` and return how many."""
    result = await session.execute(
        delete(PostVisit)
        .where(PostVisit.visited_at < before)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount
