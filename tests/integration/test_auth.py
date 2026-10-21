import os
import secrets
from collections.abc import Iterator

import httpx2
import pytest

# black box: talks to a running stack over HTTP, never imports the app
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000")
PASSWORD = "Lafiel is best girl"


@pytest.fixture
def client() -> Iterator[httpx2.Client]:
    with httpx2.Client(base_url=BASE_URL) as client:
        yield client


def _register(client: httpx2.Client, username: str) -> httpx2.Response:
    return client.post(
        "/register",
        data={"username": username, "password": PASSWORD, "password_confirm": PASSWORD},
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


def test_login_logout(client: httpx2.Client) -> None:
    username = f"it-{secrets.token_hex(4)}"
    _register(client, username)

    login = client.post("/login", data={"username": username, "password": PASSWORD})
    home = client.get("/")
    logout = client.post("/logout")
    after = client.get("/")

    assert login.status_code == 303
    assert username in home.text
    assert logout.status_code == 303
    assert username not in after.text


def test_cross_site_post_rejected(client: httpx2.Client) -> None:
    response = client.post(
        "/login",
        headers={"sec-fetch-site": "cross-site"},
        data={"username": "x", "password": "y"},
    )

    assert response.status_code == 403


def _new_username() -> str:
    return f"it-{secrets.token_hex(4)}"


def _login(client: httpx2.Client, username: str, password: str = PASSWORD) -> httpx2.Response:
    return client.post("/login", data={"username": username, "password": password})


def _logged_in_as(client: httpx2.Client, username: str) -> bool:
    return username in client.get("/").text


def test_register_invalid_rerenders(client: httpx2.Client) -> None:
    response = client.post(
        "/register",
        data={"username": "my user", "password": "short", "password_confirm": "other"},
    )

    assert response.status_code == 422
    assert "Usernames must be" in response.text
    assert "at least 8 characters" in response.text
    assert "Passwords don&#39;t match." in response.text


def test_login_wrong_password(client: httpx2.Client) -> None:
    username = _new_username()
    _register(client, username)

    response = _login(client, username, password="wrong password")

    assert response.status_code == 422
    assert "Incorrect username or password." in response.text
    assert not _logged_in_as(client, username)


def test_login_nul_username(client: httpx2.Client) -> None:
    response = _login(client, "a\x00b")

    assert response.status_code == 422
    assert "Incorrect username or password." in response.text


def test_login_strips_and_case_folds_username(client: httpx2.Client) -> None:
    username = _new_username()
    _register(client, username)

    response = _login(client, f"  {username.upper()} ")

    assert response.status_code == 303
    assert _logged_in_as(client, username)


def test_password_normalized_round_trip(client: httpx2.Client) -> None:
    username = _new_username()
    # decomposed accent + fullwidth at registration, plain at login
    client.post(
        "/register",
        data={
            "username": username,
            "password": "cafe\u0301 \uff50\uff41\uff53\uff53word",
            "password_confirm": "cafe\u0301 \uff50\uff41\uff53\uff53word",
        },
    )

    assert _login(client, username, password="caf\u00e9 password").status_code == 303


def test_relogin_ends_old_session(client: httpx2.Client) -> None:
    username = _new_username()
    _register(client, username)
    _login(client, username)
    old = client.cookies["session"]

    _login(client, username)

    assert client.cookies["session"] != old
    with httpx2.Client(base_url=BASE_URL, cookies={"session": old}) as replay:
        assert not _logged_in_as(replay, username)


def test_logout_ends_session_server_side(client: httpx2.Client) -> None:
    username = _new_username()
    _register(client, username)
    _login(client, username)
    token = client.cookies["session"]

    client.post("/logout")

    with httpx2.Client(base_url=BASE_URL, cookies={"session": token}) as replay:
        assert not _logged_in_as(replay, username)


def test_login_failures_lock_out_client(client: httpx2.Client) -> None:
    # the default limits; compose raises only the per-client attempt ones
    username = _new_username()
    _register(client, username)

    failures = [_login(client, username, password="wrong password") for _ in range(6)]
    locked = _login(client, username.upper())

    assert [response.status_code for response in failures] == [422] * 6
    assert locked.status_code == 429
    # the lockout starts at the 6th failure, so nearly all of it remains
    assert int(locked.headers["retry-after"]) > 3500
    assert "Too many attempts." in locked.text
    assert not _logged_in_as(client, username)
