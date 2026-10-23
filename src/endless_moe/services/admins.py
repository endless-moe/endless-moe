"""
Creating admins and granting or removing the admin role: the operations the CLI performs.

Each operation commits its own work; the user primitives it calls don't. No web route calls
these.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.lib.hashing import hash_secret
from endless_moe.models.user import User
from endless_moe.services.users import (
    UsernameTaken,
    UserNotFound,
    create_user,
    lock_user_by_username,
    prepare_credentials,
)


class AdminInvalid(Exception):
    """Admin creation refused; the message is the one-line reason."""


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
