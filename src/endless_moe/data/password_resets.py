"""
Password reset links, stored as single-use tokens.

Each user has at most one. A new one replaces it.
"""

from datetime import timedelta

from redis.asyncio import Redis

from endless_moe.data.single_use_tokens import cancel_token, create_token, peek_token, take_token

PASSWORD_RESET_TTL = timedelta(hours=1)

# renaming invalidates every live reset link
_KIND = "password-reset"


async def create_password_reset(redis: Redis, user_id: int) -> str:
    """Store a reset, replacing the user's previous one, and return its token."""
    return await create_token(redis, _KIND, owner_id=user_id, value="", ttl=PASSWORD_RESET_TTL)


async def peek_password_reset(redis: Redis, token: str) -> int | None:
    """
    Get the id of the user a token resets without using the token up.

    None if it expired, was used or replaced, or its stored value is malformed.
    """
    entry = await peek_token(redis, _KIND, token)
    return None if entry is None else entry.owner_id


async def take_password_reset(redis: Redis, token: str) -> int | None:
    """
    Use up a token and return the id of the user it resets.

    Only one of two requests at the same time gets it. None if it expired, was used or replaced, or
    its stored value is malformed.
    """
    entry = await take_token(redis, _KIND, token)
    return None if entry is None else entry.owner_id


async def cancel_password_reset(redis: Redis, user_id: int) -> None:
    await cancel_token(redis, _KIND, user_id)
