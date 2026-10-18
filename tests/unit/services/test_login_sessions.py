from datetime import timedelta

from redis.asyncio import Redis

from endless_moe.lib.tokens import token_digest
from endless_moe.services.login_sessions import (
    LOGIN_SESSION_TTL,
    create_login_session,
    delete_login_session,
    login_session_user_id,
)


def test_ttl() -> None:
    assert timedelta(days=30) == LOGIN_SESSION_TTL


async def test_create_stores_digest_with_ttl(redis: Redis) -> None:
    token = await create_login_session(redis, 7)

    key = f"session:{token_digest(token)}"
    assert await redis.get(key) == b"7"
    assert await redis.ttl(key) == LOGIN_SESSION_TTL.total_seconds()
    assert await redis.dbsize() == 1


async def test_create_unique_tokens(redis: Redis) -> None:
    assert await create_login_session(redis, 7) != await create_login_session(redis, 7)


async def test_resolve(redis: Redis) -> None:
    token = await create_login_session(redis, 7)

    assert await login_session_user_id(redis, token) == 7
    assert await login_session_user_id(redis, "unknown") is None


async def test_unreadable_record_is_none(redis: Redis) -> None:
    await redis.set("session:" + token_digest("t"), "garbage")

    assert await login_session_user_id(redis, "t") is None


async def test_delete(redis: Redis) -> None:
    token = await create_login_session(redis, 7)

    await delete_login_session(redis, token)
    await delete_login_session(redis, token)

    assert await redis.dbsize() == 0
    assert await login_session_user_id(redis, token) is None
