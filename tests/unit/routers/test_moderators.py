from collections.abc import Iterator
from unittest.mock import MagicMock, create_autospec

import pytest
from fastapi.testclient import TestClient

from endless_moe.deps import get_grant_service
from endless_moe.main import app
from endless_moe.models import User
from endless_moe.models.viewer import Viewer, ViewerBan
from endless_moe.services.grants import GrantService, RosterEntry

COPY = 'For moderation questions, <a href="/messages/mods">message the moderators</a>.'
ROOT = RosterEntry(User(id=1, username="root", is_admin=True), "Admin", [], False)
BOB = RosterEntry(User(id=2, username="bob", is_admin=False), "Moderator", ["Everything"], False)


@pytest.fixture
def grant_service(client: TestClient) -> Iterator[MagicMock]:
    mock: MagicMock = create_autospec(GrantService, instance=True)
    mock.roster.return_value = [ROOT, BOB]
    app.dependency_overrides[get_grant_service] = lambda: mock
    yield mock


def _admin(client: TestClient, auth: MagicMock) -> Viewer:
    user = Viewer(id=1, username="root", is_admin=True, grants=frozenset(), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def test_moderators_logged_out_redirects(client: TestClient, grant_service: MagicMock) -> None:
    response = client.get("/moderators")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    grant_service.roster.assert_not_awaited()


def test_moderators_lists_entries(
    client: TestClient, grant_service: MagicMock, logged_in: Viewer
) -> None:
    text = client.get("/moderators").text

    grant_service.roster.assert_awaited_once_with(logged_in)
    assert COPY in text
    assert '<a href="/user/bob">bob</a>' in text
    assert "<td>Moderator</td>" in text
    assert "<td>Everything</td>" in text
    assert "<td>Admin</td>" in text
    assert "ban-marker" not in text


def test_moderators_admin_sees_edit_links(
    client: TestClient, grant_service: MagicMock, auth: MagicMock
) -> None:
    _admin(client, auth)

    text = client.get("/moderators").text

    assert 'href="/user/bob#admin-tools"' in text
    assert 'href="/user/root#admin-tools"' not in text


def test_moderators_non_admin_no_edit_links(
    client: TestClient, grant_service: MagicMock, logged_in: Viewer
) -> None:
    assert "#admin-tools" not in client.get("/moderators").text


def test_moderators_banned_marker(
    client: TestClient, grant_service: MagicMock, auth: MagicMock
) -> None:
    _admin(client, auth)
    grant_service.roster.return_value = [
        RosterEntry(User(id=2, username="bob", is_admin=False), "Moderator", ["Everything"], True)
    ]

    text = client.get("/moderators").text

    assert '<a href="/user/bob">bob</a> <span class="ban-marker">banned</span>' in text


def test_moderators_empty(client: TestClient, grant_service: MagicMock, logged_in: Viewer) -> None:
    grant_service.roster.return_value = []

    text = client.get("/moderators").text

    assert COPY in text
    assert "No moderators yet." in text
    assert "<table" not in text


TABS = '<nav class="tabs" aria-label="Moderation">'


def _log_in(client: TestClient, auth: MagicMock, *grants: str, banned: bool = False) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=7,
        username="MyUser",
        is_admin=False,
        grants=frozenset(grants),
        ban=ViewerBan(id=1, expires_at=None) if banned else None,
    )


def test_mod_logged_out_redirects(client: TestClient) -> None:
    response = client.get("/mod")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


@pytest.mark.parametrize(
    ("grants", "location"),
    [(("all",), "/mod/log"), (("modmail",), "/mod/mail"), (("post.edit_tags",), "/mod/log")],
)
def test_mod_redirects_to_first_tab(
    client: TestClient, auth: MagicMock, grants: tuple[str, ...], location: str
) -> None:
    _log_in(client, auth, *grants)

    response = client.get("/mod")

    assert response.status_code == 303
    assert response.headers["location"] == location


def test_mod_redirect_admin(client: TestClient, auth: MagicMock) -> None:
    _admin(client, auth)

    assert client.get("/mod").headers["location"] == "/mod/log"


@pytest.mark.parametrize(("grants", "banned"), [((), False), (("all",), True)])
def test_mod_forbidden_without_section(
    client: TestClient, auth: MagicMock, grants: tuple[str, ...], banned: bool
) -> None:
    _log_in(client, auth, *grants, banned=banned)

    assert client.get("/mod").status_code == 403


def test_moderators_holder_sees_tabs(
    client: TestClient, auth: MagicMock, grant_service: MagicMock
) -> None:
    _log_in(client, auth, "modmail")

    text = client.get("/moderators").text

    assert TABS in text
    assert '<a href="/moderators" aria-current="page">Moderators</a>' in text
    assert '<h1 class="heading-main">Moderation</h1>' in text
    assert COPY in text


def test_moderators_plain_for_regular_user(
    client: TestClient, grant_service: MagicMock, logged_in: Viewer
) -> None:
    text = client.get("/moderators").text

    assert TABS not in text
    assert '<h1 class="heading-main">Moderators</h1>' in text
    assert COPY in text


def test_moderators_banned_viewer_plain(
    client: TestClient, auth: MagicMock, grant_service: MagicMock
) -> None:
    _log_in(client, auth, "all", banned=True)

    response = client.get("/moderators")

    assert response.status_code == 200
    assert TABS not in response.text
