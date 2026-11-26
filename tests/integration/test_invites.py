import os
import re
import secrets
from collections.abc import Callable, Iterator

import httpx2
import pytest

BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000")
# random per run: the accounts outlive the run, and may be on a deployed stack
PASSWORD = secrets.token_urlsafe(18)
NO_INVITES = "You have no invites to give out."
_INVITE_CODE = re.compile(r'class="invite-code">([^<]+)<')


@pytest.fixture
def client() -> Iterator[httpx2.Client]:
    with httpx2.Client(base_url=BASE_URL) as client:
        yield client


def _register(client: httpx2.Client, invite_code: str) -> str:
    """Register a new user with `invite_code` and return their username."""
    username = f"it-{secrets.token_hex(4)}"
    response = client.post(
        "/register",
        data={
            "invite_code": invite_code,
            "username": username,
            "password": PASSWORD,
            "password_confirm": PASSWORD,
        },
    )
    assert response.status_code == 303
    return username


def _log_in(client: httpx2.Client, username: str) -> None:
    response = client.post("/login", data={"username": username, "password": PASSWORD})
    assert response.status_code == 303


def _codes(settings_page: str) -> list[str]:
    return _INVITE_CODE.findall(settings_page)


def test_admin_generates_and_revokes(
    admin_client: httpx2.Client, new_invite_code: Callable[[], str]
) -> None:
    code = new_invite_code()

    assert code in admin_client.get("/settings").text

    revoked = admin_client.post("/settings/invites/revoke", data={"code": code})

    assert revoked.status_code == 303
    assert code not in admin_client.get("/settings").text


def test_invite_chain(
    client: httpx2.Client,
    admin_client: httpx2.Client,
    admin_username: str,
    new_invite_code: Callable[[], str],
) -> None:
    b = _register(client, new_invite_code())
    _log_in(client, b)
    assert NO_INVITES in client.get("/settings").text

    granted = admin_client.post(f"/user/{b}/invites", data={"invites_available": "2"})
    assert granted.status_code == 303
    assert granted.headers["location"] == f"/user/{b}"
    assert "You can generate 2 more invite codes." in client.get("/settings").text

    client.post("/settings/invites")
    first = _codes(client.get("/settings").text)
    client.post("/settings/invites/revoke", data={"code": first[0]})
    client.post("/settings/invites")
    page = client.get("/settings").text
    codes = _codes(page)
    assert len(codes) == 1
    assert codes != first
    assert "You can generate 1 more invite code." in page

    with httpx2.Client(base_url=BASE_URL) as stranger:
        c = _register(stranger, codes[0])

    page = client.get("/settings").text
    assert "You can generate 1 more invite code." in page
    assert _codes(page) == []

    assert client.post(f"/user/{c}/invites", data={"invites_available": "5"}).status_code == 403
    admin_target = admin_client.post(
        f"/user/{admin_username}/invites", data={"invites_available": "5"}
    )
    assert admin_target.status_code == 403


def test_granted_invite_used_up(
    client: httpx2.Client, admin_client: httpx2.Client, new_invite_code: Callable[[], str]
) -> None:
    b = _register(client, new_invite_code())
    _log_in(client, b)
    assert NO_INVITES in client.get("/settings").text

    granted = admin_client.post(f"/user/{b}/invites", data={"invites_available": "1"})
    assert granted.status_code == 303
    assert "You can generate 1 more invite code." in client.get("/settings").text

    client.post("/settings/invites")
    (code,) = _codes(client.get("/settings").text)
    with httpx2.Client(base_url=BASE_URL) as stranger:
        _register(stranger, code)

    page = client.get("/settings").text
    assert NO_INVITES in page
    assert _codes(page) == []


def test_set_invites_invalid_changes_nothing(
    client: httpx2.Client, admin_client: httpx2.Client, new_invite_code: Callable[[], str]
) -> None:
    b = _register(client, new_invite_code())
    _log_in(client, b)

    response = admin_client.post(f"/user/{b}/invites", data={"invites_available": "1001"})

    assert response.status_code == 422
    assert "Enter a whole number from 0 to 1000." in response.text
    assert 'value="1001"' in response.text
    assert NO_INVITES in client.get("/settings").text


def test_generate_without_invites_refused(
    client: httpx2.Client, new_invite_code: Callable[[], str]
) -> None:
    b = _register(client, new_invite_code())
    _log_in(client, b)

    response = client.post("/settings/invites")

    # the page renders after the refusal ends the transaction, current user included
    assert response.status_code == 422
    assert "You have no invites remaining." in response.text
    assert f">{b}</a>" in response.text
    assert _codes(client.get("/settings").text) == []


HTMX = {"HX-Request": "true"}


def test_htmx_generate_and_revoke(admin_client: httpx2.Client) -> None:
    before = set(_codes(admin_client.get("/settings").text))

    generated = admin_client.post("/settings/invites", headers=HTMX)

    assert generated.status_code == 200
    assert generated.text.startswith('<section class="settings-section" id="invites">')
    (code,) = set(_codes(generated.text)) - before
    assert code in _codes(admin_client.get("/settings").text)

    revoked = admin_client.post("/settings/invites/revoke", data={"code": code}, headers=HTMX)

    assert revoked.status_code == 200
    assert revoked.text.startswith('<section class="settings-section" id="invites">')
    assert code not in _codes(revoked.text)
    assert code not in _codes(admin_client.get("/settings").text)


def test_htmx_set_invites_saved(
    client: httpx2.Client, admin_client: httpx2.Client, new_invite_code: Callable[[], str]
) -> None:
    b = _register(client, new_invite_code())
    _log_in(client, b)

    response = admin_client.post(
        f"/user/{b}/invites", data={"invites_available": "3"}, headers=HTMX
    )

    assert response.status_code == 200
    assert response.text.startswith('<section class="admin-tools" id="admin-tools">')
    assert "Saved." in response.text
    assert 'value="3"' in response.text
    assert "You can generate 3 more invite codes." in client.get("/settings").text


def test_invite_tree_shown_to_admin(
    client: httpx2.Client,
    admin_client: httpx2.Client,
    admin_username: str,
    new_invite_code: Callable[[], str],
) -> None:
    # a fresh inviter: the admin's own count grows with every test that registers a user
    b = _register(client, new_invite_code())
    _log_in(client, b)
    admin_client.post(f"/user/{b}/invites", data={"invites_available": "1"})
    client.post("/settings/invites")
    (code,) = _codes(client.get("/settings").text)
    with httpx2.Client(base_url=BASE_URL) as stranger:
        c = _register(stranger, code)

    page = admin_client.get(f"/user/{b}").text
    assert f'<a href="/user/{b}/invite-tree">Invited 1 account</a>' in page

    tree = admin_client.get(f"/user/{b}/invite-tree")
    assert tree.status_code == 200
    assert f"Invite tree: {b}" in tree.text
    assert f'<a href="/user/{admin_username}">{admin_username}</a>' in tree.text
    assert f'<a href="/user/{c}">{c}</a>' in tree.text

    c_tree = admin_client.get(f"/user/{c}/invite-tree").text
    assert f'<a href="/user/{b}">{b}</a>' in c_tree
    assert "Nobody" in c_tree


def test_invite_tree_hidden(
    client: httpx2.Client, admin_username: str, new_invite_code: Callable[[], str]
) -> None:
    b = _register(client, new_invite_code())

    assert client.get(f"/user/{b}/invite-tree").status_code == 404

    _log_in(client, b)
    # 403 whether or not the username exists
    assert client.get("/user/it-nobody-0/invite-tree").status_code == 403
    for username in (b, admin_username):
        response = client.get(f"/user/{username}/invite-tree")
        assert response.status_code == 403
        assert "Invited by" not in response.text
        page = client.get(f"/user/{username}").text
        assert "invite-count" not in page
        assert "invite-tree" not in page
