import os
from collections.abc import Iterator

import httpx2
import pytest

# black box: talks to a running stack over HTTP, never imports the app
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000")


@pytest.fixture
def client() -> Iterator[httpx2.Client]:
    with httpx2.Client(base_url=BASE_URL) as client:
        yield client


def test_ping(client: httpx2.Client) -> None:
    response = client.get("/utility/ping")

    assert response.status_code == 204


def test_healthcheck(client: httpx2.Client) -> None:
    response = client.get("/utility/healthcheck")

    assert response.status_code == 200
    assert response.json() == {
        "status": "pass",
        "checks": {"postgres": {"status": "pass"}, "valkey": {"status": "pass"}},
    }
