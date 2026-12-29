"""
Invite codes and who registered with them.

A code is live while it's unused and newer than `expiry`, measured on the database clock. The caller
has to normalize every `code` argument with `normalize_invite_code`.
"""

import logging
from datetime import datetime, timedelta
from typing import Any, cast

from sqlalchemy import ColumnElement, and_, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.lib.invite_codes import generate_invite_code
from endless_moe.models import InviteCode, User

logger = logging.getLogger(__name__)

# codes have 75 bits of randomness, so even one collision likely means generation is broken
MAX_INVITE_CODE_ATTEMPTS = 3


def _live(expiry: timedelta) -> ColumnElement[bool]:
    return and_(InviteCode.used_by_id.is_(None), InviteCode.created_at > func.now() - expiry)


async def create_invite_code(session: AsyncSession, *, user_id: int) -> InviteCode:
    for _ in range(MAX_INVITE_CODE_ATTEMPTS):
        statement = (
            insert(InviteCode)
            .values(code=generate_invite_code(), user_id=user_id)
            .on_conflict_do_nothing(index_elements=["code"])
            .returning(InviteCode)
        )
        invite = (await session.execute(statement)).scalar_one_or_none()
        if invite is not None:
            return invite
        logger.warning("invite code collision")

    raise RuntimeError(f"no free invite code after {MAX_INVITE_CODE_ATTEMPTS} attempts")


async def list_live_invite_codes(
    session: AsyncSession, *, user_id: int, expiry: timedelta
) -> list[InviteCode]:
    """List the live codes a user created, newest first."""
    query = (
        select(InviteCode)
        .where(InviteCode.user_id == user_id, _live(expiry))
        .order_by(InviteCode.created_at.desc(), InviteCode.id.desc())
    )
    return list(await session.scalars(query))


async def count_live_invite_codes(session: AsyncSession, *, user_id: int, expiry: timedelta) -> int:
    query = select(func.count()).where(InviteCode.user_id == user_id, _live(expiry))
    return await session.scalar(query) or 0


async def revoke_invite_code(session: AsyncSession, *, user_id: int, code: str) -> bool:
    """Delete a code if the user created it and it's unused. Returns whether it was deleted."""
    result = await session.execute(
        delete(InviteCode).where(
            InviteCode.code == code,
            InviteCode.user_id == user_id,
            InviteCode.used_by_id.is_(None),
        )
    )
    return cast(CursorResult[Any], result).rowcount == 1


async def delete_unused_invite_codes(session: AsyncSession, *, user: User) -> None:
    """Delete a user's unused codes. Used ones stay because they record who invited whom."""
    await session.execute(
        delete(InviteCode).where(InviteCode.user_id == user.id, InviteCode.used_by_id.is_(None))
    )


async def invite_code_is_live(session: AsyncSession, *, code: str, expiry: timedelta) -> bool:
    """
    Check whether a code is live without locking it.

    Someone else can still use the code after this check. Call `lock_live_invite_code` before
    registering someone with it.
    """
    existing = await session.scalar(
        select(InviteCode.id).where(InviteCode.code == code, _live(expiry))
    )
    return existing is not None


async def lock_live_invite_code(
    session: AsyncSession, *, code: str, expiry: timedelta
) -> InviteCode | None:
    """Get a code if it's live and lock the row until the transaction ends."""
    return await session.scalar(
        select(InviteCode).where(InviteCode.code == code, _live(expiry)).with_for_update()
    )


def mark_invite_code_used(invite: InviteCode, *, user: User) -> None:
    invite.used_by_id = user.id
    invite.used_at = func.now()


async def get_inviter(session: AsyncSession, user_id: int) -> User | None:
    """Get the creator of the code a user registered with. None if they didn't use a code."""
    query = (
        select(User)
        .join(InviteCode, InviteCode.user_id == User.id)
        .where(InviteCode.used_by_id == user_id)
    )
    return await session.scalar(query)


async def list_invitees(session: AsyncSession, user_id: int) -> list[tuple[User, datetime]]:
    """List the users who registered with a user's codes and when, newest first."""
    query = (
        select(User, InviteCode.used_at)
        .join(InviteCode, InviteCode.used_by_id == User.id)
        .where(InviteCode.user_id == user_id)
        .order_by(InviteCode.used_at.desc(), InviteCode.id.desc())
    )
    result = await session.execute(query)
    # the used_together constraint makes sure used_at is set whenever used_by_id is
    return [(user, cast(datetime, used_at)) for user, used_at in result.all()]


async def count_invitees(session: AsyncSession, user_id: int) -> int:
    """Count the users who registered with a user's codes."""
    query = select(func.count()).where(
        InviteCode.user_id == user_id, InviteCode.used_by_id.is_not(None)
    )
    return await session.scalar(query) or 0
