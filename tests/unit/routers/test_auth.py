from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, call

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from endless_moe.config import Settings, get_settings
from endless_moe.data.login_sessions import LOGIN_SESSION_TTL
from endless_moe.data.rate_limits import RateLimited
from endless_moe.data.users import PASSWORD_MIN_LENGTH
from endless_moe.deps import get_recovery_service
from endless_moe.main import app
from endless_moe.models import User
from endless_moe.models.audit_event import Origin
from endless_moe.models.viewer import Viewer
from endless_moe.routers.auth import LOGIN_FAILED
from endless_moe.services.auth import INVITE_CODE_INVALID, Registration, RegistrationInvalid
from endless_moe.services.recovery import (
    OutgoingMail,
    PasswordResetExpired,
    PasswordResetInvalid,
)
from tests.unit.builders import make_viewer
from tests.unit.routers.pages import HTMX, ORIGIN

INVITE_CODE = "ABCDE-FGHJK-MNPQR"
PASSWORD = "mai waifu"
EMAIL = "me@example.com"
NEW_PASSWORD = "new waifu"


@pytest.fixture
def auth(auth: MagicMock) -> MagicMock:
    """Return the mock `AuthService`; by default registration succeeds and login fails."""
    auth.register.return_value = Registration(
        User(id=7, username="MyUser", password_hash="x"), None
    )
    auth.log_in.return_value = None
    return auth


@pytest.fixture
def settings() -> Settings:
    # TestClient talks plain HTTP, which a Secure cookie is never sent over
    return Settings(database_url="", redis_url="", environment="local")


@pytest.fixture
def client(client: TestClient, recovery_service: MagicMock, settings: Settings) -> TestClient:
    app.dependency_overrides[get_recovery_service] = lambda: recovery_service
    app.dependency_overrides[get_settings] = lambda: settings
    return client


def _register(
    client: TestClient,
    username: str = "MyUser",
    password: str = PASSWORD,
    password_confirm: str | None = None,
    invite_code: str = INVITE_CODE,
    email: str = "",
    email_note: str = "",
) -> Response:
    return client.post(
        "/register",
        data={
            "invite_code": invite_code,
            "username": username,
            "password": password,
            "password_confirm": password if password_confirm is None else password_confirm,
            "email": email,
            "email_note": email_note,
        },
    )


def _post_urlencoded(client: TestClient, body: bytes) -> Response:
    return client.post(
        "/register",
        content=body,
        headers={"content-type": "application/x-www-form-urlencoded"},
    )


def _refuse(
    auth: MagicMock, username: str = "MyUser", errors: dict[str, str] | None = None
) -> None:
    auth.register.side_effect = RegistrationInvalid(
        username, INVITE_CODE, errors or {"username": "Refused."}
    )


def test_register_form(client: TestClient) -> None:
    response = client.get("/register")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    text = response.text
    for name in ("username", "password", "password_confirm", "email_note"):
        assert f'name="{name}"' in text
    assert '<label class="form-label" for="invite_code">Invite code</label>' in text
    assert f"at least {PASSWORD_MIN_LENGTH} characters" in text
    assert "Recovery email (optional)" in text
    assert 'name="email" type="email" autocomplete="email"' in text
    assert "data-keep" in text
    assert 'maxlength="100"' in text
    assert text.index('name="invite_code"') < text.index('name="username"')
    assert text.index('name="password_confirm"') < text.index('name="email"')
    assert 'popovertarget="sidebar">Sidebar</button>' in text
    assert '<aside id="sidebar" popover>' in text


@pytest.mark.parametrize(
    ("confirmation_sent", "location"),
    [
        (None, "/register/complete"),
        (True, "/register/complete?confirm=sent"),
        (False, "/register/complete?confirm=failed"),
    ],
)
def test_register(
    client: TestClient, auth: MagicMock, confirmation_sent: bool | None, location: str
) -> None:
    auth.register.return_value = Registration(
        User(id=7, username="MyUser", password_hash="x"), confirmation_sent
    )

    response = _register(client, email=EMAIL)

    assert response.status_code == 303
    assert response.headers["location"] == location
    auth.register.assert_awaited_once_with(
        invite_code=INVITE_CODE,
        username="MyUser",
        password=PASSWORD,
        password_confirm=PASSWORD,
        email=EMAIL,
        email_note="",
        origin=ORIGIN,
    )


def test_register_passes_fields_untouched(client: TestClient, auth: MagicMock) -> None:
    # stripping and normalization are the service's job
    _register(
        client,
        username="  MyUser ",
        password=f" {PASSWORD} ",
        password_confirm="x",
        invite_code=f" {INVITE_CODE} ",
        email=f" {EMAIL} ",
        email_note=" work gmail ",
    )

    auth.register.assert_awaited_once_with(
        invite_code=f" {INVITE_CODE} ",
        username="  MyUser ",
        password=f" {PASSWORD} ",
        password_confirm="x",
        email=f" {EMAIL} ",
        email_note=" work gmail ",
        origin=ORIGIN,
    )


def test_register_refused(client: TestClient, auth: MagicMock) -> None:
    auth.register.side_effect = RegistrationInvalid(
        "MyUser",
        "bad",
        {
            "invite_code": INVITE_CODE_INVALID,
            "username": "Bad username.",
            "password": "Bad password.",
            "password_confirm": "Passwords don't match.",
            "email": "Enter a valid email address.",
            "email_note": "Notes may be at most 100 characters.",
        },
        "work gmail",
    )

    response = _register(client, invite_code="bad", email=EMAIL, email_note="work gmail")

    assert response.status_code == 422
    text = response.text
    assert "That invite code isn&#39;t valid." in text
    assert "Bad username." in text
    assert "Bad password." in text
    assert "Passwords don&#39;t match." in text
    assert "Enter a valid email address." in text
    assert "Notes may be at most 100 characters." in text
    assert 'aria-describedby="invite_code-error"' in text
    assert 'aria-describedby="email-hint email-error"' in text
    assert 'aria-describedby="email_note-hint email_note-error"' in text
    assert 'value="bad"' in text
    assert 'value="MyUser"' in text
    assert 'value="work gmail"' in text
    assert PASSWORD not in text
    assert EMAIL not in text


def test_username_escaped(client: TestClient, auth: MagicMock) -> None:
    _refuse(auth, username="<script>x</script>")

    response = _register(client, username="<script>x</script>")

    assert response.status_code == 422
    assert "<script>x" not in response.text
    assert "&lt;script&gt;x" in response.text


@pytest.mark.parametrize(
    "body",
    [
        {"data": {}},
        {"json": {"username": "MyUser", "password": PASSWORD, "password_confirm": PASSWORD}},
    ],
    ids=["missing-fields", "json"],
)
def test_register_without_form_fields(
    client: TestClient, auth: MagicMock, body: dict[str, Any]
) -> None:
    _refuse(auth, username="")

    response = client.post("/register", **body)

    assert response.status_code == 422
    assert response.headers["content-type"].startswith("text/html")
    auth.register.assert_awaited_once_with(
        invite_code="",
        username="",
        password="",
        password_confirm="",
        email="",
        email_note="",
        origin=ORIGIN,
    )


def test_file_in_text_field_rejected(client: TestClient, auth: MagicMock) -> None:
    # FastAPI's own validation; JSON for now, an HTML handler comes with error pages
    response = client.post(
        "/register",
        data={"password": PASSWORD, "password_confirm": PASSWORD},
        files={"username": ("a.txt", b"MyUser", "text/plain")},
    )

    assert response.status_code == 422
    auth.register.assert_not_awaited()


def test_repeated_field_last_wins(client: TestClient, auth: MagicMock) -> None:
    _post_urlencoded(
        client,
        f"username=first1&username=second2&password={PASSWORD}&password_confirm={PASSWORD}".encode(),
    )

    assert auth.register.await_args is not None
    assert auth.register.await_args.kwargs["username"] == "second2"


def test_invalid_utf8_replaced_in_urlencoded_password(client: TestClient, auth: MagicMock) -> None:
    # pins Starlette's decoding; login must decode the same way to verify
    _post_urlencoded(
        client, b"username=MyUser&password=pass%FF%FEword&password_confirm=pass%FF%FEword"
    )

    auth.register.assert_awaited_once_with(
        invite_code="",
        username="MyUser",
        password="pass\ufffd\ufffdword",
        password_confirm="pass\ufffd\ufffdword",
        email="",
        email_note="",
        origin=ORIGIN,
    )


@pytest.mark.parametrize(
    "extra",
    ["email_note=" + "a" * (1024 * 1024 + 1), "&".join(f"f{i}=x" for i in range(1000))],
    ids=["oversized-field", "too-many-fields"],
)
def test_register_rejected_by_parser(client: TestClient, auth: MagicMock, extra: str) -> None:
    response = _post_urlencoded(
        client, f"username=MyUser&password={PASSWORD}&password_confirm={PASSWORD}&{extra}".encode()
    )

    assert response.status_code == 400
    auth.register.assert_not_awaited()


@pytest.mark.parametrize(
    ("confirm", "text"),
    [
        ("sent", "A confirm link was sent to your recovery email. It expires in 24 hours."),
        ("failed", "The confirm email couldn't be sent."),
    ],
)
def test_register_complete_page_confirm(client: TestClient, confirm: str, text: str) -> None:
    response = client.get(f"/register/complete?confirm={confirm}")

    assert text in response.text


def test_register_complete_page(client: TestClient) -> None:
    response = client.get("/register/complete")

    assert response.status_code == 200
    assert "Account created" in response.text
    assert "confirm link" not in response.text
    assert "confirm email" not in response.text
    assert "<aside" not in response.text


def test_home_page_logged_out(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert 'href="/register"' in response.text
    assert 'href="/login"' in response.text
    assert "logged-in-user" not in response.text
    assert "cache-control" not in response.headers


def test_stylesheet_served(client: TestClient) -> None:
    response = client.get("/static/css/main.css")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/css")


def _login(client: TestClient, username: str = "MyUser", password: str = PASSWORD) -> Response:
    return client.post("/login", data={"username": username, "password": password})


def test_login_form(client: TestClient) -> None:
    response = client.get("/login")

    assert response.status_code == 200
    text = response.text
    assert 'id="login-form"' in text
    assert 'hx-post="/login"' in text
    for name in ("username", "password"):
        assert f'name="{name}"' in text
    assert 'autocomplete="current-password"' in text
    assert 'href="/password-reset"' in text
    assert "Forgot password?" in text
    assert "site-header-sidebar-button" not in text


def test_login(client: TestClient, auth: MagicMock) -> None:
    auth.log_in.return_value = "new-token"

    response = _login(client)

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert response.cookies["session"] == "new-token"
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "path=/" in cookie
    assert f"max-age={int(LOGIN_SESSION_TTL.total_seconds())}" in cookie
    assert "secure" not in cookie
    auth.log_in.assert_awaited_once_with(
        username="MyUser", password=PASSWORD, old_token=None, origin=ORIGIN
    )


def test_login_passes_existing_token(client: TestClient, auth: MagicMock) -> None:
    auth.log_in.return_value = "new-token"
    client.cookies.set("session", "old-token")

    _login(client)

    auth.log_in.assert_awaited_once_with(
        username="MyUser", password=PASSWORD, old_token="old-token", origin=ORIGIN
    )


def test_login_secure_cookie(client: TestClient, auth: MagicMock, settings: Settings) -> None:
    auth.log_in.return_value = "new-token"
    settings.environment = "production"

    cookie = _login(client).headers["set-cookie"]

    assert cookie.startswith("__Host-session=")
    assert "Secure" in cookie


def test_login_failure(client: TestClient) -> None:
    response = _login(client, username="  MyUser ", password="wrong password")

    assert response.status_code == 422
    assert LOGIN_FAILED in response.text
    assert 'value="MyUser"' in response.text
    assert "wrong password" not in response.text
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize(
    ("seconds", "message"),
    [
        (61, "Too many attempts. Try again in 2 minutes."),
        (1, "Too many attempts. Try again in 1 minute."),
    ],
)
def test_login_rate_limited(
    client: TestClient, auth: MagicMock, seconds: int, message: str
) -> None:
    auth.log_in.side_effect = RateLimited(timedelta(seconds=seconds))

    response = _login(client, username="  MyUser ")

    assert response.status_code == 429
    assert response.headers["retry-after"] == str(seconds)
    assert message in response.text
    assert 'value="MyUser"' in response.text
    assert PASSWORD not in response.text
    assert "set-cookie" not in response.headers


def test_register_rate_limited(client: TestClient, auth: MagicMock) -> None:
    auth.register.side_effect = RateLimited(timedelta(minutes=30))

    response = _register(
        client,
        username="  MyUser ",
        invite_code=f" {INVITE_CODE} ",
        email=EMAIL,
        email_note=" work gmail ",
    )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "1800"
    assert "Too many attempts. Try again in 30 minutes." in response.text
    assert 'value="MyUser"' in response.text
    assert f'value="{INVITE_CODE}"' in response.text
    assert 'value="work gmail"' in response.text
    assert PASSWORD not in response.text
    assert EMAIL not in response.text


def test_logout_ends_session(client: TestClient, auth: MagicMock, logged_in: Viewer) -> None:
    response = client.post("/logout")

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    auth.log_out.assert_awaited_once_with("token", ORIGIN)
    assert 'session=""' in response.headers["set-cookie"]
    assert "max-age=0" in response.headers["set-cookie"].lower()
    assert response.headers["clear-site-data"] == '"cache"'


def test_logout_without_session(client: TestClient, auth: MagicMock) -> None:
    assert client.post("/logout").status_code == 303
    auth.log_out.assert_awaited_once_with(None, ORIGIN)


def test_user_agent_reaches_service(client: TestClient, auth: MagicMock) -> None:
    client.post(
        "/login",
        data={"username": "MyUser", "password": PASSWORD},
        headers={"user-agent": "Firefox"},
    )

    assert auth.log_in.await_args is not None
    assert auth.log_in.await_args.kwargs["origin"] == Origin("testclient", "Firefox")


def test_logout_get_not_allowed(client: TestClient) -> None:
    assert client.get("/logout").status_code == 405


def test_home_page_logged_in(client: TestClient, auth: MagicMock, logged_in: Viewer) -> None:
    response = client.get("/")

    text = response.text
    assert '<a class="logged-in-user-username" href="/user/MyUser">MyUser</a>' in text
    assert '<a class="logged-in-user-notifications" href="/notifications">' in text
    assert 'href="/register"' not in text
    assert 'href="/login"' not in text
    assert (
        '<button class="btn-link site-header-sidebar-button" type="button"'
        ' popovertarget="sidebar">Sidebar</button>'
    ) in text
    assert '<aside id="sidebar" popover>' in text
    assert 'popovertarget="sidebar" popovertargetaction="hide">Close sidebar</button>' in text
    assert response.headers["cache-control"] == "private, no-store"
    auth.current_user.assert_awaited_once_with("token")


@pytest.mark.parametrize(
    ("notifications", "messages", "modmail", "reports", "button"),
    [
        (
            1,
            2,
            3,
            4,
            'popovertarget="sidebar" aria-label="Sidebar, 3 unread, 7 for moderators">Sidebar'
            '<span class="unread-count">3</span>'
            '<span class="unread-count unread-count-mod">7</span>'
            "</button>",
        ),
        (
            0,
            0,
            2,
            0,
            'popovertarget="sidebar" aria-label="Sidebar, 2 for moderators">Sidebar'
            '<span class="unread-count unread-count-mod">2</span>'
            "</button>",
        ),
    ],
    ids=["personal-and-mod", "mod-only"],
)
def test_sidebar_button_badges(
    client: TestClient,
    notification_service: MagicMock,
    conversation_service: MagicMock,
    modmail_service: MagicMock,
    report_service: MagicMock,
    admin: Viewer,
    notifications: int,
    messages: int,
    modmail: int,
    reports: int,
    button: str,
) -> None:
    notification_service.unread_count.return_value = notifications
    conversation_service.unread_count.return_value = messages
    modmail_service.unread_count.return_value = modmail
    report_service.open_count.return_value = reports

    assert button in client.get("/").text


@pytest.mark.parametrize("path", ["/login", "/register"])
def test_logged_in_redirected_from_forms(client: TestClient, logged_in: Viewer, path: str) -> None:
    response = client.get(path)

    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_sidebar_username_escaped(client: TestClient, log_in: Callable[[Viewer], Viewer]) -> None:
    log_in(make_viewer(id=8, username="<b>x</b>"))

    response = client.get("/")

    assert "<b>x</b>" not in response.text
    assert "&lt;b&gt;x&lt;/b&gt;" in response.text


def test_login_htmx_failure_returns_form(client: TestClient) -> None:
    response = client.post(
        "/login", data={"username": " MyUser ", "password": PASSWORD}, headers=HTMX
    )

    assert response.status_code == 422
    assert response.text.startswith("<form")
    assert "<html" not in response.text
    assert 'id="login-form"' in response.text
    assert 'value="MyUser"' in response.text
    assert "Incorrect username or password." in response.text
    password_input = response.text[response.text.index('id="password"') :]
    assert "value=" not in password_input[: password_input.index(">")]


def test_login_htmx_rate_limited(client: TestClient, auth: MagicMock) -> None:
    auth.log_in.side_effect = RateLimited(timedelta(seconds=61))

    response = client.post(
        "/login", data={"username": "MyUser", "password": PASSWORD}, headers=HTMX
    )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "61"
    assert response.text.startswith('<form id="login-form"')
    assert "Too many attempts. Try again in 2 minutes." in response.text


def test_login_htmx_success(client: TestClient, auth: MagicMock) -> None:
    auth.log_in.return_value = "new-token"

    response = client.post(
        "/login", data={"username": "MyUser", "password": PASSWORD}, headers=HTMX
    )

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/"
    assert response.cookies["session"] == "new-token"
    assert "location" not in response.headers


@pytest.mark.parametrize("path", ["/login", "/register"])
def test_htmx_get_gets_full_page(client: TestClient, path: str) -> None:
    assert client.get(path, headers=HTMX).text.startswith("<!doctype html>")


def test_register_htmx_invalid_returns_form(client: TestClient, auth: MagicMock) -> None:
    _refuse(auth, errors={"password": "Too short.", "password_confirm": "Doesn't match."})

    response = client.post(
        "/register",
        data={"invite_code": INVITE_CODE, "username": "MyUser", "password": "x"},
        headers=HTMX,
    )

    assert response.status_code == 422
    assert response.text.startswith('<form id="register-form"')
    assert "<html" not in response.text
    assert "data-keep-passwords" in response.text
    assert "Too short." in response.text
    assert "Doesn&#39;t match." in response.text
    assert 'aria-invalid="true" aria-describedby="password-error"' in response.text
    assert 'aria-invalid="true" aria-describedby="password_confirm-error"' in response.text


def test_register_htmx_rate_limited(client: TestClient, auth: MagicMock) -> None:
    auth.register.side_effect = RateLimited(timedelta(minutes=30))

    response = client.post("/register", data={"username": "MyUser"}, headers=HTMX)

    assert response.status_code == 429
    assert response.headers["retry-after"] == "1800"
    assert response.text.startswith('<form id="register-form"')
    assert "Too many attempts. Try again in 30 minutes." in response.text


def test_register_htmx_success(client: TestClient) -> None:
    response = client.post(
        "/register",
        data={"invite_code": INVITE_CODE, "username": "MyUser", "password": PASSWORD},
        headers=HTMX,
    )

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/register/complete"
    assert "location" not in response.headers


@pytest.mark.parametrize("headers", [{}, HTMX], ids=["page", "htmx"])
@pytest.mark.parametrize(
    ("refusal", "status_code"),
    [
        (
            RegistrationInvalid("MyUser", INVITE_CODE, {"password_confirm": "Doesn't match."}),
            422,
        ),
        (RateLimited(timedelta(minutes=30)), 429),
    ],
    ids=["invalid", "rate-limited"],
)
def test_register_never_echoes_password(
    client: TestClient,
    auth: MagicMock,
    headers: dict[str, str],
    refusal: Exception,
    status_code: int,
) -> None:
    password = "hunter2-unique-9f3"
    auth.register.side_effect = refusal

    response = client.post(
        "/register",
        data={"invite_code": INVITE_CODE, "username": "MyUser", "password": password},
        headers=headers,
    )

    assert response.status_code == status_code
    assert password not in response.text


RESET_MAIL = OutgoingMail(to=EMAIL, subject="Reset", body="Link")


def test_reset_request_form(client: TestClient) -> None:
    response = client.get("/password-reset")

    assert response.status_code == 200
    assert 'name="username"' in response.text
    assert 'name="email" type="email" autocomplete="email"' in response.text
    assert "data-keep" in response.text
    assert "Password reset needs a recovery email set on the account." in response.text


def test_reset_request_form_logged_in(client: TestClient, logged_in: Viewer) -> None:
    assert client.get("/password-reset").status_code == 200


@pytest.mark.parametrize(
    ("mail", "sent"),
    [(None, []), (RESET_MAIL, [call(RESET_MAIL)])],
    ids=["no-match", "match"],
)
def test_reset_request_same_response(
    client: TestClient, recovery_service: MagicMock, mail: OutgoingMail | None, sent: list[Any]
) -> None:
    recovery_service.request_password_reset.return_value = mail

    response = client.post("/password-reset", data={"username": " MyUser ", "email": EMAIL})

    assert response.status_code == 303
    assert response.headers["location"] == "/password-reset/sent"
    assert response.text == ""
    recovery_service.request_password_reset.assert_awaited_once_with(
        username=" MyUser ", email=EMAIL, origin=ORIGIN
    )
    # TestClient runs background tasks before returning
    assert recovery_service.send_reset_mail.await_args_list == sent


def test_reset_request_htmx_redirects(client: TestClient, recovery_service: MagicMock) -> None:
    response = client.post(
        "/password-reset",
        data={"username": "MyUser", "email": EMAIL},
        headers=HTMX,
    )

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/password-reset/sent"


@pytest.mark.parametrize("headers", [{}, HTMX])
def test_reset_request_rate_limited(
    client: TestClient, recovery_service: MagicMock, headers: dict[str, str]
) -> None:
    recovery_service.request_password_reset.side_effect = RateLimited(timedelta(minutes=5))

    response = client.post(
        "/password-reset", data={"username": " MyUser ", "email": EMAIL}, headers=headers
    )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "300"
    assert "Too many attempts. Try again in 5 minutes." in response.text
    assert 'value="MyUser"' in response.text
    assert EMAIL not in response.text
    recovery_service.send_reset_mail.assert_not_awaited()


def test_reset_sent_page(client: TestClient, recovery_service: MagicMock) -> None:
    response = client.get("/password-reset/sent")

    assert response.status_code == 200
    assert (
        "If that username has that recovery email, a reset link is on its way. "
        "It expires in 1 hour."
    ) in response.text
    recovery_service.reset_token_live.assert_not_awaited()


def test_reset_form(client: TestClient, recovery_service: MagicMock) -> None:
    response = client.get("/password-reset/reset-token")

    assert response.status_code == 200
    assert 'action="/password-reset/reset-token"' in response.text
    assert 'name="password"' in response.text
    assert 'name="password_confirm"' in response.text
    assert 'name="end_other_sessions" type="checkbox" value="1" checked' in response.text
    assert "Log out other sessions" in response.text
    recovery_service.reset_token_live.assert_awaited_once_with("reset-token")
    recovery_service.reset_password.assert_not_awaited()


def test_reset_form_expired(client: TestClient, recovery_service: MagicMock) -> None:
    recovery_service.reset_token_live.return_value = False

    response = client.get("/password-reset/reset-token")

    assert response.status_code == 410
    assert "This link has expired or was already used." in response.text
    assert 'href="/password-reset"' in response.text


@pytest.mark.parametrize(
    ("submitted", "end_other_sessions"), [({"end_other_sessions": "1"}, True), ({}, False)]
)
def test_reset_password_logs_in(
    client: TestClient,
    recovery_service: MagicMock,
    submitted: dict[str, str],
    end_other_sessions: bool,
) -> None:
    response = client.post(
        "/password-reset/reset-token",
        data={"password": NEW_PASSWORD, "password_confirm": NEW_PASSWORD, **submitted},
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert "session=new-session" in response.headers["set-cookie"]
    recovery_service.reset_password.assert_awaited_once_with(
        token="reset-token",
        password=NEW_PASSWORD,
        password_confirm=NEW_PASSWORD,
        end_other_sessions=end_other_sessions,
        old_login_token=None,
        origin=ORIGIN,
    )


def test_reset_password_ends_old_session(client: TestClient, recovery_service: MagicMock) -> None:
    client.cookies.set("session", "old-session")

    client.post(
        "/password-reset/reset-token",
        data={"password": NEW_PASSWORD, "password_confirm": NEW_PASSWORD},
    )

    assert recovery_service.reset_password.await_args is not None
    assert recovery_service.reset_password.await_args.kwargs["old_login_token"] == "old-session"


def test_reset_password_expired(client: TestClient, recovery_service: MagicMock) -> None:
    recovery_service.reset_password.side_effect = PasswordResetExpired()

    response = client.post(
        "/password-reset/reset-token",
        data={"password": NEW_PASSWORD, "password_confirm": NEW_PASSWORD},
    )

    assert response.status_code == 410
    assert "This link has expired or was already used." in response.text
    assert "set-cookie" not in response.headers


def test_reset_password_expired_htmx(client: TestClient, recovery_service: MagicMock) -> None:
    recovery_service.reset_password.side_effect = PasswordResetExpired()

    response = client.post(
        "/password-reset/reset-token",
        data={"password": NEW_PASSWORD, "password_confirm": NEW_PASSWORD},
        headers=HTMX,
    )

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/password-reset/reset-token"


@pytest.mark.parametrize(("headers", "full_page"), [({}, True), (HTMX, False)])
@pytest.mark.parametrize(
    ("submitted", "checked"), [({}, False), ({"end_other_sessions": "1"}, True)]
)
def test_reset_password_invalid(
    client: TestClient,
    recovery_service: MagicMock,
    headers: dict[str, str],
    full_page: bool,
    submitted: dict[str, str],
    checked: bool,
) -> None:
    recovery_service.reset_password.side_effect = PasswordResetInvalid(
        {"password": "Too short.", "password_confirm": "Passwords don't match."}
    )

    response = client.post(
        "/password-reset/reset-token",
        data={"password": "short", "password_confirm": "other", **submitted},
        headers=headers,
    )

    assert response.status_code == 422
    assert "Too short." in response.text
    assert "Passwords don&#39;t match." in response.text
    assert 'action="/password-reset/reset-token"' in response.text
    assert "short" not in response.text.replace("Too short.", "")
    assert 'name="end_other_sessions" type="checkbox"' in response.text
    assert ('value="1" checked' in response.text) is checked
    assert ("<html" in response.text) is full_page
    assert "set-cookie" not in response.headers
