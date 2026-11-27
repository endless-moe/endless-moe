import re
import secrets
from collections.abc import Callable
from typing import NamedTuple

import httpx2
import pytest

from tests.integration.conftest import Member


class Cast(NamedTuple):
    """A: author. B: locks posts and comments. C: another member."""

    a: Member
    b: Member
    c: Member


@pytest.fixture
def cast(admin_client: httpx2.Client, register: Callable[[], Member]) -> Cast:
    a, b, c = register(), register(), register()
    response = admin_client.post(
        f"/user/{b.username}/grants", data={"grants": ["post.lock", "comment.lock"]}
    )
    assert response.status_code == 303
    return Cast(a, b, c)


class Page(NamedTuple):
    """A post's titled path, for reading it, and its slugless path, for posting to it."""

    view: str
    base: str


def _new_post(client: httpx2.Client, title: str) -> Page:
    """Submit a text post to ~anime and return its paths."""
    response = client.post("/submit", data={"group": "anime", "title": title, "text": "Body"})
    assert response.status_code == 303
    location = response.headers["location"]
    return Page(location, location.rpartition("/")[0])


def _comment(
    client: httpx2.Client, page: Page, text: str, parent: str | None = None
) -> httpx2.Response:
    data = {"text": text, "tags": ""} | ({"parent": parent} if parent else {})
    return client.post(f"{page.base}/comments", data=data)


def _comment_slug(response: httpx2.Response) -> str:
    assert response.status_code == 303
    return response.headers["location"].rpartition("#comment-")[2]


def _comment_article(html: str, slug: str) -> str:
    """Return the comment's own markup, up to its replies or the next comment."""
    start = html.index(f'id="comment-{slug}"')
    end = re.compile(r'<ol class="comment-tree-replies">|<li class="comment-tree-item">')
    match = end.search(html, start)
    return html[start : match.start() if match else len(html)]


def _post_log(html: str) -> str:
    start = html.index('<section id="post-log"')
    return " ".join(html[start : html.index("</section>", start)].split())


def test_locked_post(cast: Cast) -> None:
    page = _new_post(cast.a.client, f"Lock {secrets.token_hex(4)}")
    existing = _comment_slug(_comment(cast.a.client, page, "before the lock"))

    locked = cast.b.client.post(f"{page.base}/mod/lock", data={"reason": ""})
    assert locked.status_code == 303
    assert locked.headers["location"] == page.view

    c_view = cast.c.client.get(page.view).text
    assert "Comments are locked." in c_view
    assert 'id="comment-form-post"' not in c_view
    assert _comment(cast.c.client, page, "refused").status_code == 403
    assert _comment(cast.c.client, page, "refused reply", existing).status_code == 403
    assert "refused" not in cast.c.client.get(page.view).text

    assert 'id="comment-form-post"' in cast.b.client.get(page.view).text
    _comment_slug(_comment(cast.b.client, page, "holder words"))

    edited = cast.a.client.post(
        f"{page.base}/comments/{existing}/edit", data={"text": "edited words", "tags": ""}
    )
    assert edited.status_code == 303
    assert "edited words" in cast.a.client.get(page.view).text
    deleted = cast.a.client.post(f"{page.base}/comments/{existing}/delete")
    assert deleted.status_code == 303


def test_locked_comment(cast: Cast, client: httpx2.Client) -> None:
    page = _new_post(cast.a.client, f"Lock comment {secrets.token_hex(4)}")
    parent = _comment_slug(_comment(cast.a.client, page, "parent words"))
    child = _comment_slug(_comment(cast.c.client, page, "child words", parent))
    reason = f"heated {secrets.token_hex(3)}"

    locked = cast.b.client.post(f"{page.base}/comments/{parent}/mod/lock", data={"reason": reason})
    assert locked.status_code == 303
    assert locked.headers["location"] == f"{page.view}#comment-{parent}"

    assert _comment(cast.c.client, page, "refused", parent).status_code == 403
    _comment_slug(_comment(cast.c.client, page, "reply to child", child))
    _comment_slug(_comment(cast.b.client, page, "holder reply", parent))

    logged_out = _comment_article(client.get(page.view).text, parent)
    assert f'<span class="locked-label">Locked: {reason}</span>' in logged_out
    assert cast.b.username not in logged_out
    c_article = _comment_article(cast.c.client.get(page.view).text, parent)
    assert f'name="parent" value="{parent}"' not in c_article


def test_unlock(cast: Cast) -> None:
    page = _new_post(cast.a.client, f"Unlock {secrets.token_hex(4)}")
    parent = _comment_slug(_comment(cast.a.client, page, "parent words"))
    cast.b.client.post(f"{page.base}/mod/lock", data={"reason": ""})
    cast.b.client.post(f"{page.base}/comments/{parent}/mod/lock", data={"reason": "x"})

    assert cast.b.client.post(f"{page.base}/mod/unlock", data={"reason": ""}).status_code == 303
    unlocked = cast.b.client.post(f"{page.base}/comments/{parent}/mod/unlock", data={"reason": ""})
    assert unlocked.status_code == 303

    c_view = cast.c.client.get(page.view).text
    assert "locked-label" not in c_view
    _comment_slug(_comment(cast.c.client, page, "top level"))
    _comment_slug(_comment(cast.c.client, page, "reply", parent))


def test_lock_needs_grant(cast: Cast) -> None:
    page = _new_post(cast.a.client, f"No lock {secrets.token_hex(4)}")
    slug = _comment_slug(_comment(cast.a.client, page, "words"))

    assert cast.c.client.post(f"{page.base}/mod/lock", data={"reason": ""}).status_code == 403
    refused = cast.c.client.post(f"{page.base}/comments/{slug}/mod/lock", data={"reason": ""})
    assert refused.status_code == 403
    assert "locked-label" not in cast.c.client.get(page.view).text


def test_lock_in_post_log(cast: Cast) -> None:
    page = _new_post(cast.a.client, f"Lock log {secrets.token_hex(4)}")
    reason = f"reason {secrets.token_hex(4)}"
    cast.b.client.post(f"{page.base}/mod/lock", data={"reason": reason})

    for viewer in (cast.c.client, cast.a.client):
        log = _post_log(viewer.get(page.view).text)
        assert '<span class="log-user">a moderator</span>' in log
        assert "locked the post" in log
        assert cast.b.username not in log
        assert reason not in log
    assert f"Reason: {reason}" in cast.b.client.get("/mod/log").text


def test_holder_htmx_edit_own_comment_keeps_controls(cast: Cast) -> None:
    page = _new_post(cast.a.client, f"Own lock {secrets.token_hex(4)}")
    slug = _comment_slug(_comment(cast.b.client, page, "before"))
    response = cast.b.client.post(
        f"{page.base}/comments/{slug}/edit",
        data={"text": "after", "tags": ""},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert f"/comments/{slug}/mod/lock" in response.text
