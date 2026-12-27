from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.config import Settings, get_settings
from endless_moe.connectors.mail import MailFailed
from endless_moe.data.rate_limits import RateLimited
from endless_moe.deps import get_recovery_service, get_user_service
from endless_moe.errors import Banned
from endless_moe.main import app
from endless_moe.models import InviteCode
from endless_moe.models.viewer import Preferences, Viewer
from endless_moe.routers.user_settings import (
    EMAIL_CONFIRM_SENT,
    EMAIL_REMOVED,
    EMAIL_SEND_FAILED,
    NO_INVITES_LEFT,
    PASSWORD_CHANGED,
    PASSWORD_CHANGED_OTHERS_ENDED,
)
from endless_moe.services.auth import PasswordChangeInvalid
from endless_moe.services.invites import InviteOverview, NoInvitesLeft
from endless_moe.services.recovery import INVALID_EMAIL, EmailChangeInvalid, EmailStatus
from endless_moe.services.users import (
    NO_CONTENT_CHOICE,
    NO_MESSAGES_CHOICE,
    WRONG_USERNAME,
    UserDeletionInvalid,
)
from tests.unit.builders import make_viewer
from tests.unit.routers.pages import HTMX, ORIGIN, page_header, page_part

HEADER_CONTEXT = '<div class="site-header-context"><a href="/user/MyUser">'


@pytest.fixture
def invite_service(invite_service: MagicMock) -> MagicMock:
    # an instance attribute set in __init__, which autospec doesn't see
    invite_service.expiry = timedelta(days=10)
    code = InviteCode(
        id=1, code="ABCDEFGHJKMNPQR", created_at=datetime(2026, 10, 20, 12, tzinfo=UTC)
    )
    invite_service.overview.return_value = InviteOverview([code], 2)
    return invite_service


@pytest.fixture
def client(client: TestClient, user_service: MagicMock, recovery_service: MagicMock) -> TestClient:
    # TestClient talks plain HTTP, which a Secure cookie is never sent over
    settings = Settings(database_url="", redis_url="", environment="local")
    app.dependency_overrides[get_user_service] = lambda: user_service
    app.dependency_overrides[get_recovery_service] = lambda: recovery_service
    app.dependency_overrides[get_settings] = lambda: settings
    return client


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/settings/display"),
        ("GET", "/settings/account"),
        ("GET", "/settings/delete-account"),
        ("GET", "/invites"),
        ("POST", "/settings/email"),
        ("POST", "/settings/email/remove"),
        ("POST", "/settings/password"),
        ("POST", "/settings/delete-account"),
        ("POST", "/invites"),
        ("POST", "/invites/revoke"),
    ],
)
def test_requires_login(
    client: TestClient,
    auth: MagicMock,
    invite_service: MagicMock,
    recovery_service: MagicMock,
    user_service: MagicMock,
    method: str,
    path: str,
) -> None:
    response = client.request(method, path)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    auth.change_password.assert_not_awaited()
    invite_service.overview.assert_not_awaited()
    invite_service.generate.assert_not_awaited()
    invite_service.revoke.assert_not_awaited()
    recovery_service.request_email_change.assert_not_awaited()
    recovery_service.remove_email.assert_not_awaited()
    user_service.delete.assert_not_awaited()


def test_invites_page(
    client: TestClient, invite_service: MagicMock, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.get("/invites")

    assert response.status_code == 200
    text = response.text
    assert "<title>Invites" in text
    assert HEADER_CONTEXT in page_header(text)
    assert '<h1 class="heading-main">Invites</h1>' in text
    assert '<section class="settings-section" id="invites">' in text
    assert "<h2>Invites</h2>" in text
    assert '<code class="invite-code">ABCDE-FGHJK-MNPQR</code>' in text
    assert 'datetime="2026-10-30T12:00:00+00:00"' in text
    assert 'action="/invites/revoke"' in text
    assert 'name="code" value="ABCDEFGHJKMNPQR"' in text
    assert "You can generate 2 more invite codes." in text
    assert 'action="/invites"' in text
    assert "Generate invite code" in text
    assert 'id="display"' not in text
    assert 'id="password"' not in text
    invite_service.overview.assert_awaited_once_with(logged_in)
    recovery_service.email_status.assert_not_awaited()


@pytest.mark.parametrize(
    ("remaining", "message"),
    [
        (1, "You can generate 1 more invite code."),
        (None, "You can generate unlimited invite codes."),
    ],
    ids=["one", "unlimited"],
)
def test_invites_page_remaining(
    client: TestClient,
    invite_service: MagicMock,
    logged_in: Viewer,
    remaining: int | None,
    message: str,
) -> None:
    invite_service.overview.return_value = InviteOverview([], remaining)

    text = client.get("/invites").text

    assert message in text
    assert 'action="/invites"' in text


def test_invites_page_none_left(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer
) -> None:
    invite_service.overview.return_value = InviteOverview([], 0)

    text = client.get("/invites").text

    assert "You have no invites to give out." in text
    assert 'class="invite-list"' not in text
    assert 'action="/invites"' not in text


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


@pytest.mark.parametrize("headers", [{}, HTMX])
def test_generate_banned(
    client: TestClient, invite_service: MagicMock, banned: Viewer, headers: dict[str, str]
) -> None:
    invite_service.generate.side_effect = Banned

    response = client.post("/invites", headers=headers)

    assert response.status_code == 403
    assert '<h1 class="heading-main">Account banned</h1>' in response.text


def test_invites_page_banned(client: TestClient, banned: Viewer) -> None:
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


@pytest.mark.parametrize("code", ["ABCDE-FGHJK-MNPQR", " abcde-fghjk-mnpqr "])
def test_revoke(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer, code: str
) -> None:
    response = client.post("/invites/revoke", data={"code": code})

    assert response.status_code == 303
    assert response.headers["location"] == "/invites"
    invite_service.revoke.assert_awaited_once_with(logged_in, "ABCDEFGHJKMNPQR", ORIGIN)


@pytest.mark.parametrize("data", [{}, {"code": "nope"}], ids=["missing", "malformed"])
def test_revoke_malformed_skips_service(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer, data: dict[str, str]
) -> None:
    response = client.post("/invites/revoke", data=data)

    assert response.status_code == 303
    assert response.headers["location"] == "/invites"
    invite_service.revoke.assert_not_awaited()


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


@pytest.mark.parametrize(
    "path",
    [
        "/invites",
        "/invites/revoke",
        "/settings/email",
        "/settings/email/remove",
        "/settings/password",
    ],
)
def test_requires_login_htmx(
    client: TestClient,
    auth: MagicMock,
    invite_service: MagicMock,
    recovery_service: MagicMock,
    path: str,
) -> None:
    response = client.post(path, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/login"
    assert "location" not in response.headers
    auth.change_password.assert_not_awaited()
    invite_service.generate.assert_not_awaited()
    invite_service.revoke.assert_not_awaited()
    recovery_service.request_email_change.assert_not_awaited()
    recovery_service.remove_email.assert_not_awaited()


EMAIL_FORM = {"email": "Kaguya@Example.com", "email_note": " work ", "password": "mai waifu"}
TYPED_EMAIL = "Kaguya@Example.com"


def _assert_no_secrets(text: str) -> None:
    assert TYPED_EMAIL not in text
    assert TYPED_EMAIL.lower() not in text
    assert "mai waifu" not in text


def test_account_page(
    client: TestClient, invite_service: MagicMock, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.get("/settings/account")

    assert response.status_code == 200
    text = response.text
    assert "<title>Account" in text
    assert HEADER_CONTEXT in page_header(text)
    assert '<h1 class="heading-main">Account</h1>' in text
    assert (
        text.index('id="password"')
        < text.index('id="recovery"')
        < text.index('id="delete-account"')
    )
    assert 'id="display"' not in text
    assert 'id="invites"' not in text

    assert '<section class="settings-section" id="password">' in text
    assert 'id="current_password" name="current_password"' in text
    assert 'id="new-password" name="password"' in text
    assert 'id="new-password_confirm" name="password_confirm"' in text
    assert 'minlength="8"' in text
    assert CHECKBOX + "\n" in text

    assert '<section class="settings-section" id="recovery">' in text
    assert "<h2>Account recovery</h2>" in text
    assert "<p>Recovery email: not set</p>" in text
    assert "pending confirmation" not in text
    assert 'action="/settings/email"' in text
    assert 'hx-post="/settings/email" hx-target="#recovery"' in text
    assert 'action="/settings/email/remove"' not in text
    assert 'type="email"' in text
    assert "data-keep" in text

    assert 'href="/settings/delete-account"' in text
    invite_service.overview.assert_not_awaited()
    recovery_service.email_status.assert_awaited_once_with(logged_in)


def test_account_page_recovery_set(
    client: TestClient, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    recovery_service.email_status.return_value = EmailStatus(
        is_set=True, note="work <gmail>", pending=True
    )

    text = client.get("/settings/account").text

    assert "<p>Recovery email: set (work &lt;gmail&gt;)</p>" in text
    assert "pending confirmation" in text
    assert 'action="/settings/email/remove"' in text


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
    ("fields", "delete_content", "delete_messages"),
    [
        ({}, None, None),
        ({"content": "delete"}, True, None),
        ({"content": "keep"}, False, None),
        ({"content": "other"}, None, None),
        ({"messages": "delete"}, None, True),
        ({"messages": "keep"}, None, False),
        ({"messages": "other"}, None, None),
    ],
)
def test_delete_account_choices(
    client: TestClient,
    user_service: MagicMock,
    logged_in: Viewer,
    fields: dict[str, str],
    delete_content: bool | None,
    delete_messages: bool | None,
) -> None:
    client.post("/settings/delete-account", data={"password": "x", "username": "MyUser"} | fields)

    assert user_service.delete.await_args is not None
    assert user_service.delete.await_args.kwargs["delete_content"] is delete_content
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


def test_display_page(
    client: TestClient, invite_service: MagicMock, recovery_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.get("/settings/display")

    assert response.status_code == 200
    text = response.text
    assert "<title>Display" in text
    assert HEADER_CONTEXT in page_header(text)
    assert '<h1 class="heading-main">Display</h1>' in text
    assert 'id="password"' not in text
    assert 'id="invites"' not in text

    section = page_part(text, '<section class="settings-section" id="display">', "</section>")
    assert "<h2>Display</h2>" in section
    assert '<form class="theme-control" method="post" action="/preferences/theme">' in section
    assert '<input type="hidden" name="next" value="/settings/display#display">' in section
    assert '<option value="default" selected>Default (account: System)</option>' in section
    assert '<select name="theme">' in section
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

    form_start = '<form class="account-preferences" method="post" action="/preferences/account">'
    form = page_part(section, form_start, "</form>")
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

    invite_service.overview.assert_not_awaited()
    recovery_service.email_status.assert_not_awaited()


def test_display_page_collapse_old_comments_unchecked(
    client: TestClient, log_in: Callable[[Viewer], Viewer]
) -> None:
    log_in(make_viewer(preferences=Preferences(collapse_old_comments=False)))

    text = client.get("/settings/display").text

    assert (
        '<input id="collapse_old_comments" name="collapse_old_comments" type="checkbox" value="on">'
    ) in text


def test_change_password_redirect_sets_cookie(
    client: TestClient, auth: MagicMock, logged_in: Viewer
) -> None:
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


def test_settings_index_removed(client: TestClient, logged_in: Viewer) -> None:
    assert client.get("/settings").status_code == 404


@pytest.mark.parametrize("path", ["/settings/invites", "/settings/invites/revoke"])
def test_old_invite_posts_removed(client: TestClient, logged_in: Viewer, path: str) -> None:
    assert client.post(path).status_code in (404, 405)
