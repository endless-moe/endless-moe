import asyncio
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from endless_moe.main import app
from endless_moe.routers import utility


class FakeRedis:
    def __init__(self, exc: Exception | None = None) -> None:
        self.exc = exc

    async def ping(self) -> bool:
        if self.exc:
            raise self.exc
        return True


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    # TestClient outside a `with` block skips lifespan, so no real engine/redis get created
    async def ping_postgres(engine: object) -> None:
        pass

    monkeypatch.setattr(utility, "_ping_postgres", ping_postgres)
    app.state.engine = object()
    app.state.redis = FakeRedis()
    yield TestClient(app)
    del app.state.engine, app.state.redis


def test_ping(client: TestClient) -> None:
    response = client.get("/utility/ping")

    assert response.status_code == 204
    assert response.content == b""


def test_healthcheck_pass(client: TestClient) -> None:
    response = client.get("/utility/healthcheck")

    assert response.status_code == 200
    assert response.json() == {
        "status": "pass",
        "checks": {"postgres": {"status": "pass"}, "valkey": {"status": "pass"}},
    }


def test_healthcheck_fail(client: TestClient) -> None:
    app.state.redis = FakeRedis(ConnectionError("valkey:6379 refused"))

    response = client.get("/utility/healthcheck")

    assert response.status_code == 503
    assert response.json() == {
        "status": "fail",
        "checks": {
            "postgres": {"status": "pass"},
            "valkey": {"status": "fail", "error": "ConnectionError"},
        },
    }


def test_healthcheck_timeout(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def slow_ping_postgres(engine: object) -> None:
        await asyncio.sleep(1)

    monkeypatch.setattr(utility, "_ping_postgres", slow_ping_postgres)
    monkeypatch.setattr(utility, "CHECK_TIMEOUT_SECONDS", 0.01)

    response = client.get("/utility/healthcheck")

    assert response.status_code == 503
    assert response.json()["checks"]["postgres"] == {"status": "fail", "error": "TimeoutError"}
