from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

from fastapi import Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.deps import (
    get_auth,
    get_commenting,
    get_inviting,
    get_posting,
    get_redis,
    get_session,
    get_user_deletion,
)


class FakeSession:
    closed = False

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        self.closed = True


async def test_get_session_yields_and_closes_session() -> None:
    session = FakeSession()
    app = SimpleNamespace(state=SimpleNamespace(session_factory=lambda: session))
    request = cast(Request, SimpleNamespace(app=app))

    dependency = get_session(request)
    yielded: object = await anext(dependency)
    assert yielded is session
    assert not session.closed

    await dependency.aclose()
    assert session.closed


def test_get_redis_returns_app_client() -> None:
    redis = object()
    request = cast(
        Request, SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=redis)))
    )

    assert get_redis(request) is redis


def test_get_auth_wraps_session_redis_and_settings() -> None:
    session = cast(AsyncSession, object())
    redis = cast(Redis, object())
    settings = Settings(database_url="", redis_url="")

    auth = get_auth(session, redis, settings)

    assert auth.session is session
    assert auth.redis is redis
    assert auth.settings is settings


def test_get_user_deletion_wraps_session_redis_and_settings() -> None:
    session = cast(AsyncSession, object())
    redis = cast(Redis, object())
    settings = Settings(database_url="", redis_url="")

    user_deletion = get_user_deletion(session, redis, settings)

    assert user_deletion.session is session
    assert user_deletion.redis is redis
    assert user_deletion.settings is settings


def test_get_posting_wraps_session_redis_and_settings() -> None:
    session = cast(AsyncSession, object())
    redis = cast(Redis, object())
    settings = Settings(database_url="", redis_url="")

    posting = get_posting(session, redis, settings)

    assert posting.session is session
    assert posting.redis is redis
    assert posting.settings is settings


def test_get_commenting_wraps_session() -> None:
    session = cast(AsyncSession, object())

    assert get_commenting(session).session is session


def test_get_inviting_wraps_session_and_expiry() -> None:
    session = cast(AsyncSession, object())
    settings = Settings(database_url="", redis_url="", invite_expiry_days=3)

    inviting = get_inviting(session, settings)

    assert inviting.session is session
    assert inviting.expiry == timedelta(days=3)
