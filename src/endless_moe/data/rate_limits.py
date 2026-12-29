"""
Attempt counters in Valkey.

A key's window starts at its first attempt and later attempts don't extend it. Valkey deletes the
key when the window ends.
"""

import hashlib
from datetime import timedelta

from redis.asyncio import Redis

RATE_LIMIT_WINDOW = timedelta(hours=1)

# renaming resets every count
_KEY_PREFIX = "ratelimit:"


class RateLimited(Exception):
    """`retry_after` is how long until the window ends."""

    def __init__(self, retry_after: timedelta) -> None:
        super().__init__(f"rate limited, retry after {retry_after}")
        self.retry_after = retry_after


def rate_limit_key(action: str, subject: str) -> str:
    """
    Build the key that counts how often `subject` does `action`.

    The subject is hashed so that a long one, like a typed username, doesn't make a long key.
    """
    return f"{_KEY_PREFIX}{action}:{hashlib.sha256(subject.encode('utf-8')).hexdigest()}"


async def count_attempt(redis: Redis, key: str, *, window: timedelta = RATE_LIMIT_WINDOW) -> int:
    """
    Count an attempt and return the count for the current window, including this attempt.

    `window` is the length of a new window. It doesn't change one that already started.
    """
    count: int = await redis.incr(key)
    # nx only sets an expiry if the key has none, so later attempts don't extend the window. it runs
    # on every attempt because a crash between these two calls can leave a key without an expiry
    await redis.expire(key, window, nx=True)
    return count


async def attempt_count(redis: Redis, key: str) -> int:
    """Return the count for the current window without adding to it."""
    value = await redis.get(key)
    return int(value) if value is not None else 0


async def extend_window(redis: Redis, key: str, duration: timedelta) -> None:
    """Make a key's window end `duration` from now, whenever it would have ended before."""
    await redis.expire(key, duration)


async def clear_attempts(redis: Redis, *keys: str) -> None:
    await redis.delete(*keys)


async def retry_after(redis: Redis, key: str) -> timedelta:
    """Return how long until a key's window ends. At least one second."""
    seconds: int = await redis.ttl(key)
    if seconds == -1:
        # -1 means the key has no expiry. a crash between the two calls in count_attempt can cause
        # that. without a new expiry the window would never end
        await redis.expire(key, RATE_LIMIT_WINDOW)
        return RATE_LIMIT_WINDOW
    # -2 means the key is gone because the window ended after the caller read the count
    return timedelta(seconds=max(seconds, 1))
