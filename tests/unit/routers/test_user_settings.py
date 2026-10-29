from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, create_autospec

import pytest
from fastapi.testclient import TestClient

from endless_moe.deps import get_auth, get_inviting
from endless_moe.main import app
from endless_moe.models import InviteCode, User
from endless_moe.routers.user_settings import NO_INVITES_LEFT
from endless_moe.services.auth import AuthService
from endless_moe.services.inviting import InviteOverview, InvitingService, NoInvitesLeft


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
def inviting() -> MagicMock:
    mock: MagicMock = create_autospec(InvitingService, instance=True)
    # an instance attribute set in __init__, which autospec doesn't see
    mock.expiry = timedelta(days=10)
    mock.overview.return_value = InviteOverview([_code()], 2)
    return mock


@pytest.fixture
def client(auth: MagicMock, inviting: MagicMock) -> Iterator[TestClient]:
    app.dependency_overrides[get_auth] = lambda: auth
    app.dependency_overrides[get_inviting] = lambda: inviting
    yield TestClient(app, follow_redirects=False)
    app.dependency_overrides.clear()


@pytest.fixture
def logged_in(client: TestClient, auth: MagicMock) -> User:
    user = User(id=7, username="MyUser")
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/settings"), ("POST", "/settings/invites"), ("POST", "/settings/invites/revoke")],
)
def test_user_settings_requires_login(
    client: TestClient, inviting: MagicMock, method: str, path: str
) -> None:
    response = client.request(method, path)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    inviting.overview.assert_not_awaited()
    inviting.generate.assert_not_awaited()
    inviting.revoke.assert_not_awaited()


def test_user_settings_lists_codes(
    client: TestClient, inviting: MagicMock, logged_in: User
) -> None:
    response = client.get("/settings")

    assert response.status_code == 200
    assert '<h1 class="heading-main">Settings</h1>' in response.text
    assert '<section id="invites">' in response.text
    assert "<h2>Invites</h2>" in response.text
    assert '<code class="invite-code">ABCDE-FGHJK-MNPQR</code>' in response.text
    assert 'datetime="2026-10-30T12:00:00+00:00"' in response.text
    assert 'name="code" value="ABCDEFGHJKMNPQR"' in response.text
    assert "You can generate 2 more invite codes." in response.text
    assert "Generate invite code" in response.text
    inviting.overview.assert_awaited_once_with(logged_in)


def test_user_settings_singular(client: TestClient, inviting: MagicMock, logged_in: User) -> None:
    inviting.overview.return_value = InviteOverview([], 1)

    assert "You can generate 1 more invite code." in client.get("/settings").text


def test_user_settings_none_left(client: TestClient, inviting: MagicMock, logged_in: User) -> None:
    inviting.overview.return_value = InviteOverview([], 0)

    text = client.get("/settings").text

    assert "You have no invites to give out." in text
    assert 'class="invite-list"' not in text
    assert 'action="/settings/invites"' not in text


def test_user_settings_admin(client: TestClient, inviting: MagicMock, logged_in: User) -> None:
    inviting.overview.return_value = InviteOverview([], None)

    text = client.get("/settings").text

    assert "You can generate unlimited invite codes." in text
    assert 'action="/settings/invites"' in text


def test_generate_redirects(client: TestClient, inviting: MagicMock, logged_in: User) -> None:
    response = client.post("/settings/invites")

    assert response.status_code == 303
    assert response.headers["location"] == "/settings#invites"
    inviting.generate.assert_awaited_once_with(logged_in)


def test_generate_none_left(client: TestClient, inviting: MagicMock, logged_in: User) -> None:
    inviting.generate.side_effect = NoInvitesLeft

    response = client.post("/settings/invites")

    assert response.status_code == 422
    assert NO_INVITES_LEFT in response.text
    assert '<code class="invite-code">ABCDE-FGHJK-MNPQR</code>' in response.text


def test_revoke_redirects(client: TestClient, inviting: MagicMock, logged_in: User) -> None:
    response = client.post("/settings/invites/revoke", data={"code": "ABCDE-FGHJK-MNPQR"})

    assert response.status_code == 303
    assert response.headers["location"] == "/settings#invites"
    inviting.revoke.assert_awaited_once_with(logged_in, "ABCDEFGHJKMNPQR")


def test_revoke_normalizes(client: TestClient, inviting: MagicMock, logged_in: User) -> None:
    client.post("/settings/invites/revoke", data={"code": " abcde-fghjk-mnpqr "})

    inviting.revoke.assert_awaited_once_with(logged_in, "ABCDEFGHJKMNPQR")


@pytest.mark.parametrize("data", [{}, {"code": "nope"}], ids=["missing", "malformed"])
def test_revoke_malformed_skips_service(
    client: TestClient, inviting: MagicMock, logged_in: User, data: dict[str, str]
) -> None:
    response = client.post("/settings/invites/revoke", data=data)

    assert response.status_code == 303
    assert response.headers["location"] == "/settings#invites"
    inviting.revoke.assert_not_awaited()


HTMX = {"HX-Request": "true"}


def test_generate_htmx_returns_section(
    client: TestClient, inviting: MagicMock, logged_in: User
) -> None:
    response = client.post("/settings/invites", headers=HTMX)

    assert response.status_code == 200
    assert response.text.startswith('<section id="invites"')
    assert "<html" not in response.text
    assert "ABCDE-FGHJK-MNPQR" in response.text
    assert 'hx-post="/settings/invites" hx-target="#invites"' in response.text
    assert [name for name, _, _ in inviting.mock_calls] == ["generate", "overview"]
    inviting.generate.assert_awaited_once_with(logged_in)


def test_generate_htmx_no_invites_left(
    client: TestClient, inviting: MagicMock, logged_in: User
) -> None:
    inviting.generate.side_effect = NoInvitesLeft()

    response = client.post("/settings/invites", headers=HTMX)

    assert response.status_code == 422
    assert response.text.startswith('<section id="invites"')
    assert NO_INVITES_LEFT in response.text


def test_revoke_htmx_returns_section(
    client: TestClient, inviting: MagicMock, logged_in: User
) -> None:
    response = client.post(
        "/settings/invites/revoke", data={"code": "abcde-fghjk-mnpqr"}, headers=HTMX
    )

    assert response.status_code == 200
    assert response.text.startswith('<section id="invites"')
    inviting.revoke.assert_awaited_once_with(logged_in, "ABCDEFGHJKMNPQR")


def test_revoke_htmx_malformed_code(
    client: TestClient, inviting: MagicMock, logged_in: User
) -> None:
    response = client.post("/settings/invites/revoke", data={"code": "nope"}, headers=HTMX)

    assert response.status_code == 200
    assert response.text.startswith('<section id="invites"')
    inviting.revoke.assert_not_awaited()


@pytest.mark.parametrize("path", ["/settings/invites", "/settings/invites/revoke"])
def test_invites_htmx_logged_out(client: TestClient, inviting: MagicMock, path: str) -> None:
    response = client.post(path, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/login"
    assert "location" not in response.headers
    inviting.generate.assert_not_awaited()
    inviting.revoke.assert_not_awaited()
