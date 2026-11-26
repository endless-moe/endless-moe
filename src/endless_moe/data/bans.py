"""Bans: creating, locking the open ban, history, and which of a set of users are banned."""

from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from endless_moe.models.ban import Ban
from endless_moe.models.post import Post


async def create_ban(
    session: AsyncSession,
    *,
    user_id: int,
    banned_by_id: int,
    expires_at: datetime | None,
    reason: str | None,
    message: str | None,
    post_id: int | None,
    comment_id: int | None,
) -> Ban:
    """Insert a ban; `id` is set on the returned row."""
    ban = Ban(
        user_id=user_id,
        banned_by_id=banned_by_id,
        expires_at=expires_at,
        reason=reason,
        message=message,
        post_id=post_id,
        comment_id=comment_id,
    )
    session.add(ban)
    await session.flush()
    return ban


async def lock_open_ban(session: AsyncSession, user_id: int) -> Ban | None:
    """
    Return user `user_id`'s unlifted ban, expired or not, locked until the transaction ends;
    relations not loaded.
    """
    query = select(Ban).where(Ban.user_id == user_id, Ban.lifted_at.is_(None)).with_for_update()
    return await session.scalar(query)


async def list_bans(session: AsyncSession, user_id: int) -> list[Ban]:
    """
    Return user `user_id`'s bans, newest first, with `banned_by`, `lifted_by`, `comment`, and
    `post` with its group loaded.
    """
    query = (
        select(Ban)
        .where(Ban.user_id == user_id)
        .options(
            joinedload(Ban.banned_by, innerjoin=True),
            joinedload(Ban.lifted_by),
            joinedload(Ban.post).joinedload(Post.group, innerjoin=True),
            joinedload(Ban.comment),
        )
        .order_by(Ban.created_at.desc(), Ban.id.desc())
    )
    return list(await session.scalars(query))


async def banned_user_ids(session: AsyncSession, user_ids: set[int], *, now: datetime) -> set[int]:
    """Return those of `user_ids` with a ban active at `now`."""
    if not user_ids:
        return set()
    query = select(Ban.user_id).where(
        Ban.user_id.in_(sorted(user_ids)),
        Ban.lifted_at.is_(None),
        or_(Ban.expires_at.is_(None), Ban.expires_at > now),
    )
    return set(await session.scalars(query))
