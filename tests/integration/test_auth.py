import os
import secrets
from collections.abc import Iterator

import httpx2
import pytest

# black box: talks to a running stack over HTTP, never imports the app
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000")


@pytest.fixture
def client() -> Iterator[httpx2.Client]:
    with httpx2.Client(base_url=BASE_URL) as client:
        yield client


def _register(client: httpx2.Client, username: str) -> httpx2.Response:
    password = "Lafiel is best girl"
    return client.post(
        "/register",
        data={"username": username, "password": password, "password_confirm": password},
    )


def test_register_page(client: httpx2.Client) -> None:
    response = client.get("/register")

    assert response.status_code == 200
    assert 'name="username"' in response.text


def test_register_then_duplicate(client: httpx2.Client) -> None:
    username = f"it-{secrets.token_hex(4)}"

    created = _register(client, username)
    duplicate = _register(client, username.upper())

    assert created.status_code == 303
    assert created.headers["location"] == "/register/complete"
    assert duplicate.status_code == 422
    assert "already taken" in duplicate.text
