import hashlib
from datetime import timedelta

from redis.asyncio import Redis

from endless_moe.data.rate_limits import (
    RATE_LIMIT_WINDOW,
    attempt_count,
    clear_attempts,
    count_attempt,
    extend_window,
    rate_limit_key,
    retry_after,
)

KEY = rate_limit_key("login", "203.0.113.7")


def test_window() -> None:
    assert timedelta(hours=1) == RATE_LIMIT_WINDOW


def test_key_digests_subject() -> None:
    digest = hashlib.sha256(b"203.0.113.7").hexdigest()

    assert f"ratelimit:login:{digest}" == KEY


def test_key_separates_actions() -> None:
    assert rate_limit_key("login", "x") != rate_limit_key("register", "x")


async def test_count_attempt_counts_and_starts_window(redis: Redis) -> None:
    assert await count_attempt(redis, KEY) == 1
    assert await count_attempt(redis, KEY) == 2

    assert await redis.get(KEY) == b"2"
    assert await redis.ttl(KEY) == RATE_LIMIT_WINDOW.total_seconds()


async def test_count_attempt_window(redis: Redis) -> None:
    assert await count_attempt(redis, KEY, window=timedelta(minutes=1)) == 1

    assert await redis.ttl(KEY) == 60


async def test_count_attempt_keeps_window(redis: Redis) -> None:
    await redis.set(KEY, 3, ex=timedelta(minutes=5))

    assert await count_attempt(redis, KEY) == 4
    assert await redis.ttl(KEY) == 300


async def test_count_attempt_sets_missing_window(redis: Redis) -> None:
    # a crash between INCR and EXPIRE leaves a key without an expiry
    await redis.set(KEY, 3)

    await count_attempt(redis, KEY)

    assert await redis.ttl(KEY) == RATE_LIMIT_WINDOW.total_seconds()


async def test_attempt_count_doesnt_count(redis: Redis) -> None:
    assert await attempt_count(redis, KEY) == 0
    await count_attempt(redis, KEY)

    assert await attempt_count(redis, KEY) == 1
    assert await attempt_count(redis, KEY) == 1


async def test_extend_window_replaces_end(redis: Redis) -> None:
    await count_attempt(redis, KEY)

    await extend_window(redis, KEY, timedelta(hours=6))

    assert await redis.ttl(KEY) == timedelta(hours=6).total_seconds()
    assert await redis.get(KEY) == b"1"


async def test_clear_attempts(redis: Redis) -> None:
    other = rate_limit_key("login", "203.0.113.8")
    kept = rate_limit_key("login", "203.0.113.9")
    for key in (KEY, other, kept):
        await count_attempt(redis, key)

    await clear_attempts(redis, KEY, other)

    assert await attempt_count(redis, KEY) == 0
    assert await attempt_count(redis, other) == 0
    assert await attempt_count(redis, kept) == 1


async def test_retry_after(redis: Redis) -> None:
    await redis.set(KEY, 3, ex=timedelta(minutes=5))

    assert await retry_after(redis, KEY) == timedelta(minutes=5)


async def test_retry_after_window_ended(redis: Redis) -> None:
    assert await retry_after(redis, KEY) == timedelta(seconds=1)


async def test_retry_after_sets_missing_window(redis: Redis) -> None:
    await redis.set(KEY, 3)

    assert await retry_after(redis, KEY) == RATE_LIMIT_WINDOW
    assert await redis.ttl(KEY) == RATE_LIMIT_WINDOW.total_seconds()
