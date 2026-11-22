import re
import secrets
from collections.abc import Callable
from typing import NamedTuple

import httpx2
import pytest

from tests.integration.conftest import Member


class Cast(NamedTuple):
    """A: the subject. B and E: hold "Mod notes". C: another member."""

    a: Member
    b: Member
    c: Member
    e: Member


@pytest.fixture
def cast(admin_client: httpx2.Client, register: Callable[[], Member]) -> Cast:
    a, b, c, e = register(), register(), register(), register()
    for holder in (b, e):
        response = admin_client.post(
            f"/user/{holder.username}/grants", data={"grants": ["user.mod_notes"]}
        )
        assert response.status_code == 303
    return Cast(a, b, c, e)


def _flat(html: str) -> str:
    """Return `html` with each run of whitespace made one space."""
    return " ".join(html.split())


def _add(client: httpx2.Client, username: str, note_type: str, text: str) -> httpx2.Response:
    return client.post(f"/mod/notes/{username}", data={"type": note_type, "text": text})


def _note_slugs(client: httpx2.Client, username: str) -> list[str]:
    html = client.get(f"/mod/notes/{username}").text
    return re.findall(rf'action="/mod/notes/{username}/(\w+)/delete"', html)


def test_add_and_history(cast: Cast) -> None:
    text = f"links to spam {secrets.token_hex(4)}"

    response = _add(cast.b.client, cast.a.username, "spam_warning", text)

    assert response.status_code == 303
    assert response.headers["location"] == f"/mod/notes/{cast.a.username}"
    history = _flat(cast.b.client.get(response.headers["location"]).text)
    assert '<span class="mod-note-type mod-note-spam_warning">Spam warning</span>' in history
    assert text in history
    assert f'<a class="log-user" href="/user/{cast.b.username}">{cast.b.username}</a>' in history
    user_page = cast.b.client.get(f"/user/{cast.a.username}").text
    assert (
        f'class="mod-note-badge mod-note-spam_warning" href="/mod/notes/{cast.a.username}"'
        in user_page
    )
    assert text in user_page
    # the subject, without the grant, sees nothing
    assert text not in cast.a.client.get(f"/user/{cast.a.username}").text


def test_general_needs_text(cast: Cast) -> None:
    response = _add(cast.b.client, cast.a.username, "general", "   ")

    assert response.status_code == 422
    assert "General notes need text." in response.text
    assert f"Mod notes on {cast.a.username}" in response.text


def test_delete_rules(admin_client: httpx2.Client, cast: Cast) -> None:
    for _ in range(2):
        assert _add(cast.b.client, cast.a.username, "spam_watch", "x").status_code == 303
    first, second = _note_slugs(cast.b.client, cast.a.username)
    # E sees B's notes but can't delete them
    assert _note_slugs(cast.e.client, cast.a.username) == []

    refused = cast.e.client.post(f"/mod/notes/{cast.a.username}/{first}/delete")
    assert refused.status_code == 403

    deleted = cast.b.client.post(f"/mod/notes/{cast.a.username}/{first}/delete")
    assert deleted.status_code == 303
    assert deleted.headers["location"] == f"/mod/notes/{cast.a.username}"
    assert _note_slugs(cast.b.client, cast.a.username) == [second]

    by_admin = admin_client.post(f"/mod/notes/{cast.a.username}/{second}/delete")
    assert by_admin.status_code == 303
    assert _note_slugs(cast.b.client, cast.a.username) == []


def test_history_refused(cast: Cast) -> None:
    assert cast.c.client.get(f"/mod/notes/{cast.a.username}").status_code == 403
    assert _add(cast.c.client, cast.a.username, "ban", "").status_code == 403


def test_site_log_note_entries(cast: Cast) -> None:
    text = f"secret words {secrets.token_hex(4)}"
    assert _add(cast.b.client, cast.a.username, "spam_warning", text).status_code == 303

    log = _flat(cast.b.client.get("/mod/log").text)

    assert (
        f'<a class="log-user" href="/user/{cast.b.username}">{cast.b.username}</a> '
        '<span class="log-description">added a mod note (Spam warning)</span> about '
        f'<a class="log-user" href="/mod/notes/{cast.a.username}">{cast.a.username}</a>'
    ) in log
    assert text not in log
    assert cast.c.client.get("/mod/log").status_code == 403


def _new_post(client: httpx2.Client) -> str:
    """Submit a text post to ~anime and return its path."""
    title = f"Notes post {secrets.token_hex(4)}"
    response = client.post("/submit", data={"group": "anime", "title": title, "text": "Hi"})
    assert response.status_code == 303
    return response.headers["location"]


def _comment(client: httpx2.Client, post_path: str) -> str:
    """Comment on the post at `post_path` and return the comment's slug."""
    # /~group/slug/title_slug
    _, group, slug, _ = post_path.split("/")
    response = client.post(f"/{group}/{slug}/comments", data={"text": "Hi", "tags": ""})
    assert response.status_code == 303
    return response.headers["location"].rpartition("#comment-")[2]


def _post_slug(post_path: str) -> str:
    return post_path.split("/")[2]


def test_add_from_comment(cast: Cast) -> None:
    post_path = _new_post(cast.a.client)
    comment_slug = _comment(cast.a.client, post_path)
    text = f"spam links {secrets.token_hex(4)}"

    response = cast.b.client.post(
        f"/mod/notes/{cast.a.username}",
        data={
            "type": "spam_watch",
            "text": text,
            "post": _post_slug(post_path),
            "comment": comment_slug,
        },
    )

    assert response.status_code == 303
    assert response.headers["location"] == f"{post_path}#comment-{comment_slug}"
    post_page = _flat(cast.b.client.get(post_path).text)
    badge = (
        f'<span id="mod-note-badge-comment-{comment_slug}" class="mod-note-badge-slot">'
        f'<a class="mod-note-badge mod-note-spam_watch" href="/mod/notes/{cast.a.username}"'
    )
    assert badge in post_page
    assert (
        f'<span id="mod-note-badge-post-{_post_slug(post_path)}" class="mod-note-badge-slot"><a'
        in post_page
    )
    assert text in post_page
    front_page = _flat(cast.b.client.get("/").text)
    assert (
        f'<span id="mod-note-badge-post-{_post_slug(post_path)}" class="mod-note-badge-slot"><a'
        in front_page
    )
    history = cast.b.client.get(f"/mod/notes/{cast.a.username}").text
    assert f'href="{post_path}#comment-{comment_slug}"' in history


def test_nothing_for_non_holder(cast: Cast) -> None:
    post_path = _new_post(cast.a.client)
    _comment(cast.a.client, post_path)
    assert _add(cast.b.client, cast.a.username, "ban", "").status_code == 303

    for viewer in (cast.a, cast.c):
        for path in ("/", post_path, f"/user/{cast.a.username}"):
            html = viewer.client.get(path).text
            assert "mod-note-badge" not in html
            assert "Add mod note" not in html
    assert _add(cast.c.client, cast.a.username, "ban", "").status_code == 403


def test_crafted_item_mismatch(cast: Cast) -> None:
    post_path = _new_post(cast.a.client)
    other_comment = _comment(cast.c.client, post_path)

    response = cast.b.client.post(
        f"/mod/notes/{cast.a.username}",
        data={"type": "ban", "post": _post_slug(post_path), "comment": other_comment},
    )

    assert response.status_code == 404
    assert _note_slugs(cast.b.client, cast.a.username) == []
