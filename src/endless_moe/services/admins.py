"""
Admin operations: creating admins, granting or removing the admin role, and reserving usernames.

Each operation commits its own work; the user primitives it calls don't. None of them check
that the caller is an admin.
"""

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.lib.hashing import hash_secret
from endless_moe.lib.usernames import username_hash
from endless_moe.models.reserved_username import RESERVED_REASON_RESERVED, ReservedUsername
from endless_moe.models.user import User, validate_username
from endless_moe.services.users import (
    UsernameTaken,
    UserNotFound,
    create_user,
    get_user_by_username,
    lock_user_by_username,
    prepare_credentials,
)


class AdminInvalid(Exception):
    """Admin creation refused; the message is the one-line reason."""


class ReservationInvalid(Exception):
    """Username reservation refused; the message is the one-line reason."""


async def create_admin(session: AsyncSession, *, username: str, password: str) -> User:
    """Create and commit an admin, validated as registration validates, without an invite code."""
    username, password, errors = prepare_credentials(username, password)
    if errors:
        raise AdminInvalid(" ".join(errors.values()))

    try:
        user = await create_user(
            session, username=username, password_hash=await hash_secret(password)
        )
    except UsernameTaken as error:
        raise AdminInvalid(str(error)) from error
    user.is_admin = True
    await session.commit()
    return user


async def set_admin(session: AsyncSession, *, username: str, is_admin: bool) -> User:
    """
    Set whether `username` is an admin and commit, raising `UserNotFound` for an unknown name.

    Removing the last admin is allowed: `create-admin` and `make-admin` don't need one.
    """
    user = await lock_user_by_username(session, username)
    if user is None:
        raise UserNotFound(username)
    user.is_admin = is_admin
    await session.commit()
    return user


async def reserve_username(session: AsyncSession, *, username: str) -> None:
    """
    Reserve `username` so no one can register it, and commit; reserving it again is a no-op.

    Raises `ReservationInvalid` for an invalid name or one an existing user holds.
    """
    username = username.strip()
    try:
        validate_username(username)
    except ValueError as error:
        raise ReservationInvalid(str(error)) from error
    if await get_user_by_username(session, username) is not None:
        raise ReservationInvalid(f"The username {username} belongs to an existing user.")
    await session.execute(
        insert(ReservedUsername)
        .values(name_hash=username_hash(username), reason=RESERVED_REASON_RESERVED)
        .on_conflict_do_nothing()
    )
    await session.commit()
