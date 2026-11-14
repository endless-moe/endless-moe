from datetime import timedelta

from redis.asyncio import Redis

from endless_moe.data.login_sessions import (
    LOGIN_SESSION_TTL,
    create_login_session,
    delete_login_session,
    end_other_login_sessions,
    login_session_user_id,
)
from endless_moe.lib.tokens import token_digest


def test_ttl() -> None:
    assert timedelta(days=30) == LOGIN_SESSION_TTL


async def test_create_stores_digest_with_ttl(redis: Redis) -> None:
    token = await create_login_session(redis, 7)

    key = f"session:{token_digest(token)}"
    assert await redis.get(key) == b"7"
    assert await redis.ttl(key) == LOGIN_SESSION_TTL.total_seconds()
    assert await redis.dbsize() == 2


async def test_create_indexes_session(redis: Redis) -> None:
    token = await create_login_session(redis, 7)

    assert await redis.smembers("sessions-user:7") == {token_digest(token).encode()}
    assert await redis.ttl("sessions-user:7") == LOGIN_SESSION_TTL.total_seconds()


async def test_create_refreshes_index_ttl(redis: Redis) -> None:
    await create_login_session(redis, 7)
    await redis.expire("sessions-user:7", timedelta(days=1))

    await create_login_session(redis, 7)

    assert await redis.ttl("sessions-user:7") == LOGIN_SESSION_TTL.total_seconds()
    assert len(await redis.smembers("sessions-user:7")) == 2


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


async def test_delete_removes_from_index(redis: Redis) -> None:
    first = await create_login_session(redis, 7)
    second = await create_login_session(redis, 7)

    await delete_login_session(redis, first)

    assert await redis.smembers("sessions-user:7") == {token_digest(second).encode()}


async def test_delete_unreadable_session(redis: Redis) -> None:
    await redis.set("session:" + token_digest("t"), "garbage")
    await redis.sadd("sessions-user:7", token_digest("t"))

    await delete_login_session(redis, "t")

    assert await redis.exists("session:" + token_digest("t")) == 0
    assert await redis.smembers("sessions-user:7") == {token_digest("t").encode()}


async def test_end_others_keeps_named(redis: Redis) -> None:
    first = await create_login_session(redis, 7)
    second = await create_login_session(redis, 7)
    third = await create_login_session(redis, 7)

    await end_other_login_sessions(redis, 7, keep_token=second)

    assert await login_session_user_id(redis, second) == 7
    assert await login_session_user_id(redis, first) is None
    assert await login_session_user_id(redis, third) is None
    assert await redis.smembers("sessions-user:7") == {token_digest(second).encode()}


async def test_end_others_removes_expired_digests(redis: Redis) -> None:
    token = await create_login_session(redis, 7)
    await redis.sadd("sessions-user:7", "gone")

    await end_other_login_sessions(redis, 7, keep_token=token)

    assert await redis.smembers("sessions-user:7") == {token_digest(token).encode()}


async def test_end_others_leaves_other_users(redis: Redis) -> None:
    mine = await create_login_session(redis, 7)
    theirs = await create_login_session(redis, 8)

    await end_other_login_sessions(redis, 7, keep_token=mine)

    assert await login_session_user_id(redis, theirs) == 8
    assert await redis.smembers("sessions-user:8") == {token_digest(theirs).encode()}


async def test_end_others_keep_token_not_indexed(redis: Redis) -> None:
    token = await create_login_session(redis, 7)

    await end_other_login_sessions(redis, 7, keep_token="unknown")

    assert await login_session_user_id(redis, token) is None
    assert await redis.exists("sessions-user:7") == 0


async def test_end_others_no_index(redis: Redis) -> None:
    await end_other_login_sessions(redis, 7, keep_token="t")

    assert await redis.dbsize() == 0
