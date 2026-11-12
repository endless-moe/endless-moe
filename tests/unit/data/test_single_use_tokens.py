from datetime import timedelta

from redis.asyncio import Redis

from endless_moe.data.single_use_tokens import (
    TokenEntry,
    cancel_token,
    create_token,
    peek_token,
    take_token,
    token_pending,
)
from endless_moe.lib.tokens import token_digest

KIND = "thing"
TTL = timedelta(minutes=5)


def _key(token: str) -> str:
    return f"thing:{token_digest(token)}"


async def _create(redis: Redis, owner_id: int = 7, value: str = "a:b") -> str:
    return await create_token(redis, KIND, owner_id=owner_id, value=value, ttl=TTL)


async def test_create_stores_digest_with_ttl(redis: Redis) -> None:
    token = await _create(redis)

    assert await redis.get(_key(token)) == b"7:a:b"
    assert await redis.get("thing-user:7") == token_digest(token).encode()
    assert await redis.ttl(_key(token)) == TTL.total_seconds()
    assert await redis.ttl("thing-user:7") == TTL.total_seconds()
    assert await redis.dbsize() == 2


async def test_create_unique_tokens(redis: Redis) -> None:
    assert await _create(redis) != await _create(redis)


async def test_create_replaces_previous(redis: Redis) -> None:
    old = await _create(redis, value="old")
    new = await _create(redis, value="new")

    assert await redis.get(_key(old)) is None
    assert await peek_token(redis, KIND, new) == TokenEntry(7, "new")
    assert await redis.get("thing-user:7") == token_digest(new).encode()
    assert await redis.dbsize() == 2


async def test_create_keeps_other_owners_and_kinds(redis: Redis) -> None:
    other_owner = await _create(redis, owner_id=8)
    other_kind = await create_token(redis, "other", owner_id=7, value="x", ttl=TTL)
    await _create(redis)

    assert await peek_token(redis, KIND, other_owner) == TokenEntry(8, "a:b")
    assert await peek_token(redis, "other", other_kind) == TokenEntry(7, "x")
    assert await peek_token(redis, KIND, other_kind) is None


async def test_peek_leaves_token(redis: Redis) -> None:
    token = await _create(redis)

    assert await peek_token(redis, KIND, token) == TokenEntry(7, "a:b")
    assert await peek_token(redis, KIND, token) == TokenEntry(7, "a:b")
    assert await peek_token(redis, KIND, "unknown") is None


async def test_peek_unreadable(redis: Redis) -> None:
    await redis.set(_key("no-separator"), "7")
    await redis.set(_key("bad-owner"), "x:value")
    await redis.set(_key("empty-owner"), ":value")

    assert await peek_token(redis, KIND, "no-separator") is None
    assert await peek_token(redis, KIND, "bad-owner") is None
    assert await peek_token(redis, KIND, "empty-owner") is None


async def test_take_once(redis: Redis) -> None:
    token = await _create(redis)

    assert await take_token(redis, KIND, token) == TokenEntry(7, "a:b")
    assert await take_token(redis, KIND, token) is None
    assert await token_pending(redis, KIND, 7) is False
    assert await redis.dbsize() == 0


async def test_take_replaced(redis: Redis) -> None:
    old = await _create(redis, value="old")
    new = await _create(redis, value="new")
    # an old token still present, as if read just before the replacing request deleted it
    await redis.set(_key(old), "7:old")

    assert await take_token(redis, KIND, old) == TokenEntry(7, "old")
    assert await redis.get("thing-user:7") == token_digest(new).encode()
    assert await peek_token(redis, KIND, new) == TokenEntry(7, "new")


async def test_take_missing(redis: Redis) -> None:
    assert await take_token(redis, KIND, "unknown") is None


async def test_take_unreadable(redis: Redis) -> None:
    await redis.set(_key("t"), "garbage")

    assert await take_token(redis, KIND, "t") is None
    assert await redis.dbsize() == 0


async def test_pending(redis: Redis) -> None:
    assert await token_pending(redis, KIND, 7) is False

    await _create(redis)

    assert await token_pending(redis, KIND, 7) is True
    assert await token_pending(redis, KIND, 8) is False
    assert await token_pending(redis, "other", 7) is False


async def test_cancel(redis: Redis) -> None:
    token = await _create(redis)
    other = await _create(redis, owner_id=8)

    await cancel_token(redis, KIND, 7)
    await cancel_token(redis, KIND, 7)

    assert await peek_token(redis, KIND, token) is None
    assert await token_pending(redis, KIND, 7) is False
    assert await peek_token(redis, KIND, other) is not None
    assert await redis.dbsize() == 2
