from unittest.mock import MagicMock, create_autospec

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from endless_moe import main
from endless_moe.config import Settings, get_settings
from endless_moe.connectors.mail import Mailer
from endless_moe.connectors.mail import create_mailer as real_create_mailer
from endless_moe.db import create_engine as real_create_engine
from endless_moe.db import create_session_factory as real_create_session_factory
from endless_moe.error_pages import banned_page, not_allowed_page
from endless_moe.errors import Banned, NotAllowed


async def test_lifespan_opens_and_closes_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = create_autospec(AsyncEngine, instance=True)
    factory = MagicMock()
    # not autospecced because that takes ~0.1s for Redis and only `aclose` is called
    redis = MagicMock(spec=Redis)
    create_engine = create_autospec(real_create_engine, return_value=engine)
    create_session_factory = create_autospec(real_create_session_factory, return_value=factory)
    from_url = create_autospec(Redis.from_url, return_value=redis)
    monkeypatch.setattr(main, "create_engine", create_engine)
    monkeypatch.setattr(main, "create_session_factory", create_session_factory)
    monkeypatch.setattr(Redis, "from_url", from_url)
    settings = get_settings()
    app = FastAPI()
    mailer = create_autospec(Mailer, instance=True)
    app.state.mailer = mailer

    async with main.lifespan(app):
        assert app.state.engine is engine
        assert app.state.session_factory is factory
        assert app.state.redis is redis
        create_engine.assert_called_once_with(settings.database_url)
        create_session_factory.assert_called_once_with(engine)
        from_url.assert_called_once_with(settings.redis_url)
        mailer.aclose.assert_not_awaited()
        redis.aclose.assert_not_awaited()
        engine.dispose.assert_not_awaited()

    mailer.aclose.assert_awaited_once()
    redis.aclose.assert_awaited_once()
    engine.dispose.assert_awaited_once()


def test_mailer_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    mailer = create_autospec(Mailer, instance=True)
    create_mailer = create_autospec(real_create_mailer, return_value=mailer)
    monkeypatch.setattr(main, "create_mailer", create_mailer)
    settings = Settings()

    app = main.create_app(settings)

    create_mailer.assert_called_once_with(settings)
    assert app.state.mailer is mailer


def test_allowed_host_passes() -> None:
    app = main.create_app(Settings(site_url="https://endless.moe"))

    response = TestClient(app, base_url="https://endless.moe").get("/utility/ping")

    assert response.status_code == 204


def test_allowed_host_with_port_passes() -> None:
    app = main.create_app(Settings(site_url="https://endless.moe"))

    response = TestClient(app, base_url="https://endless.moe:8443").get("/utility/ping")

    assert response.status_code == 204


def test_unknown_host_rejected() -> None:
    app = main.create_app(Settings(site_url="https://endless.moe"))

    response = TestClient(app, base_url="https://evil.example").get("/utility/ping")

    assert response.status_code == 400
    assert "content-security-policy" in response.headers


@pytest.mark.parametrize("path", ["/api-docs", "/openapi.json"])
def test_docs_hidden_in_production(path: str) -> None:
    response = TestClient(main.create_app(Settings(environment="production"))).get(path)

    assert response.status_code == 404


@pytest.mark.parametrize("path", ["/api-docs", "/openapi.json"])
def test_docs_served_locally(path: str) -> None:
    response = TestClient(main.create_app(Settings(environment="local"))).get(path)

    assert response.status_code == 200


def test_banned_handler_registered() -> None:
    handlers = main.create_app(Settings()).exception_handlers

    assert handlers[Banned] is banned_page
    assert handlers[NotAllowed] is not_allowed_page
