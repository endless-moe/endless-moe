"""
Login sessions in Valkey, keyed by the digest of the token the cookie holds.

A session lasts `LOGIN_SESSION_TTL` from login, then Valkey expires it. Each user's session
digests are also kept in a set, so one session can end all the others. Sessions created
before the set existed aren't in it.
"""

from datetime import timedelta
from typing import cast

from redis.asyncio import Redis

from endless_moe.lib.tokens import new_token, token_digest

LOGIN_SESSION_TTL = timedelta(days=30)

# renaming logs out every user
_KEY_PREFIX = "session:"
# renaming loses the index, not the sessions
_USER_KEY_PREFIX = "sessions-user:"


def _key(token: str) -> str:
    return f"{_KEY_PREFIX}{token_digest(token)}"


async def create_login_session(redis: Redis, user_id: int) -> str:
    """Store a session for `user_id` and return its token; only the digest is stored."""
    token = new_token()
    digest = token_digest(token)
    user_key = f"{_USER_KEY_PREFIX}{user_id}"
    await redis.set(f"{_KEY_PREFIX}{digest}", user_id, ex=LOGIN_SESSION_TTL)
    await redis.sadd(user_key, digest)
    # every login refreshes the set, so it outlives every session in it
    await redis.expire(user_key, LOGIN_SESSION_TTL)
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
    value = await redis.getdel(_key(token))
    try:
        user_id = int(value) if value is not None else None
    except ValueError:
        return
    if user_id is not None:
        await redis.srem(f"{_USER_KEY_PREFIX}{user_id}", token_digest(token))


async def end_other_login_sessions(redis: Redis, user_id: int, keep_token: str) -> None:
    """
    End every indexed session of `user_id` except the one `keep_token` names.

    Digests of sessions that already expired leave the set too.
    """
    user_key = f"{_USER_KEY_PREFIX}{user_id}"
    # the client returns bytes, as main.py doesn't set decode_responses
    members = cast(set[bytes], await redis.smembers(user_key))
    keep = token_digest(keep_token).encode()
    others = [digest.decode() for digest in members if digest != keep]
    if not others:
        return
    await redis.delete(*(f"{_KEY_PREFIX}{digest}" for digest in others))
    await redis.srem(user_key, *others)
