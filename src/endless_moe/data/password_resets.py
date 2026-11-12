"""
Password resets, stored as single-use tokens (`single_use_tokens`) for the reset link.

One per user; a new one replaces the one before. Expires `PASSWORD_RESET_TTL` after creation.
"""

from datetime import timedelta

from redis.asyncio import Redis

from endless_moe.data.single_use_tokens import cancel_token, create_token, peek_token, take_token

PASSWORD_RESET_TTL = timedelta(hours=1)

# renaming invalidates every live reset link
_KIND = "password-reset"


async def create_password_reset(redis: Redis, user_id: int) -> str:
    """Store a reset for `user_id`, replacing their previous one, and return its token."""
    return await create_token(redis, _KIND, owner_id=user_id, value="", ttl=PASSWORD_RESET_TTL)


async def peek_password_reset(redis: Redis, token: str) -> int | None:
    """
    Return the user id `token` resets, or `None` if it expired, was used or replaced, or is
    unreadable.
    """
    entry = await peek_token(redis, _KIND, token)
    return None if entry is None else entry.owner_id


async def take_password_reset(redis: Redis, token: str) -> int | None:
    """
    Return the user id as `peek_password_reset` does, and delete the reset in the same step,
    so `token` works only once.
    """
    entry = await take_token(redis, _KIND, token)
    return None if entry is None else entry.owner_id


async def cancel_password_reset(redis: Redis, user_id: int) -> None:
    """Delete user `user_id`'s live reset, if any."""
    await cancel_token(redis, _KIND, user_id)
