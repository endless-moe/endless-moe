"""
Login sessions in Valkey, keyed by the digest of the token the cookie holds.

A session lasts `LOGIN_SESSION_TTL` from login, then Valkey expires it.
"""

from datetime import timedelta

from redis.asyncio import Redis

from endless_moe.lib.tokens import new_token, token_digest

LOGIN_SESSION_TTL = timedelta(days=30)

# renaming logs out every user
_KEY_PREFIX = "session:"


def _key(token: str) -> str:
    return f"{_KEY_PREFIX}{token_digest(token)}"


async def create_login_session(redis: Redis, user_id: int) -> str:
    """Store a session for `user_id` and return its token; only the digest is stored."""
    token = new_token()
    await redis.set(_key(token), user_id, ex=LOGIN_SESSION_TTL)
    return token


async def login_session_user_id(redis: Redis, token: str) -> int | None:
    """Return the user id `token` logs in as, or `None` if the session is gone or unreadable."""
    value = await redis.get(_key(token))
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


async def delete_login_session(redis: Redis, token: str) -> None:
    """End the session `token` names; a session already gone is a no-op."""
    await redis.delete(_key(token))
