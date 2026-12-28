from collections.abc import Callable
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.grants import RosterEntry
from tests.unit.builders import make_user, make_viewer

COPY = 'For moderation questions, <a href="/messages/mods">message the moderators</a>.'
TABS = '<nav class="tabs" aria-label="Moderation">'

MEMBER = make_viewer()
ADMIN = make_viewer(is_admin=True)
MODMAIL_HOLDER = make_viewer(Grant.MODMAIL)
TAG_EDITOR = make_viewer(Grant.EDIT_TAGS)
ALL_HOLDER = make_viewer(Grant.ALL)
BANNED_HOLDER = make_viewer(Grant.ALL, banned=True)


@pytest.fixture
def grant_service(grant_service: MagicMock) -> MagicMock:
    root = make_user(id=1, username="root", is_admin=True)
    bob = make_user(id=2, username="bob")
    grant_service.roster.return_value = [
        RosterEntry(root, "Admin", [], False),
        RosterEntry(bob, "Moderator", ["Everything"], False),
    ]
    return grant_service


def test_moderators_logged_out(client: TestClient, grant_service: MagicMock) -> None:
    response = client.get("/moderators")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    grant_service.roster.assert_not_awaited()


def test_moderators_member(client: TestClient, grant_service: MagicMock, logged_in: Viewer) -> None:
    text = client.get("/moderators").text

    grant_service.roster.assert_awaited_once_with(logged_in)
    assert '<h1 class="heading-main">Moderators</h1>' in text
    assert TABS not in text
    assert COPY in text
    assert '<a href="/user/bob">bob</a>' in text
    assert "<td>Moderator</td>" in text
    assert "<td>Everything</td>" in text
    assert "<td>Admin</td>" in text
    assert "ban-marker" not in text
    assert "#admin-tools" not in text


def test_moderators_admin_sees_edit_links(
    client: TestClient, grant_service: MagicMock, admin: Viewer
) -> None:
    text = client.get("/moderators").text

    assert 'href="/user/bob#admin-tools"' in text
    assert 'href="/user/root#admin-tools"' not in text


def test_moderators_banned_marker(
    client: TestClient, grant_service: MagicMock, admin: Viewer
) -> None:
    bob = make_user(id=2, username="bob")
    grant_service.roster.return_value = [RosterEntry(bob, "Moderator", ["Everything"], True)]

    text = client.get("/moderators").text

    assert '<a href="/user/bob">bob</a> <span class="ban-marker">banned</span>' in text


def test_moderators_empty(client: TestClient, grant_service: MagicMock, logged_in: Viewer) -> None:
    grant_service.roster.return_value = []

    text = client.get("/moderators").text

    assert COPY in text
    assert "No moderators yet." in text
    assert "<table" not in text


def test_moderators_holder_sees_tabs(
    client: TestClient, log_in: Callable[[Viewer], Viewer], grant_service: MagicMock
) -> None:
    log_in(MODMAIL_HOLDER)

    text = client.get("/moderators").text

    assert TABS in text
    assert '<a href="/moderators" aria-current="page">Moderators</a>' in text
    assert '<h1 class="heading-main">Moderation</h1>' in text
    assert COPY in text


def test_moderators_banned_viewer_plain(
    client: TestClient, log_in: Callable[[Viewer], Viewer], grant_service: MagicMock
) -> None:
    log_in(BANNED_HOLDER)

    response = client.get("/moderators")

    assert response.status_code == 200
    assert TABS not in response.text


def test_mod_logged_out(client: TestClient) -> None:
    response = client.get("/mod")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


@pytest.mark.parametrize(
    ("viewer", "location"),
    [
        (ALL_HOLDER, "/mod/log"),
        (MODMAIL_HOLDER, "/mod/mail"),
        (TAG_EDITOR, "/mod/log"),
        (ADMIN, "/mod/log"),
    ],
    ids=["all", "modmail", "edit-tags", "admin"],
)
def test_mod_redirects_to_first_tab(
    client: TestClient, log_in: Callable[[Viewer], Viewer], viewer: Viewer, location: str
) -> None:
    log_in(viewer)

    response = client.get("/mod")

    assert response.status_code == 303
    assert response.headers["location"] == location


@pytest.mark.parametrize("viewer", [MEMBER, BANNED_HOLDER], ids=["member", "banned-holder"])
def test_mod_forbidden_without_section(
    client: TestClient, log_in: Callable[[Viewer], Viewer], viewer: Viewer
) -> None:
    log_in(viewer)

    assert client.get("/mod").status_code == 403
