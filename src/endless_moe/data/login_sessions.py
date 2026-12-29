"""
Login sessions in Valkey.

`session:<digest>` holds the user's id. The digest is of the token in the user's cookie. The token
itself isn't stored, so someone who can read Valkey still can't log in with what's there. A session
expires `LOGIN_SESSION_TTL` after login, even if it's being used.

`sessions-user:<user_id>` is the set of the user's session digests. It's used to end all of a user's
other sessions. Sessions created before this set was added aren't in it.
"""

from datetime import timedelta
from typing import cast

from redis.asyncio import Redis

from endless_moe.lib.tokens import new_token, token_digest

LOGIN_SESSION_TTL = timedelta(days=30)

# renaming logs out every user
_KEY_PREFIX = "session:"
# renaming doesn't log anyone out but `end_other_login_sessions` won't find existing sessions
_USER_KEY_PREFIX = "sessions-user:"


def _key(token: str) -> str:
    return f"{_KEY_PREFIX}{token_digest(token)}"


async def create_login_session(redis: Redis, user_id: int) -> str:
    """Create a session and return its token for the cookie."""
    token = new_token()
    digest = token_digest(token)
    user_key = f"{_USER_KEY_PREFIX}{user_id}"
    await redis.set(f"{_KEY_PREFIX}{digest}", user_id, ex=LOGIN_SESSION_TTL)
    await redis.sadd(user_key, digest)
    # every login renews the set's expiry so that the set outlives every session in it
    await redis.expire(user_key, LOGIN_SESSION_TTL)
    return token


async def login_session_user_id(redis: Redis, token: str) -> int | None:
    """
    Get the id of the user a token logs in as.

    None if the session ended or expired. Also None if the stored value is malformed.
    """
    value = await redis.get(_key(token))
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


async def delete_login_session(redis: Redis, token: str) -> None:
    value = await redis.getdel(_key(token))
    try:
        user_id = int(value) if value is not None else None
    except ValueError:
        return
    if user_id is not None:
        await redis.srem(f"{_USER_KEY_PREFIX}{user_id}", token_digest(token))


async def end_other_login_sessions(redis: Redis, user_id: int, keep_token: str) -> None:
    """
    End a user's sessions except the one that `keep_token` belongs to.

    Digests of sessions that already expired are removed from the user's set too.
    """
    user_key = f"{_USER_KEY_PREFIX}{user_id}"
    # the client returns bytes because main.py doesn't set decode_responses
    members = cast(set[bytes], await redis.smembers(user_key))
    keep = token_digest(keep_token).encode()
    others = [digest.decode() for digest in members if digest != keep]
    if not others:
        return
    await redis.delete(*(f"{_KEY_PREFIX}{digest}" for digest in others))
    await redis.srem(user_key, *others)
