from datetime import timedelta

from redis.asyncio import Redis

from endless_moe.data.password_resets import (
    PASSWORD_RESET_TTL,
    cancel_password_reset,
    create_password_reset,
    peek_password_reset,
    take_password_reset,
)
from endless_moe.lib.tokens import token_digest


def _key(token: str) -> str:
    return f"password-reset:{token_digest(token)}"


def test_ttl() -> None:
    assert timedelta(hours=1) == PASSWORD_RESET_TTL


async def test_create_stores_user_id(redis: Redis) -> None:
    token = await create_password_reset(redis, 7)

    assert await redis.get(_key(token)) == b"7:"
    assert await redis.get("password-reset-user:7") == token_digest(token).encode()
    assert await redis.ttl(_key(token)) == PASSWORD_RESET_TTL.total_seconds()


async def test_peek_and_take(redis: Redis) -> None:
    token = await create_password_reset(redis, 7)

    assert await peek_password_reset(redis, token) == 7
    assert await take_password_reset(redis, token) == 7
    assert await take_password_reset(redis, token) is None
    assert await peek_password_reset(redis, token) is None


async def test_cancel(redis: Redis) -> None:
    token = await create_password_reset(redis, 7)

    await cancel_password_reset(redis, 7)

    assert await peek_password_reset(redis, token) is None
    assert await redis.dbsize() == 0
