from collections.abc import Iterator
from datetime import timedelta
from unittest.mock import MagicMock, create_autospec

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from endless_moe.config import Settings, get_settings
from endless_moe.data.login_sessions import LOGIN_SESSION_TTL
from endless_moe.data.posts import PostPage
from endless_moe.data.rate_limits import RateLimited
from endless_moe.data.users import PASSWORD_MIN_LENGTH
from endless_moe.deps import (
    get_auth,
    get_ban_service,
    get_bookmark_service,
    get_conversation_service,
    get_group_service,
    get_ignore_service,
    get_mod_note_service,
    get_modmail_service,
    get_notification_service,
    get_post_service,
    get_recovery_service,
    get_report_service,
)
from endless_moe.main import app
from endless_moe.models import User
from endless_moe.models.audit_event import Origin
from endless_moe.models.viewer import Viewer
from endless_moe.routers.auth import LOGIN_FAILED
from endless_moe.services.auth import (
    INVITE_CODE_INVALID,
    AuthService,
    Registration,
    RegistrationInvalid,
)
from endless_moe.services.conversations import ConversationService
from endless_moe.services.mod_notes import ModNoteService
from endless_moe.services.modmail import ModmailService
from endless_moe.services.posts import PostService
from endless_moe.services.recovery import (
    OutgoingMail,
    PasswordResetExpired,
    PasswordResetInvalid,
    RecoveryService,
)

INVITE_CODE = "ABCDE-FGHJK-MNPQR"
PASSWORD = "mai waifu"
EMAIL = "me@example.com"
NEW_PASSWORD = "new waifu"
# TestClient's request.client.host and default User-Agent
ORIGIN = Origin("testclient", "testclient")


@pytest.fixture
def auth() -> MagicMock:
    """Return a mock `AuthService`; by default registration succeeds and nobody is logged in."""
    mock: MagicMock = create_autospec(AuthService, instance=True)
    mock.register.return_value = Registration(
        User(id=7, username="MyUser", password_hash="x"), None
    )
    mock.log_in.return_value = None
    mock.log_out.return_value = None
    mock.current_user.return_value = None
    return mock


@pytest.fixture
def settings() -> Settings:
    # TestClient talks plain HTTP, which a Secure cookie is never sent over
    return Settings(database_url="", redis_url="", environment="local")


@pytest.fixture
def post_service() -> MagicMock:
    """Return a mock `PostService` with an empty front page."""
    mock: MagicMock = create_autospec(PostService, instance=True)
    mock.front_page.return_value = PostPage([], None)
    return mock


@pytest.fixture
def recovery() -> MagicMock:
    """Return a mock `RecoveryService`; by default no reset matches and links are live."""
    mock: MagicMock = create_autospec(RecoveryService, instance=True)
    mock.request_password_reset.return_value = None
    mock.send_reset_mail.return_value = None
    mock.reset_token_live.return_value = True
    mock.reset_password.return_value = "new-session"
    return mock


@pytest.fixture
def mod_note_service() -> MagicMock:
    """Return a mock `ModNoteService` with no summaries, for the front page."""
    mock: MagicMock = create_autospec(ModNoteService, instance=True)
    mock.summaries.return_value = {}
    return mock


@pytest.fixture
def conversation_service() -> MagicMock:
    mock: MagicMock = create_autospec(ConversationService, instance=True)
    # current_viewer renders the count in the header; the autospec default is a truthy mock
    mock.unread_count.return_value = 0
    return mock


@pytest.fixture
def modmail_service() -> MagicMock:
    mock: MagicMock = create_autospec(ModmailService, instance=True)
    # current_viewer renders the count in the header for holders
    mock.unread_count.return_value = 0
    return mock


@pytest.fixture
def client(
    auth: MagicMock,
    post_service: MagicMock,
    recovery: MagicMock,
    mod_note_service: MagicMock,
    settings: Settings,
    conversation_service: MagicMock,
    modmail_service: MagicMock,
    ban_service: MagicMock,
    notification_service: MagicMock,
    report_service: MagicMock,
    bookmark_service: MagicMock,
    ignore_service: MagicMock,
    group_service: MagicMock,
) -> Iterator[TestClient]:
    app.dependency_overrides[get_auth] = lambda: auth
    app.dependency_overrides[get_group_service] = lambda: group_service
    app.dependency_overrides[get_notification_service] = lambda: notification_service
    app.dependency_overrides[get_ban_service] = lambda: ban_service
    app.dependency_overrides[get_modmail_service] = lambda: modmail_service
    app.dependency_overrides[get_report_service] = lambda: report_service
    app.dependency_overrides[get_conversation_service] = lambda: conversation_service
    app.dependency_overrides[get_mod_note_service] = lambda: mod_note_service
    app.dependency_overrides[get_post_service] = lambda: post_service
    app.dependency_overrides[get_recovery_service] = lambda: recovery
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_bookmark_service] = lambda: bookmark_service
    app.dependency_overrides[get_ignore_service] = lambda: ignore_service
    yield TestClient(app, follow_redirects=False)
    app.dependency_overrides.clear()


@pytest.fixture
def account(client: TestClient, auth: MagicMock) -> Viewer:
    """Log `client` in: it sends a session cookie that the service resolves to this user."""
    user = Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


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
    auth: MagicMock,
    username: str = "MyUser",
    errors: dict[str, str] | None = None,
    email_note: str = "",
) -> None:
    auth.register.side_effect = RegistrationInvalid(
        username, INVITE_CODE, errors or {"username": "Refused."}, email_note
    )


def test_form_renders(client: TestClient) -> None:
    response = client.get("/register")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    for name in ("username", "password", "password_confirm"):
        assert f'name="{name}"' in response.text
    assert f"at least {PASSWORD_MIN_LENGTH} characters" in response.text
    assert '<aside id="sidebar" popover>' in response.text


def test_register_page_has_invite_field_first(client: TestClient) -> None:
    response = client.get("/register")

    assert response.text.index('name="invite_code"') < response.text.index('name="username"')
    assert '<label class="form-label" for="invite_code">Invite code</label>' in response.text


def test_register_passes_invite_code(client: TestClient, auth: MagicMock) -> None:
    _register(client, invite_code="ABCDE-FGHJK-MNPQR")

    assert auth.register.await_args is not None
    assert auth.register.await_args.kwargs["invite_code"] == "ABCDE-FGHJK-MNPQR"


def test_register_invalid_code_rerenders(client: TestClient, auth: MagicMock) -> None:
    auth.register.side_effect = RegistrationInvalid(
        "MyUser", "bad", {"invite_code": INVITE_CODE_INVALID}
    )

    response = _register(client, invite_code="bad")

    assert response.status_code == 422
    assert "That invite code isn&#39;t valid." in response.text
    assert 'value="bad"' in response.text
    assert 'aria-describedby="invite_code-error"' in response.text
    assert 'value="MyUser"' in response.text


def test_register_redirects(client: TestClient, auth: MagicMock) -> None:
    response = _register(client)

    assert response.status_code == 303
    assert response.headers["location"] == "/register/complete"
    auth.register.assert_awaited_once_with(
        invite_code=INVITE_CODE,
        username="MyUser",
        password=PASSWORD,
        password_confirm=PASSWORD,
        email="",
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
    )

    auth.register.assert_awaited_once_with(
        invite_code=f" {INVITE_CODE} ",
        username="  MyUser ",
        password=f" {PASSWORD} ",
        password_confirm="x",
        email="",
        email_note="",
        origin=ORIGIN,
    )


def test_refused_rerenders_every_error(client: TestClient, auth: MagicMock) -> None:
    _refuse(
        auth,
        errors={
            "username": "Bad username.",
            "password": "Bad password.",
            "password_confirm": "Passwords don't match.",
        },
    )

    response = _register(client)

    assert response.status_code == 422
    assert "Bad username." in response.text
    assert "Bad password." in response.text
    assert "Passwords don&#39;t match." in response.text


def test_rerender_keeps_username_not_password(client: TestClient, auth: MagicMock) -> None:
    _refuse(auth, username="MyUser")

    response = _register(client)

    assert 'value="MyUser"' in response.text
    assert PASSWORD not in response.text


def test_username_escaped(client: TestClient, auth: MagicMock) -> None:
    _refuse(auth, username="<script>x</script>")

    response = _register(client, username="<script>x</script>")

    assert response.status_code == 422
    assert "<script>x" not in response.text
    assert "&lt;script&gt;x" in response.text


def test_missing_fields_rerender(client: TestClient, auth: MagicMock) -> None:
    _refuse(auth, username="")

    response = client.post("/register", data={})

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


def test_json_body_rerenders_form(client: TestClient, auth: MagicMock) -> None:
    _refuse(auth, username="")

    response = client.post(
        "/register",
        json={"username": "MyUser", "password": PASSWORD, "password_confirm": PASSWORD},
    )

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


def test_oversized_field_rejected_by_parser(client: TestClient, auth: MagicMock) -> None:
    big = "a" * (1024 * 1024 + 1)

    response = _register(client, password=big)

    assert response.status_code == 400
    auth.register.assert_not_awaited()


def test_too_many_fields_rejected_by_parser(client: TestClient, auth: MagicMock) -> None:
    extra = "&".join(f"f{i}=x" for i in range(1000))

    response = _post_urlencoded(
        client, f"username=MyUser&password={PASSWORD}&password_confirm={PASSWORD}&{extra}".encode()
    )

    assert response.status_code == 400
    auth.register.assert_not_awaited()


def test_register_passes_email_untouched(client: TestClient, auth: MagicMock) -> None:
    _register(client, email=f" {EMAIL} ", email_note=" work gmail ")

    assert auth.register.await_args is not None
    assert auth.register.await_args.kwargs["email"] == f" {EMAIL} "
    assert auth.register.await_args.kwargs["email_note"] == " work gmail "


@pytest.mark.parametrize(
    ("confirmation_sent", "location"),
    [
        (None, "/register/complete"),
        (True, "/register/complete?confirm=sent"),
        (False, "/register/complete?confirm=failed"),
    ],
)
def test_register_redirect_per_confirmation(
    client: TestClient, auth: MagicMock, confirmation_sent: bool | None, location: str
) -> None:
    auth.register.return_value = Registration(
        User(id=7, username="MyUser", password_hash="x"), confirmation_sent
    )

    response = _register(client, email=EMAIL)

    assert response.status_code == 303
    assert response.headers["location"] == location


def test_form_has_email_fields(client: TestClient) -> None:
    response = client.get("/register")

    assert 'name="email" type="email" autocomplete="email"' in response.text
    assert "data-keep" in response.text
    assert 'name="email_note"' in response.text
    assert 'maxlength="100"' in response.text
    assert "Recovery email (optional)" in response.text
    assert response.text.index('name="password_confirm"') < response.text.index('name="email"')


def test_rerender_keeps_note_not_email(client: TestClient, auth: MagicMock) -> None:
    _refuse(
        auth,
        errors={"username": "Taken.", "email_note": "Notes may be at most 100 characters."},
        email_note="work gmail",
    )

    response = _register(client, email=EMAIL, email_note="work gmail")

    assert response.status_code == 422
    assert 'value="work gmail"' in response.text
    assert "Notes may be at most 100 characters." in response.text
    assert 'aria-describedby="email_note-hint email_note-error"' in response.text
    assert EMAIL not in response.text


def test_rerender_email_error_not_email(client: TestClient, auth: MagicMock) -> None:
    _refuse(auth, errors={"email": "Enter a valid email address."})

    response = _register(client, email="me@bad")

    assert response.status_code == 422
    assert "Enter a valid email address." in response.text
    assert 'aria-describedby="email-hint email-error"' in response.text
    assert "me@bad" not in response.text


def test_rate_limited_rerender_lacks_email(client: TestClient, auth: MagicMock) -> None:
    auth.register.side_effect = RateLimited(timedelta(minutes=5))

    response = _register(client, email=EMAIL, email_note=" work gmail ")

    assert response.status_code == 429
    assert 'value="work gmail"' in response.text
    assert EMAIL not in response.text


@pytest.mark.parametrize(
    ("confirm", "text"),
    [
        ("sent", "A confirm link was sent to your recovery email. It expires in 24 hours."),
        ("failed", "The confirm email couldn't be sent."),
    ],
)
def test_complete_page_confirm(client: TestClient, confirm: str, text: str) -> None:
    response = client.get(f"/register/complete?confirm={confirm}")

    assert text in response.text


def test_complete_page_no_confirm(client: TestClient) -> None:
    response = client.get("/register/complete")

    assert "confirm link" not in response.text
    assert "confirm email" not in response.text


def test_complete_page(client: TestClient) -> None:
    response = client.get("/register/complete")

    assert response.status_code == 200
    assert "Account created" in response.text
    assert "<aside" not in response.text


def test_home_page(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert 'href="/register"' in response.text


def test_stylesheet_served(client: TestClient) -> None:
    response = client.get("/static/css/main.css")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/css")


def _login(client: TestClient, username: str = "MyUser", password: str = PASSWORD) -> Response:
    return client.post("/login", data={"username": username, "password": password})


def test_login_form_renders(client: TestClient) -> None:
    response = client.get("/login")

    assert response.status_code == 200
    for name in ("username", "password"):
        assert f'name="{name}"' in response.text
    assert 'autocomplete="current-password"' in response.text


def test_login_sets_cookie(client: TestClient, auth: MagicMock) -> None:
    auth.log_in.return_value = "new-token"

    response = _login(client)

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert response.cookies["session"] == "new-token"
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


def test_login_cookie_attributes(client: TestClient, auth: MagicMock) -> None:
    auth.log_in.return_value = "new-token"

    cookie = _login(client).headers["set-cookie"].lower()

    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "path=/" in cookie
    assert f"max-age={int(LOGIN_SESSION_TTL.total_seconds())}" in cookie
    assert "secure" not in cookie


def test_login_secure_cookie(client: TestClient, auth: MagicMock, settings: Settings) -> None:
    auth.log_in.return_value = "new-token"
    settings.environment = "production"

    cookie = _login(client).headers["set-cookie"]

    assert cookie.startswith("__Host-session=")
    assert "Secure" in cookie


def test_login_failure_rerenders(client: TestClient) -> None:
    response = _login(client, password="wrong password")

    assert response.status_code == 422
    assert LOGIN_FAILED in response.text
    assert "set-cookie" not in response.headers


def test_login_failure_keeps_stripped_username_not_password(client: TestClient) -> None:
    response = _login(client, username="  MyUser ", password="wrong password")

    assert 'value="MyUser"' in response.text
    assert "wrong password" not in response.text


def test_login_rate_limited(client: TestClient, auth: MagicMock) -> None:
    auth.log_in.side_effect = RateLimited(timedelta(seconds=61))

    response = _login(client, username="  MyUser ")

    assert response.status_code == 429
    assert response.headers["retry-after"] == "61"
    assert "Too many attempts. Try again in 2 minutes." in response.text
    assert 'value="MyUser"' in response.text
    assert PASSWORD not in response.text
    assert "set-cookie" not in response.headers


def test_login_rate_limited_one_minute(client: TestClient, auth: MagicMock) -> None:
    auth.log_in.side_effect = RateLimited(timedelta(seconds=1))

    response = _login(client)

    assert response.headers["retry-after"] == "1"
    assert "Try again in 1 minute." in response.text


def test_register_rate_limited(client: TestClient, auth: MagicMock) -> None:
    auth.register.side_effect = RateLimited(timedelta(minutes=30))

    response = _register(client, username="  MyUser ", invite_code=f" {INVITE_CODE} ")

    assert response.status_code == 429
    assert response.headers["retry-after"] == "1800"
    assert "Too many attempts. Try again in 30 minutes." in response.text
    assert 'value="MyUser"' in response.text
    assert f'value="{INVITE_CODE}"' in response.text
    assert PASSWORD not in response.text


def test_logout_ends_session(client: TestClient, auth: MagicMock, account: Viewer) -> None:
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


def test_current_user_from_cookie(client: TestClient, auth: MagicMock, account: Viewer) -> None:
    client.get("/")

    auth.current_user.assert_awaited_once_with("token")


def test_logged_in_sidebar(client: TestClient, account: Viewer) -> None:
    response = client.get("/")

    assert '<a class="logged-in-user-username" href="/user/MyUser">MyUser</a>' in response.text
    assert '<a class="logged-in-user-notifications" href="/notifications">' in response.text
    assert 'href="/register"' not in response.text
    assert 'href="/login"' not in response.text


def test_sidebar_button_logged_in_no_badge(client: TestClient, account: Viewer) -> None:
    text = client.get("/").text

    assert (
        '<button class="btn-link site-header-sidebar-button" type="button"'
        ' popovertarget="sidebar">Sidebar</button>'
    ) in text
    assert '<aside id="sidebar" popover>' in text
    assert 'popovertarget="sidebar" popovertargetaction="hide">Close sidebar</button>' in text


def test_sidebar_button_badges_split_personal_and_mod(
    client: TestClient,
    auth: MagicMock,
    conversation_service: MagicMock,
    notification_service: MagicMock,
    modmail_service: MagicMock,
    report_service: MagicMock,
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=7, username="MyUser", is_admin=True, grants=frozenset(), ban=None
    )
    notification_service.unread_count.return_value = 1
    conversation_service.unread_count.return_value = 2
    modmail_service.unread_count.return_value = 3
    report_service.open_count.return_value = 4

    text = client.get("/").text

    assert (
        'popovertarget="sidebar" aria-label="Sidebar, 3 unread, 7 for moderators">Sidebar'
        '<span class="unread-count">3</span>'
        '<span class="unread-count unread-count-mod">7</span>'
        "</button>"
    ) in text


def test_sidebar_button_mod_badge_only(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=7, username="MyUser", is_admin=True, grants=frozenset(), ban=None
    )
    modmail_service.unread_count.return_value = 2

    text = client.get("/").text

    assert (
        'popovertarget="sidebar" aria-label="Sidebar, 2 for moderators">Sidebar'
        '<span class="unread-count unread-count-mod">2</span>'
        "</button>"
    ) in text


def test_sidebar_button_absent_without_sidebar(client: TestClient) -> None:
    assert "site-header-sidebar-button" not in client.get("/login").text


def test_sidebar_button_logged_out_page_with_sidebar(client: TestClient) -> None:
    text = client.get("/register").text

    assert 'popovertarget="sidebar">Sidebar</button>' in text


def test_logged_in_page_private(client: TestClient, account: Viewer) -> None:
    assert client.get("/").headers["cache-control"] == "private, no-store"


def test_logged_out_page_cache_unset(client: TestClient) -> None:
    assert "cache-control" not in client.get("/").headers


def test_logged_out_header(client: TestClient) -> None:
    response = client.get("/")

    assert "logged-in-user" not in response.text
    assert 'href="/login"' in response.text


def test_logged_in_redirected_from_forms(client: TestClient, account: Viewer) -> None:
    for path in ("/login", "/register"):
        response = client.get(path)
        assert response.status_code == 303
        assert response.headers["location"] == "/"


def test_sidebar_username_escaped(client: TestClient, auth: MagicMock, account: Viewer) -> None:
    auth.current_user.return_value = Viewer(
        id=8, username="<b>x</b>", is_admin=False, grants=frozenset(), ban=None
    )

    response = client.get("/")

    assert "<b>x</b>" not in response.text
    assert "&lt;b&gt;x&lt;/b&gt;" in response.text


HTMX = {"HX-Request": "true"}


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


def test_login_page_has_htmx_form(client: TestClient) -> None:
    text = client.get("/login").text

    assert 'hx-post="/login"' in text
    assert 'id="login-form"' in text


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


@pytest.mark.parametrize("headers", [{}, HTMX])
@pytest.mark.parametrize("refusal", ["invalid", "rate_limited"])
def test_register_never_echoes_password(
    client: TestClient, auth: MagicMock, headers: dict[str, str], refusal: str
) -> None:
    password = "hunter2-unique-9f3"
    if refusal == "invalid":
        _refuse(auth, errors={"password_confirm": "Doesn't match."})
    else:
        auth.register.side_effect = RateLimited(timedelta(minutes=30))

    response = client.post(
        "/register",
        data={"invite_code": INVITE_CODE, "username": "MyUser", "password": password},
        headers=headers,
    )

    assert response.status_code in (422, 429)
    assert password not in response.text


RESET_MAIL = OutgoingMail(to=EMAIL, subject="Reset", body="Link")


def test_login_form_links_reset(client: TestClient) -> None:
    response = client.get("/login")

    assert 'href="/password-reset"' in response.text
    assert "Forgot password?" in response.text


def test_reset_request_form(client: TestClient) -> None:
    response = client.get("/password-reset")

    assert response.status_code == 200
    assert 'name="username"' in response.text
    assert 'name="email" type="email" autocomplete="email"' in response.text
    assert "data-keep" in response.text
    assert "Password reset needs a recovery email set on the account." in response.text


def test_reset_request_form_logged_in(client: TestClient, account: Viewer) -> None:
    assert client.get("/password-reset").status_code == 200


@pytest.mark.parametrize("mail", [None, RESET_MAIL])
def test_reset_request_same_response(
    client: TestClient, recovery: MagicMock, mail: OutgoingMail | None
) -> None:
    recovery.request_password_reset.return_value = mail

    response = client.post("/password-reset", data={"username": " MyUser ", "email": EMAIL})

    assert response.status_code == 303
    assert response.headers["location"] == "/password-reset/sent"
    assert response.text == ""
    recovery.request_password_reset.assert_awaited_once_with(
        username=" MyUser ", email=EMAIL, origin=ORIGIN
    )
    if mail is None:
        recovery.send_reset_mail.assert_not_awaited()
    else:
        # TestClient runs background tasks before returning
        recovery.send_reset_mail.assert_awaited_once_with(mail)


def test_reset_request_htmx_redirects(client: TestClient, recovery: MagicMock) -> None:
    response = client.post(
        "/password-reset",
        data={"username": "MyUser", "email": EMAIL},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/password-reset/sent"


@pytest.mark.parametrize("headers", [{}, {"HX-Request": "true"}])
def test_reset_request_rate_limited(
    client: TestClient, recovery: MagicMock, headers: dict[str, str]
) -> None:
    recovery.request_password_reset.side_effect = RateLimited(timedelta(minutes=5))

    response = client.post(
        "/password-reset", data={"username": " MyUser ", "email": EMAIL}, headers=headers
    )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "300"
    assert "Too many attempts. Try again in 5 minutes." in response.text
    assert 'value="MyUser"' in response.text
    assert EMAIL not in response.text
    recovery.send_reset_mail.assert_not_awaited()


def test_reset_sent_page(client: TestClient, recovery: MagicMock) -> None:
    response = client.get("/password-reset/sent")

    assert response.status_code == 200
    assert (
        "If that username has that recovery email, a reset link is on its way. "
        "It expires in 1 hour."
    ) in response.text
    recovery.reset_token_live.assert_not_awaited()


def test_reset_form(client: TestClient, recovery: MagicMock) -> None:
    response = client.get("/password-reset/reset-token")

    assert response.status_code == 200
    assert 'action="/password-reset/reset-token"' in response.text
    assert 'name="password"' in response.text
    assert 'name="password_confirm"' in response.text
    assert 'name="end_other_sessions" type="checkbox" value="1" checked' in response.text
    assert "Log out other sessions" in response.text
    recovery.reset_token_live.assert_awaited_once_with("reset-token")
    recovery.reset_password.assert_not_awaited()


def test_reset_form_expired(client: TestClient, recovery: MagicMock) -> None:
    recovery.reset_token_live.return_value = False

    response = client.get("/password-reset/reset-token")

    assert response.status_code == 410
    assert "This link has expired or was already used." in response.text
    assert 'href="/password-reset"' in response.text


def test_reset_password_logs_in(
    client: TestClient, recovery: MagicMock, settings: Settings
) -> None:
    response = client.post(
        "/password-reset/reset-token",
        data={
            "password": NEW_PASSWORD,
            "password_confirm": NEW_PASSWORD,
            "end_other_sessions": "1",
        },
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert "session=new-session" in response.headers["set-cookie"]
    recovery.reset_password.assert_awaited_once_with(
        token="reset-token",
        password=NEW_PASSWORD,
        password_confirm=NEW_PASSWORD,
        end_other_sessions=True,
        old_login_token=None,
        origin=ORIGIN,
    )


def test_reset_password_unchecked(client: TestClient, recovery: MagicMock) -> None:
    client.post(
        "/password-reset/reset-token",
        data={"password": NEW_PASSWORD, "password_confirm": NEW_PASSWORD},
    )

    assert recovery.reset_password.await_args is not None
    assert recovery.reset_password.await_args.kwargs["end_other_sessions"] is False


def test_reset_password_ends_old_session(client: TestClient, recovery: MagicMock) -> None:
    client.cookies.set("session", "old-session")

    client.post(
        "/password-reset/reset-token",
        data={"password": NEW_PASSWORD, "password_confirm": NEW_PASSWORD},
    )

    assert recovery.reset_password.await_args is not None
    assert recovery.reset_password.await_args.kwargs["old_login_token"] == "old-session"


def test_reset_password_expired(client: TestClient, recovery: MagicMock) -> None:
    recovery.reset_password.side_effect = PasswordResetExpired()

    response = client.post(
        "/password-reset/reset-token",
        data={"password": NEW_PASSWORD, "password_confirm": NEW_PASSWORD},
    )

    assert response.status_code == 410
    assert "This link has expired or was already used." in response.text
    assert "set-cookie" not in response.headers


def test_reset_password_expired_htmx(client: TestClient, recovery: MagicMock) -> None:
    recovery.reset_password.side_effect = PasswordResetExpired()

    response = client.post(
        "/password-reset/reset-token",
        data={"password": NEW_PASSWORD, "password_confirm": NEW_PASSWORD},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/password-reset/reset-token"


@pytest.mark.parametrize(("headers", "full_page"), [({}, True), ({"HX-Request": "true"}, False)])
def test_reset_password_invalid(
    client: TestClient, recovery: MagicMock, headers: dict[str, str], full_page: bool
) -> None:
    recovery.reset_password.side_effect = PasswordResetInvalid(
        {"password": "Too short.", "password_confirm": "Passwords don't match."}
    )

    response = client.post(
        "/password-reset/reset-token",
        data={"password": "short", "password_confirm": "other"},
        headers=headers,
    )

    assert response.status_code == 422
    assert "Too short." in response.text
    assert "Passwords don&#39;t match." in response.text
    assert 'action="/password-reset/reset-token"' in response.text
    assert "short" not in response.text.replace("Too short.", "")
    assert ("<html" in response.text) is full_page
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize(
    ("submitted", "checked"), [({}, False), ({"end_other_sessions": "1"}, True)]
)
def test_reset_password_invalid_keeps_unchecked(
    client: TestClient, recovery: MagicMock, submitted: dict[str, str], checked: bool
) -> None:
    recovery.reset_password.side_effect = PasswordResetInvalid({"password": "Too short."})

    response = client.post(
        "/password-reset/reset-token",
        data={"password": "short", "password_confirm": "short", **submitted},
    )

    assert response.status_code == 422
    assert 'name="end_other_sessions" type="checkbox"' in response.text
    assert ('value="1" checked' in response.text) is checked
