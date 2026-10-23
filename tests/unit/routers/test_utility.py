import asyncio
from collections.abc import Iterator
from unittest.mock import create_autospec

import pytest
from fastapi.testclient import TestClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from endless_moe.config import Settings, get_settings
from endless_moe.main import app
from endless_moe.routers import utility

COMMIT = "0123456789abcdef0123456789abcdef01234567"


def _use_commit(git_commit: str | None) -> None:
    settings = Settings(database_url="", redis_url="", git_commit=git_commit)
    app.dependency_overrides[get_settings] = lambda: settings


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, redis: Redis) -> Iterator[TestClient]:
    # TestClient outside a `with` block skips lifespan, so no real engine/redis get created
    async def ping_postgres(engine: object) -> None:
        pass

    monkeypatch.setattr(utility, "_ping_postgres", ping_postgres)
    app.state.engine = object()
    app.state.redis = redis
    _use_commit(None)
    yield TestClient(app)
    app.dependency_overrides.clear()
    del app.state.engine, app.state.redis


def test_ping(client: TestClient) -> None:
    response = client.get("/utility/ping")

    assert response.status_code == 204
    assert response.content == b""


def test_ping_head(client: TestClient) -> None:
    response = client.head("/utility/ping")

    assert response.status_code == 204


def test_healthcheck_pass(client: TestClient) -> None:
    response = client.get("/utility/healthcheck")

    assert response.status_code == 200
    assert response.json() == {
        "status": "pass",
        "checks": {"postgres": {"status": "pass"}, "valkey": {"status": "pass"}},
    }


def test_healthcheck_fail(
    client: TestClient, redis: Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refused() -> bool:
        raise ConnectionError("valkey:6379 refused")

    monkeypatch.setattr(redis, "ping", refused)

    response = client.get("/utility/healthcheck")

    assert response.status_code == 503
    assert response.json() == {
        "status": "fail",
        "checks": {
            "postgres": {"status": "pass"},
            "valkey": {"status": "fail", "error": "ConnectionError"},
        },
    }


def test_healthcheck_reports_commit(client: TestClient) -> None:
    _use_commit(COMMIT)

    response = client.get("/utility/healthcheck")

    assert response.status_code == 200
    assert response.json()["commit"] == COMMIT


@pytest.mark.parametrize("git_commit", [None, ""])
def test_healthcheck_omits_unset_commit(client: TestClient, git_commit: str | None) -> None:
    _use_commit(git_commit)

    response = client.get("/utility/healthcheck")

    assert "commit" not in response.json()


def test_healthcheck_fail_reports_commit(
    client: TestClient, redis: Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refused() -> bool:
        raise ConnectionError("valkey:6379 refused")

    monkeypatch.setattr(redis, "ping", refused)
    _use_commit(COMMIT)

    response = client.get("/utility/healthcheck")

    assert response.status_code == 503
    assert response.json()["commit"] == COMMIT


def test_healthcheck_timeout(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def slow_ping_postgres(engine: object) -> None:
        await asyncio.sleep(1)

    monkeypatch.setattr(utility, "_ping_postgres", slow_ping_postgres)
    monkeypatch.setattr(utility, "CHECK_TIMEOUT_SECONDS", 0.01)

    response = client.get("/utility/healthcheck")

    assert response.status_code == 503
    assert response.json()["checks"]["postgres"] == {"status": "fail", "error": "TimeoutError"}


async def test_ping_postgres_selects_one() -> None:
    engine = create_autospec(AsyncEngine, instance=True)
    conn = create_autospec(AsyncConnection, instance=True)
    engine.connect.return_value.__aenter__.return_value = conn

    await utility._ping_postgres(engine)

    assert conn.execute.await_args is not None
    assert str(conn.execute.await_args.args[0]) == "SELECT 1"
