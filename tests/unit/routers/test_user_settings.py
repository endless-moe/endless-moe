from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, create_autospec

import pytest
from fastapi.testclient import TestClient

from endless_moe.config import Settings, get_settings
from endless_moe.connectors.mail import MailFailed
from endless_moe.data.rate_limits import RateLimited
from endless_moe.deps import (
    get_auth,
    get_ban_service,
    get_conversation_service,
    get_group_service,
    get_invite_service,
    get_modmail_service,
    get_notification_service,
    get_recovery_service,
    get_report_service,
    get_user_service,
)
from endless_moe.errors import Banned
from endless_moe.main import app
from endless_moe.models import InviteCode
from endless_moe.models.audit_event import Origin
from endless_moe.models.viewer import Preferences, Viewer
from endless_moe.routers.user_settings import (
    EMAIL_CONFIRM_SENT,
    EMAIL_REMOVED,
    EMAIL_SEND_FAILED,
    NO_INVITES_LEFT,
    PASSWORD_CHANGED,
    PASSWORD_CHANGED_OTHERS_ENDED,
)
from endless_moe.services.auth import AuthService, PasswordChangeInvalid
from endless_moe.services.conversations import ConversationService
from endless_moe.services.invites import InviteOverview, InviteService, NoInvitesLeft
from endless_moe.services.modmail import ModmailService
from endless_moe.services.recovery import (
    INVALID_EMAIL,
    EmailChangeInvalid,
    EmailStatus,
    RecoveryService,
)
from endless_moe.services.reports import ReportService
from endless_moe.services.users import (
    NO_CONTENT_CHOICE,
    NO_MESSAGES_CHOICE,
    WRONG_USERNAME,
    UserDeletionInvalid,
    UserService,
)

# TestClient's request.client.host and default User-Agent
ORIGIN = Origin("testclient", "testclient")


def _code() -> InviteCode:
    return InviteCode(
        id=1, code="ABCDEFGHJKMNPQR", created_at=datetime(2026, 10, 20, 12, tzinfo=UTC)
    )


@pytest.fixture
def auth() -> MagicMock:
    mock: MagicMock = create_autospec(AuthService, instance=True)
    mock.current_user.return_value = None
    return mock


@pytest.fixture
def invite_service() -> MagicMock:
    mock: MagicMock = create_autospec(InviteService, instance=True)
    # an instance attribute set in __init__, which autospec doesn't see
    mock.expiry = timedelta(days=10)
    mock.overview.return_value = InviteOverview([_code()], 2)
    return mock


@pytest.fixture
def user_service() -> MagicMock:
    mock: MagicMock = create_autospec(UserService, instance=True)
    return mock


@pytest.fixture
def recovery_service() -> MagicMock:
    mock: MagicMock = create_autospec(RecoveryService, instance=True)
    mock.email_status.return_value = EmailStatus(is_set=False, note=None, pending=False)
    mock.email_confirmation_live.return_value = True
    mock.confirm_email.return_value = True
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
    invite_service: MagicMock,
    user_service: MagicMock,
    recovery_service: MagicMock,
    conversation_service: MagicMock,
    modmail_service: MagicMock,
    ban_service: MagicMock,
    notification_service: MagicMock,
    group_service: MagicMock,
) -> Iterator[TestClient]:
    app.dependency_overrides[get_auth] = lambda: auth
    app.dependency_overrides[get_group_service] = lambda: group_service
    app.dependency_overrides[get_notification_service] = lambda: notification_service
    app.dependency_overrides[get_ban_service] = lambda: ban_service
    app.dependency_overrides[get_modmail_service] = lambda: modmail_service
    report_service = create_autospec(ReportService, instance=True)
    # current_viewer renders the count in the header for holders
    report_service.open_count.return_value = 0
    app.dependency_overrides[get_report_service] = lambda: report_service
    app.dependency_overrides[get_conversation_service] = lambda: conversation_service
    app.dependency_overrides[get_invite_service] = lambda: invite_service
    app.dependency_overrides[get_user_service] = lambda: user_service
    app.dependency_overrides[get_recovery_service] = lambda: recovery_service
    yield TestClient(app, follow_redirects=False)
    app.dependency_overrides.clear()


@pytest.fixture
def logged_in(client: TestClient, auth: MagicMock) -> Viewer:
    user = Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/settings/display"),
        ("GET", "/settings/account"),
        ("GET", "/invites"),
        ("POST", "/invites"),
        ("POST", "/invites/revoke"),
    ],
)
def test_user_settings_requires_login(
    client: TestClient, invite_service: MagicMock, method: str, path: str
) -> None:
    response = client.request(method, path)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    invite_service.overview.assert_not_awaited()
    invite_service.generate.assert_not_awaited()
    invite_service.revoke.assert_not_awaited()


def test_user_settings_lists_codes(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.get("/invites")

    assert response.status_code == 200
    assert '<h1 class="heading-main">Invites</h1>' in response.text
    assert '<section class="settings-section" id="invites">' in response.text
    assert "<h2>Invites</h2>" in response.text
    assert '<code class="invite-code">ABCDE-FGHJK-MNPQR</code>' in response.text
    assert 'datetime="2026-10-30T12:00:00+00:00"' in response.text
    assert 'name="code" value="ABCDEFGHJKMNPQR"' in response.text
    assert "You can generate 2 more invite codes." in response.text
    assert "Generate invite code" in response.text
    invite_service.overview.assert_awaited_once_with(logged_in)


def test_user_settings_singular(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer
) -> None:
    invite_service.overview.return_value = InviteOverview([], 1)

    assert "You can generate 1 more invite code." in client.get("/invites").text


def test_user_settings_none_left(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer
) -> None:
    invite_service.overview.return_value = InviteOverview([], 0)

    text = client.get("/invites").text

    assert "You have no invites to give out." in text
    assert 'class="invite-list"' not in text
    assert 'action="/invites"' not in text


def test_user_settings_admin(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer
) -> None:
    invite_service.overview.return_value = InviteOverview([], None)

    text = client.get("/invites").text

    assert "You can generate unlimited invite codes." in text
    assert 'action="/invites"' in text


def test_generate_redirects(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.post("/invites")

    assert response.status_code == 303
    assert response.headers["location"] == "/invites"
    invite_service.generate.assert_awaited_once_with(logged_in, ORIGIN)


def test_generate_none_left(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer
) -> None:
    invite_service.generate.side_effect = NoInvitesLeft

    response = client.post("/invites")

    assert response.status_code == 422
    assert NO_INVITES_LEFT in response.text
    assert '<code class="invite-code">ABCDE-FGHJK-MNPQR</code>' in response.text


@pytest.mark.parametrize("headers", [{}, {"HX-Request": "true"}])
def test_generate_banned(
    client: TestClient, invite_service: MagicMock, banned: Viewer, headers: dict[str, str]
) -> None:
    invite_service.generate.side_effect = Banned

    response = client.post("/invites", headers=headers)

    assert response.status_code == 403
    assert '<h1 class="heading-main">Account banned</h1>' in response.text


def test_settings_banned_without_generate_button(
    client: TestClient, invite_service: MagicMock, banned: Viewer
) -> None:
    response = client.get("/invites")

    assert response.status_code == 200
    assert "You can generate 2 more invite codes." in response.text
    assert 'action="/invites"' not in response.text
    # their codes can still be revoked
    assert 'action="/invites/revoke"' in response.text


def test_revoke_htmx_banned_without_generate_button(
    client: TestClient, invite_service: MagicMock, banned: Viewer
) -> None:
    response = client.post("/invites/revoke", data={"code": "ABCDE-FGHJK-MNPQR"}, headers=HTMX)

    assert response.status_code == 200
    assert 'action="/invites"' not in response.text
    invite_service.revoke.assert_awaited_once()


def test_revoke_redirects(client: TestClient, invite_service: MagicMock, logged_in: Viewer) -> None:
    response = client.post("/invites/revoke", data={"code": "ABCDE-FGHJK-MNPQR"})

    assert response.status_code == 303
    assert response.headers["location"] == "/invites"
    invite_service.revoke.assert_awaited_once_with(logged_in, "ABCDEFGHJKMNPQR", ORIGIN)


def test_revoke_normalizes(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer
) -> None:
    client.post("/invites/revoke", data={"code": " abcde-fghjk-mnpqr "})

    invite_service.revoke.assert_awaited_once_with(logged_in, "ABCDEFGHJKMNPQR", ORIGIN)


@pytest.mark.parametrize("data", [{}, {"code": "nope"}], ids=["missing", "malformed"])
def test_revoke_malformed_skips_service(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer, data: dict[str, str]
) -> None:
    response = client.post("/invites/revoke", data=data)

    assert response.status_code == 303
    assert response.headers["location"] == "/invites"
    invite_service.revoke.assert_not_awaited()


HTMX = {"HX-Request": "true"}


def test_generate_htmx_returns_section(
    client: TestClient, invite_service: MagicMock, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.post("/invites", headers=HTMX)

    assert response.status_code == 200
    assert response.text.startswith('<section class="settings-section" id="invites"')
    assert "<html" not in response.text
    assert "ABCDE-FGHJK-MNPQR" in response.text
    assert 'hx-post="/invites" hx-target="#invites"' in response.text
    assert [name for name, _, _ in invite_service.mock_calls] == ["generate", "overview"]
    invite_service.generate.assert_awaited_once_with(logged_in, ORIGIN)
    recovery_service.email_status.assert_not_awaited()


def test_generate_htmx_no_invites_left(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer
) -> None:
    invite_service.generate.side_effect = NoInvitesLeft()

    response = client.post("/invites", headers=HTMX)

    assert response.status_code == 422
    assert response.text.startswith('<section class="settings-section" id="invites"')
    assert NO_INVITES_LEFT in response.text


def test_revoke_htmx_returns_section(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.post("/invites/revoke", data={"code": "abcde-fghjk-mnpqr"}, headers=HTMX)

    assert response.status_code == 200
    assert response.text.startswith('<section class="settings-section" id="invites"')
    invite_service.revoke.assert_awaited_once_with(logged_in, "ABCDEFGHJKMNPQR", ORIGIN)


def test_revoke_htmx_malformed_code(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.post("/invites/revoke", data={"code": "nope"}, headers=HTMX)

    assert response.status_code == 200
    assert response.text.startswith('<section class="settings-section" id="invites"')
    invite_service.revoke.assert_not_awaited()


@pytest.mark.parametrize("path", ["/invites", "/invites/revoke"])
def test_invites_htmx_logged_out(client: TestClient, invite_service: MagicMock, path: str) -> None:
    response = client.post(path, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/login"
    assert "location" not in response.headers
    invite_service.generate.assert_not_awaited()
    invite_service.revoke.assert_not_awaited()


EMAIL_FORM = {"email": "Kaguya@Example.com", "email_note": " work ", "password": "mai waifu"}
TYPED_EMAIL = "Kaguya@Example.com"


def _assert_no_secrets(text: str) -> None:
    assert TYPED_EMAIL not in text
    assert TYPED_EMAIL.lower() not in text
    assert "mai waifu" not in text


def test_user_settings_recovery_not_set(
    client: TestClient, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    text = client.get("/settings/account").text

    assert '<section class="settings-section" id="recovery">' in text
    assert "<h2>Account recovery</h2>" in text
    assert "<p>Recovery email: not set</p>" in text
    assert "pending confirmation" not in text
    assert 'action="/settings/email"' in text
    assert 'hx-post="/settings/email" hx-target="#recovery"' in text
    assert 'action="/settings/email/remove"' not in text
    assert 'type="email"' in text
    assert "data-keep" in text
    recovery_service.email_status.assert_awaited_once_with(logged_in)


def test_user_settings_recovery_set(
    client: TestClient, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    recovery_service.email_status.return_value = EmailStatus(
        is_set=True, note="work <gmail>", pending=True
    )

    text = client.get("/settings/account").text

    assert "<p>Recovery email: set (work &lt;gmail&gt;)</p>" in text
    assert "pending confirmation" in text
    assert 'action="/settings/email/remove"' in text


@pytest.mark.parametrize("path", ["/settings/email", "/settings/email/remove"])
def test_email_forms_require_login(
    client: TestClient, recovery_service: MagicMock, path: str
) -> None:
    response = client.post(path, data=EMAIL_FORM)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    recovery_service.request_email_change.assert_not_awaited()
    recovery_service.remove_email.assert_not_awaited()


def test_set_email_redirects(
    client: TestClient, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.post("/settings/email", data=EMAIL_FORM)

    assert response.status_code == 303
    assert response.headers["location"] == "/settings/account#recovery"
    recovery_service.request_email_change.assert_awaited_once_with(
        actor=logged_in, email=TYPED_EMAIL, note=" work ", password="mai waifu"
    )


def test_set_email_htmx(
    client: TestClient, invite_service: MagicMock, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.post("/settings/email", data=EMAIL_FORM, headers=HTMX)

    assert response.status_code == 200
    assert response.text.startswith('<section class="settings-section" id="recovery"')
    assert EMAIL_CONFIRM_SENT in response.text
    # the form is cleared after a send
    assert 'value="work"' not in response.text
    _assert_no_secrets(response.text)
    invite_service.overview.assert_not_awaited()


@pytest.mark.parametrize("headers", [{}, HTMX], ids=["page", "htmx"])
def test_set_email_invalid(
    client: TestClient, recovery_service: MagicMock, logged_in: Viewer, headers: dict[str, str]
) -> None:
    recovery_service.request_email_change.side_effect = EmailChangeInvalid(
        {"email": INVALID_EMAIL, "password": "Wrong password."}
    )

    response = client.post("/settings/email", data=EMAIL_FORM, headers=headers)

    assert response.status_code == 422
    text = response.text
    assert INVALID_EMAIL in text
    assert 'aria-invalid="true" aria-describedby="email-error"' in text
    assert 'id="email-password-error">Wrong password.' in text
    assert 'name="email_note" type="text"\n        value="work"' in text
    _assert_no_secrets(text)
    email_input = text[text.index('id="email"') :]
    assert "value=" not in email_input[: email_input.index(">")]


def test_set_email_rate_limited(
    client: TestClient, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    recovery_service.request_email_change.side_effect = RateLimited(timedelta(minutes=20))

    response = client.post("/settings/email", data=EMAIL_FORM)

    assert response.status_code == 429
    assert response.headers["retry-after"] == "1200"
    assert "Too many attempts. Try again in 20 minutes." in response.text
    _assert_no_secrets(response.text)


def test_set_email_mail_failed(
    client: TestClient, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    recovery_service.request_email_change.side_effect = MailFailed()

    response = client.post("/settings/email", data=EMAIL_FORM, headers=HTMX)

    assert response.status_code == 503
    assert response.text.startswith('<section class="settings-section" id="recovery"')
    assert EMAIL_SEND_FAILED.replace("'", "&#39;") in response.text
    _assert_no_secrets(response.text)


def test_remove_email_redirects(
    client: TestClient, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.post("/settings/email/remove", data={"password": "mai waifu"})

    assert response.status_code == 303
    assert response.headers["location"] == "/settings/account#recovery"
    recovery_service.remove_email.assert_awaited_once_with(
        actor=logged_in, password="mai waifu", origin=ORIGIN
    )


def test_remove_email_htmx(
    client: TestClient, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.post("/settings/email/remove", data={"password": "x"}, headers=HTMX)

    assert response.status_code == 200
    assert response.text.startswith('<section class="settings-section" id="recovery"')
    assert EMAIL_REMOVED in response.text


def test_remove_email_wrong_password(
    client: TestClient, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    recovery_service.email_status.return_value = EmailStatus(is_set=True, note=None, pending=False)
    recovery_service.remove_email.side_effect = EmailChangeInvalid({"password": "Wrong password."})

    response = client.post("/settings/email/remove", data={"password": "mai waifu"})

    assert response.status_code == 422
    assert 'id="remove-password-error">Wrong password.' in response.text
    assert 'id="email-password-error"' not in response.text
    _assert_no_secrets(response.text)


def test_remove_email_rate_limited(
    client: TestClient, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    recovery_service.email_status.return_value = EmailStatus(is_set=True, note=None, pending=False)
    recovery_service.remove_email.side_effect = RateLimited(timedelta(minutes=1))

    response = client.post("/settings/email/remove", data={"password": "mai waifu"}, headers=HTMX)

    assert response.status_code == 429
    assert response.headers["retry-after"] == "60"
    assert "Too many attempts. Try again in 1 minute." in response.text
    _assert_no_secrets(response.text)


@pytest.mark.parametrize("path", ["/settings/email", "/settings/email/remove"])
def test_email_forms_htmx_logged_out(
    client: TestClient, recovery_service: MagicMock, path: str
) -> None:
    response = client.post(path, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/login"


def test_email_confirm_form(client: TestClient, recovery_service: MagicMock) -> None:
    response = client.get("/settings/email/confirm/confirm-token")

    assert response.status_code == 200
    assert '<h1 class="heading-main">Confirm recovery email</h1>' in response.text
    assert '<form method="post">' in response.text
    recovery_service.email_confirmation_live.assert_awaited_once_with("confirm-token")
    recovery_service.confirm_email.assert_not_awaited()


def test_email_confirm_form_expired(client: TestClient, recovery_service: MagicMock) -> None:
    recovery_service.email_confirmation_live.return_value = False

    response = client.get("/settings/email/confirm/confirm-token")

    assert response.status_code == 410
    assert "This link has expired or was already used." in response.text
    assert '<a href="/settings/account">Go to account settings</a>' in response.text


def test_confirm_email(client: TestClient, recovery_service: MagicMock) -> None:
    response = client.post("/settings/email/confirm/confirm-token")

    assert response.status_code == 303
    assert response.headers["location"] == "/settings/account#recovery"
    recovery_service.confirm_email.assert_awaited_once_with(token="confirm-token", origin=ORIGIN)


def test_confirm_email_expired(client: TestClient, recovery_service: MagicMock) -> None:
    recovery_service.confirm_email.return_value = False

    response = client.post("/settings/email/confirm/confirm-token")

    assert response.status_code == 410
    assert "This link has expired or was already used." in response.text


DELETE_FORM = {
    "password": "mai waifu",
    "username": "MyUser",
    "content": "keep",
    "messages": "delete",
}


def test_settings_links_delete_account(client: TestClient, logged_in: Viewer) -> None:
    assert 'href="/settings/delete-account"' in client.get("/settings/account").text


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_delete_account_requires_login(
    client: TestClient, user_service: MagicMock, method: str
) -> None:
    response = client.request(method, "/settings/delete-account")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    user_service.delete.assert_not_awaited()


def test_delete_account_form(client: TestClient, logged_in: Viewer) -> None:
    response = client.get("/settings/delete-account")

    assert response.status_code == 200
    text = response.text
    assert '<h1 class="heading-main">Delete account</h1>' in text
    assert "Your username can never be registered again." in text
    assert 'method="post" action="/settings/delete-account"' in text
    assert "hx-post" not in text
    assert 'name="content" type="radio" value="delete" required>' in text
    assert 'name="content" type="radio" value="keep"\n' in text
    assert "You will never be able to delete them." in text
    assert '<legend class="form-label">Your messages</legend>' in text
    assert 'name="messages" type="radio" value="delete" required>' in text
    assert 'name="messages" type="radio" value="keep">' in text
    assert "Keep them, shown as from [deleted]." in text
    assert "Delete my account" in text


def test_delete_account(
    client: TestClient, auth: MagicMock, user_service: MagicMock, logged_in: Viewer
) -> None:
    # TestClient talks plain HTTP, which a Secure cookie is never sent over
    settings = Settings(database_url="", redis_url="", environment="local")
    app.dependency_overrides[get_settings] = lambda: settings

    response = client.post("/settings/delete-account", data=DELETE_FORM)

    assert response.status_code == 303
    assert response.headers["location"] == "/account-deleted"
    user_service.delete.assert_awaited_once_with(
        actor=logged_in,
        password="mai waifu",
        username="MyUser",
        delete_content=False,
        delete_messages=True,
        origin=ORIGIN,
    )
    auth.log_out.assert_awaited_once_with("token", ORIGIN)
    assert 'session=""' in response.headers["set-cookie"]
    assert "max-age=0" in response.headers["set-cookie"].lower()
    assert response.headers["clear-site-data"] == '"cache"'


@pytest.mark.parametrize(
    ("fields", "delete_content"),
    [
        ({}, None),
        ({"content": "delete"}, True),
        ({"content": "keep"}, False),
        ({"content": "other"}, None),
    ],
)
def test_delete_account_content_choice(
    client: TestClient,
    user_service: MagicMock,
    logged_in: Viewer,
    fields: dict[str, str],
    delete_content: bool | None,
) -> None:
    client.post("/settings/delete-account", data={"password": "x", "username": "MyUser"} | fields)

    assert user_service.delete.await_args is not None
    assert user_service.delete.await_args.kwargs["delete_content"] is delete_content


@pytest.mark.parametrize(
    ("fields", "delete_messages"),
    [
        ({}, None),
        ({"messages": "delete"}, True),
        ({"messages": "keep"}, False),
        ({"messages": "other"}, None),
    ],
)
def test_delete_account_messages_choice(
    client: TestClient,
    user_service: MagicMock,
    logged_in: Viewer,
    fields: dict[str, str],
    delete_messages: bool | None,
) -> None:
    client.post("/settings/delete-account", data={"password": "x", "username": "MyUser"} | fields)

    assert user_service.delete.await_args is not None
    assert user_service.delete.await_args.kwargs["delete_messages"] is delete_messages


def test_delete_account_invalid(
    client: TestClient, auth: MagicMock, user_service: MagicMock, logged_in: Viewer
) -> None:
    user_service.delete.side_effect = UserDeletionInvalid(
        {"username": WRONG_USERNAME, "content": NO_CONTENT_CHOICE}
    )

    response = client.post(
        "/settings/delete-account",
        data={"password": "mai waifu", "username": " Wrong ", "content": "delete"},
    )

    assert response.status_code == 422
    text = response.text
    assert "That isn&#39;t your username." in text
    assert "Choose what happens to your posts and comments." in text
    assert 'aria-describedby="content-error"' in text
    assert 'value="Wrong"' in text
    assert 'name="content" type="radio" value="delete" required checked>' in text
    assert 'name="content" type="radio" value="keep"\n' in text
    # the password is never echoed back
    assert "mai waifu" not in text
    password_input = text[text.index('id="password"') :]
    assert "value=" not in password_input[: password_input.index(">")]
    auth.log_out.assert_not_awaited()
    assert "set-cookie" not in response.headers


def test_delete_account_messages_choice_missing(
    client: TestClient, user_service: MagicMock, logged_in: Viewer
) -> None:
    user_service.delete.side_effect = UserDeletionInvalid({"messages": NO_MESSAGES_CHOICE})

    response = client.post(
        "/settings/delete-account",
        data={"password": "mai waifu", "username": "MyUser", "content": "keep"},
    )

    assert response.status_code == 422
    text = response.text
    assert "Choose what happens to your messages." in text
    assert 'aria-describedby="messages-error"' in text
    assert "content-error" not in text
    # the content choice made is kept
    assert 'name="content" type="radio" value="keep" checked\n' in text
    assert 'name="messages" type="radio" value="delete" required>' in text
    assert 'name="messages" type="radio" value="keep">' in text


def test_delete_account_rate_limited(
    client: TestClient, user_service: MagicMock, logged_in: Viewer
) -> None:
    user_service.delete.side_effect = RateLimited(timedelta(minutes=20))

    response = client.post("/settings/delete-account", data=DELETE_FORM)

    assert response.status_code == 429
    assert response.headers["retry-after"] == "1200"
    assert "Too many attempts. Try again in 20 minutes." in response.text
    assert "mai waifu" not in response.text


def test_account_deleted_page(client: TestClient) -> None:
    response = client.get("/account-deleted")

    assert response.status_code == 200
    assert '<h1 class="heading-main">Account deleted</h1>' in response.text
    assert "Your account has been deleted." in response.text


CURRENT_PASSWORD = "mai old waifu"
NEW_PASSWORD = "mai new waifu"
CONFIRM_PASSWORD = "mai other waifu"
PASSWORD_FORM = {
    "current_password": CURRENT_PASSWORD,
    "password": NEW_PASSWORD,
    "password_confirm": CONFIRM_PASSWORD,
}
CHECKBOX = 'id="password-end_other_sessions" name="end_other_sessions" type="checkbox" value="1"'


def test_settings_display_section(client: TestClient, logged_in: Viewer) -> None:
    text = client.get("/settings/display").text

    section = text[text.index('<section class="settings-section" id="display">') :]
    section = section[: section.index("</section>")]
    assert "<h2>Display</h2>" in section
    assert '<form class="theme-control" method="post" action="/preferences/theme">' in section
    assert '<input type="hidden" name="next" value="/settings/display#display">' in section
    assert '<option value="default" selected>Default (account: System)</option>' in section
    assert '<select name="theme">' in section
    assert 'name="action" value="device">Save</button>' in section
    assert 'name="action" value="account">Set as account default</button>' in section
    assert (
        '<form class="page-width-control" method="post" action="/preferences/page-width">'
        in section
    )
    assert '<select name="page_width">' in section
    assert '<option value="default" selected>Default (account: Narrow)</option>' in section
    assert section.count('name="action" value="device">Save</button>') == 2
    assert section.count('name="action" value="account">Set as account default</button>') == 2
    assert "Save applies to this device only. Default follows the account setting." in section
    assert 'href="/ignored"' not in section


ACCOUNT_PREFERENCES_FORM = (
    '<form class="account-preferences" method="post" action="/preferences/account">'
)


def test_settings_account_preferences_collapse_old_comments_checked(
    client: TestClient, logged_in: Viewer
) -> None:
    text = client.get("/settings/display").text

    section = text[text.index('<section class="settings-section" id="display">') :]
    section = section[: section.index("</section>")]
    form = section[section.index(ACCOUNT_PREFERENCES_FORM) :]
    form = form[: form.index("</form>")]
    assert '<input type="hidden" name="next" value="/settings/display#display">' in form
    assert (
        '<input type="hidden" name="collapse_old_comments" value="off">\n'
        '      <input id="collapse_old_comments" name="collapse_old_comments" type="checkbox"'
        ' value="on" checked>'
    ) in form
    assert (
        '<label for="collapse_old_comments">Collapse comments older than your last visit</label>'
        in form
    )
    assert '<button class="btn" type="submit">Save</button>' in form


def test_settings_account_preferences_collapse_old_comments_unchecked(
    client: TestClient, auth: MagicMock
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=7,
        username="MyUser",
        is_admin=False,
        grants=frozenset(),
        ban=None,
        preferences=Preferences(collapse_old_comments=False),
    )

    text = client.get("/settings/display").text

    assert (
        '<input id="collapse_old_comments" name="collapse_old_comments" type="checkbox" value="on">'
    ) in text


def test_settings_page_has_password_section(client: TestClient, logged_in: Viewer) -> None:
    response = client.get("/settings/account")

    text = response.text
    assert '<section class="settings-section" id="password">' in text
    assert 'id="current_password" name="current_password"' in text
    assert 'id="new-password" name="password"' in text
    assert 'id="new-password_confirm" name="password_confirm"' in text
    assert 'minlength="8"' in text
    assert CHECKBOX + "\n" in text
    assert text.index('id="password"') < text.index('id="recovery"')


def test_change_password_requires_login(client: TestClient, auth: MagicMock) -> None:
    response = client.post("/settings/password", data=PASSWORD_FORM)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    auth.change_password.assert_not_awaited()


def test_change_password_htmx_logged_out(client: TestClient, auth: MagicMock) -> None:
    response = client.post("/settings/password", data=PASSWORD_FORM, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/login"
    auth.change_password.assert_not_awaited()


def test_change_password_redirect_sets_cookie(
    client: TestClient, auth: MagicMock, logged_in: Viewer
) -> None:
    # TestClient talks plain HTTP, which a Secure cookie is never sent over
    settings = Settings(database_url="", redis_url="", environment="local")
    app.dependency_overrides[get_settings] = lambda: settings
    auth.change_password.return_value = "new-session"

    response = client.post("/settings/password", data=PASSWORD_FORM)

    assert response.status_code == 303
    assert response.headers["location"] == "/settings/account#password"
    assert "session=new-session" in response.headers["set-cookie"]
    auth.change_password.assert_awaited_once_with(
        actor=logged_in,
        current_password=CURRENT_PASSWORD,
        password=NEW_PASSWORD,
        password_confirm=CONFIRM_PASSWORD,
        end_other_sessions=False,
        old_token="token",
        origin=ORIGIN,
    )


def test_change_password_htmx_sets_cookie(
    client: TestClient,
    auth: MagicMock,
    invite_service: MagicMock,
    recovery_service: MagicMock,
    logged_in: Viewer,
) -> None:
    auth.change_password.return_value = "new-session"

    response = client.post("/settings/password", data=PASSWORD_FORM, headers=HTMX)

    assert response.status_code == 200
    assert response.text.startswith('<section class="settings-section" id="password"')
    assert f'<p role="status">{PASSWORD_CHANGED}</p>' in response.text
    assert "session=new-session" in response.headers["set-cookie"]
    invite_service.overview.assert_not_awaited()
    recovery_service.email_status.assert_not_awaited()


def test_change_password_checked(client: TestClient, auth: MagicMock, logged_in: Viewer) -> None:
    auth.change_password.return_value = "new-session"

    response = client.post(
        "/settings/password", data=PASSWORD_FORM | {"end_other_sessions": "1"}, headers=HTMX
    )

    assert auth.change_password.call_args.kwargs["end_other_sessions"] is True
    assert PASSWORD_CHANGED_OTHERS_ENDED in response.text
    assert CHECKBOX + "\n" in response.text


def test_change_password_invalid_without_htmx_keeps_user_menu(
    client: TestClient, auth: MagicMock, logged_in: Viewer
) -> None:
    auth.change_password.side_effect = PasswordChangeInvalid(
        {"current_password": "Wrong password."}
    )

    response = client.post("/settings/password", data=PASSWORD_FORM)

    assert response.status_code == 422
    assert '<h1 class="heading-main">Account</h1>' in response.text
    assert '<a href="/settings/account" aria-current="page">Account</a>' in response.text


def test_change_password_invalid(client: TestClient, auth: MagicMock, logged_in: Viewer) -> None:
    auth.change_password.side_effect = PasswordChangeInvalid(
        {"current_password": "Wrong password.", "password_confirm": "Passwords don't match."}
    )

    response = client.post(
        "/settings/password", data=PASSWORD_FORM | {"end_other_sessions": "1"}, headers=HTMX
    )

    assert response.status_code == 422
    assert response.text.startswith('<section class="settings-section" id="password"')
    assert "Wrong password." in response.text
    assert "Passwords don&#39;t match." in response.text
    assert CHECKBOX + " checked" in response.text
    for typed in (CURRENT_PASSWORD, NEW_PASSWORD, CONFIRM_PASSWORD):
        assert typed not in response.text
    assert "set-cookie" not in response.headers


def test_change_password_rate_limited(
    client: TestClient, auth: MagicMock, logged_in: Viewer
) -> None:
    auth.change_password.side_effect = RateLimited(timedelta(minutes=5))

    response = client.post("/settings/password", data=PASSWORD_FORM, headers=HTMX)

    assert response.status_code == 429
    assert response.headers["retry-after"] == "300"
    assert "Too many attempts. Try again in 5 minutes." in response.text
    assert CHECKBOX + "\n" in response.text


def _header(html: str) -> str:
    start = html.index('<header id="site-header">')
    return html[start : html.index("</header>", start)]


@pytest.mark.parametrize("path", ["/settings/display", "/settings/account", "/invites"])
def test_settings_header_context_user_page(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer, path: str
) -> None:
    header = _header(client.get(path).text)

    assert f'<div class="site-header-context"><a href="/user/{logged_in.username}">' in header


def test_settings_index_removed(client: TestClient, logged_in: Viewer) -> None:
    assert client.get("/settings").status_code == 404


@pytest.mark.parametrize("path", ["/settings/invites", "/settings/invites/revoke"])
def test_old_invite_posts_removed(client: TestClient, logged_in: Viewer, path: str) -> None:
    assert client.post(path).status_code in (404, 405)


def test_display_page_sections(
    client: TestClient, invite_service: MagicMock, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.get("/settings/display")

    assert response.status_code == 200
    assert "<title>Display" in response.text
    assert '<h1 class="heading-main">Display</h1>' in response.text
    assert 'id="display"' in response.text
    assert 'id="password"' not in response.text
    assert 'id="invites"' not in response.text
    invite_service.overview.assert_not_awaited()
    recovery_service.email_status.assert_not_awaited()


def test_account_page_sections(
    client: TestClient, invite_service: MagicMock, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.get("/settings/account")

    text = response.text
    assert response.status_code == 200
    assert "<title>Account" in text
    assert '<h1 class="heading-main">Account</h1>' in text
    assert (
        text.index('id="password"')
        < text.index('id="recovery"')
        < text.index('id="delete-account"')
    )
    assert 'id="display"' not in text
    assert 'id="invites"' not in text
    invite_service.overview.assert_not_awaited()
    recovery_service.email_status.assert_awaited_once_with(logged_in)


def test_invites_page(
    client: TestClient, invite_service: MagicMock, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    text = client.get("/invites").text

    assert "<title>Invites" in text
    assert 'id="invites"' in text
    assert 'action="/invites"' in text
    assert 'action="/invites/revoke"' in text
    assert 'id="display"' not in text
    assert 'id="password"' not in text
    recovery_service.email_status.assert_not_awaited()
