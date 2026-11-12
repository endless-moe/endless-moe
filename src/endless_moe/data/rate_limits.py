"""
Attempt counters in Valkey, in fixed windows of `RATE_LIMIT_WINDOW` unless a caller passes
another.

A key's window starts at its first counted attempt; Valkey expires the key when it ends.
"""

import hashlib
from datetime import timedelta

from redis.asyncio import Redis

RATE_LIMIT_WINDOW = timedelta(hours=1)

# renaming resets every count
_KEY_PREFIX = "ratelimit:"


class RateLimited(Exception):
    """Too many attempts; `retry_after` is how long until the window ends."""

    def __init__(self, retry_after: timedelta) -> None:
        super().__init__(f"rate limited, retry after {retry_after}")
        self.retry_after = retry_after


def rate_limit_key(action: str, subject: str) -> str:
    """Return the key counting `action` by `subject`; digested, so any length of subject fits."""
    return f"{_KEY_PREFIX}{action}:{hashlib.sha256(subject.encode('utf-8')).hexdigest()}"


async def count_attempt(redis: Redis, key: str, *, window: timedelta = RATE_LIMIT_WINDOW) -> int:
    """Count an attempt and return the window's count, this one included; `window` long."""
    count: int = await redis.incr(key)
    # NX: only the first attempt starts the window; also sets one if a crash between these
    # calls left the key without
    await redis.expire(key, window, nx=True)
    return count


async def attempt_count(redis: Redis, key: str) -> int:
    """Return the window's count without counting an attempt."""
    value = await redis.get(key)
    return int(value) if value is not None else 0


async def extend_window(redis: Redis, key: str, duration: timedelta) -> None:
    """End `key`'s window `duration` from now, replacing its end."""
    await redis.expire(key, duration)


async def clear_attempts(redis: Redis, *keys: str) -> None:
    """Delete `keys`' counts, ending their windows."""
    await redis.delete(*keys)


async def retry_after(redis: Redis, key: str) -> timedelta:
    """Return how long until `key`'s window ends."""
    seconds: int = await redis.ttl(key)
    if seconds == -1:
        # TTL is -1 for a key without expiry: a crash between count_attempt's INCR and EXPIRE
        # left the window without an end
        await redis.expire(key, RATE_LIMIT_WINDOW)
        return RATE_LIMIT_WINDOW
    # TTL is -2 for a missing key: the window ended and Valkey deleted the key between
    # reading the count and this call. Retry-After is at least a second
    return timedelta(seconds=max(seconds, 1))
