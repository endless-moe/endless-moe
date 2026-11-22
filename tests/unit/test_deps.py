from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

from fastapi import Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.connectors.mail import Mailer
from endless_moe.deps import (
    get_auth,
    get_comment_service,
    get_grant_service,
    get_invite_service,
    get_mailer,
    get_mod_log_service,
    get_mod_note_service,
    get_moderation_service,
    get_post_service,
    get_preview_service,
    get_recovery_service,
    get_redis,
    get_session,
    get_user_service,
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


def test_get_mailer_returns_app_mailer() -> None:
    mailer = object()
    request = cast(
        Request, SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(mailer=mailer)))
    )

    assert get_mailer(request) is mailer


def test_get_auth_wraps_session_redis_settings_and_mailer() -> None:
    session = cast(AsyncSession, object())
    redis = cast(Redis, object())
    settings = Settings(database_url="", redis_url="")
    mailer = cast(Mailer, object())

    auth = get_auth(session, redis, settings, mailer)

    assert auth.session is session
    assert auth.redis is redis
    assert auth.settings is settings
    assert auth.mailer is mailer


def test_get_user_service_wraps_session_redis_and_settings() -> None:
    session = cast(AsyncSession, object())
    redis = cast(Redis, object())
    settings = Settings(database_url="", redis_url="")

    user_service = get_user_service(session, redis, settings)

    assert user_service.session is session
    assert user_service.redis is redis
    assert user_service.settings is settings


def test_get_post_service_wraps_session_redis_and_settings() -> None:
    session = cast(AsyncSession, object())
    redis = cast(Redis, object())
    settings = Settings(database_url="", redis_url="")

    post_service = get_post_service(session, redis, settings)

    assert post_service.session is session
    assert post_service.redis is redis
    assert post_service.settings is settings


def test_get_preview_service_wraps_session_redis_and_settings() -> None:
    session = cast(AsyncSession, object())
    redis = cast(Redis, object())
    settings = Settings(database_url="", redis_url="")

    preview_service = get_preview_service(session, redis, settings)

    assert preview_service.session is session
    assert preview_service.redis is redis
    assert preview_service.settings is settings


def test_get_comment_service_wraps_session_and_settings() -> None:
    session = cast(AsyncSession, object())
    settings = Settings(database_url="", redis_url="")

    comment_service = get_comment_service(session, settings)

    assert comment_service.session is session
    assert comment_service.settings is settings


def test_get_invite_service_wraps_session_and_expiry() -> None:
    session = cast(AsyncSession, object())
    settings = Settings(database_url="", redis_url="", invite_expiry_days=3)

    invite_service = get_invite_service(session, settings)

    assert invite_service.session is session
    assert invite_service.expiry == timedelta(days=3)


def test_get_grant_service_wraps_session() -> None:
    session = cast(AsyncSession, object())

    assert get_grant_service(session).session is session


def test_get_mod_log_service_wraps_session() -> None:
    session = cast(AsyncSession, object())

    assert get_mod_log_service(session).session is session


def test_get_moderation_service_wraps_session() -> None:
    session = cast(AsyncSession, object())

    assert get_moderation_service(session).session is session


def test_get_mod_note_service_wraps_session() -> None:
    session = cast(AsyncSession, object())

    assert get_mod_note_service(session).session is session


def test_get_recovery_service_wraps_session_redis_settings_and_mailer() -> None:
    session = cast(AsyncSession, object())
    redis = cast(Redis, object())
    settings = Settings(database_url="", redis_url="")
    mailer = cast(Mailer, object())

    recovery_service = get_recovery_service(session, redis, settings, mailer)

    assert recovery_service.session is session
    assert recovery_service.redis is redis
    assert recovery_service.settings is settings
    assert recovery_service.mailer is mailer
