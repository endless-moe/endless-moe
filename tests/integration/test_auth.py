import os
import secrets
from collections.abc import Callable, Iterator

import httpx2
import pytest

# black box: talks to a running stack over HTTP, never imports the app
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000")
# random because the accounts outlive the run and can be on a deployed stack
PASSWORD = secrets.token_urlsafe(18)


@pytest.fixture
def client() -> Iterator[httpx2.Client]:
    with httpx2.Client(base_url=BASE_URL) as client:
        yield client


def _register(client: httpx2.Client, username: str, invite_code: str) -> httpx2.Response:
    return client.post(
        "/register",
        data={
            "invite_code": invite_code,
            "username": username,
            "password": PASSWORD,
            "password_confirm": PASSWORD,
        },
    )


def test_register_page(client: httpx2.Client) -> None:
    response = client.get("/register")

    assert response.status_code == 200
    assert 'name="username"' in response.text


def test_register_then_duplicate(client: httpx2.Client, new_invite_code: Callable[[], str]) -> None:
    username = f"it-{secrets.token_hex(4)}"

    created = _register(client, username, new_invite_code())
    duplicate = _register(client, username.upper(), new_invite_code())

    assert created.status_code == 303
    assert created.headers["location"] == "/register/complete"
    assert duplicate.status_code == 422
    assert "already taken" in duplicate.text


def test_login_logout(client: httpx2.Client, new_invite_code: Callable[[], str]) -> None:
    username = f"it-{secrets.token_hex(4)}"
    _register(client, username, new_invite_code())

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


def test_register_invalid_rerenders(
    client: httpx2.Client, new_invite_code: Callable[[], str]
) -> None:
    response = client.post(
        "/register",
        data={
            "invite_code": new_invite_code(),
            "username": "my user",
            "password": "short",
            "password_confirm": "other",
        },
    )

    assert response.status_code == 422
    assert "Usernames must be" in response.text
    assert "at least 8 characters" in response.text
    assert "Passwords don&#39;t match." in response.text


def test_register_requires_code(client: httpx2.Client, new_invite_code: Callable[[], str]) -> None:
    taken = _new_username()
    assert _register(client, taken, new_invite_code()).status_code == 303

    missing = _register(client, _new_username(), "")
    missing_taken = _register(client, taken, "")

    assert missing.status_code == 422
    assert "That invite code isn&#39;t valid." in missing.text
    assert missing_taken.status_code == 422
    assert "That invite code isn&#39;t valid." in missing_taken.text
    assert "already taken" not in missing_taken.text


def test_code_works_once(client: httpx2.Client, new_invite_code: Callable[[], str]) -> None:
    code = new_invite_code()

    first = _register(client, _new_username(), code.lower().replace("-", " "))
    second = _register(client, _new_username(), code)

    assert first.status_code == 303
    assert second.status_code == 422
    assert "That invite code isn&#39;t valid." in second.text


def test_revoked_code_refused(
    client: httpx2.Client, admin_client: httpx2.Client, new_invite_code: Callable[[], str]
) -> None:
    code = new_invite_code()
    admin_client.post("/invites/revoke", data={"code": code})

    response = _register(client, _new_username(), code)

    assert response.status_code == 422
    assert "That invite code isn&#39;t valid." in response.text


def test_login_wrong_password(client: httpx2.Client, new_invite_code: Callable[[], str]) -> None:
    username = _new_username()
    _register(client, username, new_invite_code())

    response = _login(client, username, password="wrong password")

    assert response.status_code == 422
    assert "Incorrect username or password." in response.text
    assert not _logged_in_as(client, username)


def test_login_nul_username(client: httpx2.Client) -> None:
    response = _login(client, "a\x00b")

    assert response.status_code == 422
    assert "Incorrect username or password." in response.text


def test_login_strips_and_case_folds_username(
    client: httpx2.Client, new_invite_code: Callable[[], str]
) -> None:
    username = _new_username()
    _register(client, username, new_invite_code())

    response = _login(client, f"  {username.upper()} ")

    assert response.status_code == 303
    assert _logged_in_as(client, username)


def test_password_normalized_round_trip(
    client: httpx2.Client, new_invite_code: Callable[[], str]
) -> None:
    username = _new_username()
    # ASCII, so normalization leaves it as is
    suffix = secrets.token_urlsafe(12)
    # decomposed accent and fullwidth letters here, plain ones at login
    client.post(
        "/register",
        data={
            "invite_code": new_invite_code(),
            "username": username,
            "password": f"cafe\u0301 \uff50\uff41\uff53\uff53word {suffix}",
            "password_confirm": f"cafe\u0301 \uff50\uff41\uff53\uff53word {suffix}",
        },
    )

    assert _login(client, username, password=f"caf\u00e9 password {suffix}").status_code == 303


def test_relogin_ends_old_session(
    client: httpx2.Client, new_invite_code: Callable[[], str]
) -> None:
    username = _new_username()
    _register(client, username, new_invite_code())
    _login(client, username)
    old = client.cookies["session"]

    _login(client, username)

    assert client.cookies["session"] != old
    with httpx2.Client(base_url=BASE_URL, cookies={"session": old}) as replay:
        assert not _logged_in_as(replay, username)


def test_logout_ends_session_server_side(
    client: httpx2.Client, new_invite_code: Callable[[], str]
) -> None:
    username = _new_username()
    _register(client, username, new_invite_code())
    _login(client, username)
    token = client.cookies["session"]

    client.post("/logout")

    with httpx2.Client(base_url=BASE_URL, cookies={"session": token}) as replay:
        assert not _logged_in_as(replay, username)


def test_login_failures_lock_out_client(
    client: httpx2.Client, new_invite_code: Callable[[], str]
) -> None:
    # compose.yaml only raises the attempt limits, so the default failure limit applies
    username = _new_username()
    _register(client, username, new_invite_code())

    failures = [_login(client, username, password="wrong password") for _ in range(6)]
    locked = _login(client, username.upper())

    assert [response.status_code for response in failures] == [422] * 6
    assert locked.status_code == 429
    # the lockout starts at the 6th failure, so nearly all of it remains
    assert int(locked.headers["retry-after"]) > 3500
    assert "Too many attempts." in locked.text
    assert not _logged_in_as(client, username)


HTMX = {"HX-Request": "true"}


def test_htmx_register_and_login(client: httpx2.Client, new_invite_code: Callable[[], str]) -> None:
    username = _new_username()
    data = {
        "invite_code": new_invite_code(),
        "username": username,
        "password": PASSWORD,
        "password_confirm": PASSWORD,
    }

    created = client.post("/register", data=data, headers=HTMX)
    login = client.post("/login", data={"username": username, "password": PASSWORD}, headers=HTMX)

    assert created.status_code == 204
    assert created.headers["hx-redirect"] == "/register/complete"
    assert login.status_code == 204
    assert login.headers["hx-redirect"] == "/"
    # the 204 set the session cookie
    assert _logged_in_as(client, username)


def test_htmx_register_invalid_returns_form(
    client: httpx2.Client, new_invite_code: Callable[[], str]
) -> None:
    password = secrets.token_urlsafe(18)
    response = client.post(
        "/register",
        data={
            "invite_code": new_invite_code(),
            "username": "my user",
            "password": password,
            "password_confirm": password,
        },
        headers=HTMX,
    )

    assert response.status_code == 422
    assert response.text.startswith('<form id="register-form"')
    assert "Usernames must be" in response.text
    assert password not in response.text
