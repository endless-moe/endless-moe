from collections.abc import Callable

import httpx2

from tests.integration.conftest import Member


def _row(text: str, username: str) -> str | None:
    """Return the roster row for `username` in `text`, or `None`."""
    marker = f'<a href="/user/{username}">{username}</a>'
    if marker not in text:
        return None
    start = text.index(marker)
    return text[start : text.index("</tr>", start)]


def test_roster_lists_grant_holders(
    admin_client: httpx2.Client, admin_username: str, register: Callable[[], Member]
) -> None:
    target, viewer = register(), register()
    admin_client.post(
        f"/user/{target.username}/grants", data={"grants": ["post.edit_tags", "post.edit_title"]}
    )

    text = viewer.client.get("/moderators").text

    row = _row(text, target.username)
    assert row is not None
    assert "<td>Trusted user</td>" in row
    assert "<td>Edit tags, Edit title</td>" in row
    admin_row = _row(text, admin_username)
    assert admin_row is not None
    assert "<td>Admin</td>" in admin_row
    assert _row(text, viewer.username) is None
    assert "#admin-tools" not in text


def test_roster_logged_out_redirects(client: httpx2.Client) -> None:
    response = client.get("/moderators")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_roster_admin_edit_link(
    admin_client: httpx2.Client, admin_username: str, register: Callable[[], Member]
) -> None:
    target = register()
    admin_client.post(f"/user/{target.username}/grants", data={"grants": "all"})

    text = admin_client.get("/moderators").text

    row = _row(text, target.username)
    assert row is not None
    assert "<td>Moderator</td>" in row
    assert "<td>Everything</td>" in row
    assert f'href="/user/{target.username}#admin-tools"' in row
    assert f'href="/user/{admin_username}#admin-tools"' not in text


def test_mod_redirects_admin_to_log(admin_client: httpx2.Client) -> None:
    response = admin_client.get("/mod")

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/log"


def test_mod_redirects_modmail_holder_to_mail(
    admin_client: httpx2.Client, register: Callable[[], Member]
) -> None:
    holder = register()
    admin_client.post(f"/user/{holder.username}/grants", data={"grants": "modmail"})

    response = holder.client.get("/mod")

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/mail"
    page = holder.client.get("/mod/mail").text
    assert '<a href="/mod/mail" aria-current="page">Modmail</a>' in page
    assert 'href="/mod/log"' not in page


def test_mod_tabs_on_log(admin_client: httpx2.Client) -> None:
    page = admin_client.get("/mod/log").text

    assert '<a href="/mod/log" aria-current="page">Log</a>' in page
    assert '<a href="/mod/mail">Modmail</a>' in page
    assert '<a href="/mod/reports">Reports</a>' in page
    assert '<a href="/moderators">Moderators</a>' in page
    assert '<a href="/mod">Mod tools</a>' in page


def test_mod_refused_for_member(register: Callable[[], Member]) -> None:
    assert register().client.get("/mod").status_code == 403


def test_member_sidebar_links_roster(register: Callable[[], Member]) -> None:
    page = register().client.get("/").text

    assert '<a class="sidebar-moderators" href="/moderators">Moderators</a>' in page
