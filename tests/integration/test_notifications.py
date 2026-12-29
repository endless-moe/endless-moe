import re
import secrets
from collections.abc import Callable
from typing import NamedTuple

import httpx2
import pytest

from tests.integration.conftest import Member

_COUNT = re.compile(
    r'class="logged-in-user-notifications" href="/notifications">Notifications</a>'
    r'(?: <span class="unread-count">(\d+)</span>)?'
)


class Cast(NamedTuple):
    """A: author. B, C: other members. M: removes comments."""

    a: Member
    b: Member
    c: Member
    m: Member


@pytest.fixture
def cast(admin_client: httpx2.Client, register: Callable[[], Member]) -> Cast:
    a, b, c, m = register(), register(), register(), register()
    grant = admin_client.post(f"/user/{m.username}/grants", data={"grants": ["comment.remove"]})
    assert grant.status_code == 303
    return Cast(a, b, c, m)


def _new_post(client: httpx2.Client, title: str, text: str = "Body words") -> str:
    """Submit a text post to ~anime and return its titled path."""
    response = client.post("/~anime/submit", data={"title": title, "text": text, "tags": ""})
    assert response.status_code == 303
    return response.headers["location"]


def _slugless(post_path: str) -> str:
    return post_path.rpartition("/")[0]


def _comment(client: httpx2.Client, post_path: str, text: str, parent: str | None = None) -> str:
    """Post a comment and return its slug."""
    data = {"text": text, "tags": ""} | ({"parent": parent} if parent else {})
    response = client.post(f"{_slugless(post_path)}/comments", data=data)
    assert response.status_code == 303
    return response.headers["location"].rpartition("#comment-")[2]


def _count(client: httpx2.Client) -> int:
    """Return the unread count in the header of an ordinary page."""
    response = client.get("/~anime")
    assert response.status_code == 200
    match = _COUNT.search(response.text)
    assert match is not None
    return int(match.group(1) or 0)


def _page(client: httpx2.Client) -> str:
    response = client.get("/notifications")
    assert response.status_code == 200
    return response.text


def test_reply_notifies(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Replies {secrets.token_hex(4)}")
    mine = _comment(cast.a.client, post_path, "My comment")
    assert _count(cast.a.client) == 0

    _comment(cast.b.client, post_path, "Reply from B words", parent=mine)

    assert _count(cast.a.client) == 1
    page = _page(cast.a.client)
    assert "replied to your comment" in page
    assert "Reply from B words" in page
    assert cast.b.username in page


def test_post_reply_notifies(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Post replies {secrets.token_hex(4)}")

    _comment(cast.b.client, post_path, "Top level from B")

    assert _count(cast.a.client) == 1
    page = _page(cast.a.client)
    assert "commented on your post" in page
    assert "Top level from B" in page


def test_mention_notifies(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Mentions {secrets.token_hex(4)}")

    _comment(cast.b.client, post_path, f"Hey @{cast.c.username} look")
    # a code span isn't a mention
    _comment(cast.b.client, post_path, f"Not `@{cast.m.username}` here")

    assert _count(cast.c.client) == 1
    assert "mentioned you" in _page(cast.c.client)
    assert _count(cast.m.client) == 0


def test_post_text_mention_notifies(cast: Cast) -> None:
    title = f"Post mention {secrets.token_hex(4)}"
    _new_post(cast.a.client, title, text=f"Calling @{cast.b.username} here")

    assert _count(cast.b.client) == 1
    page = _page(cast.b.client)
    assert "mentioned you" in page
    assert title in page


def test_mention_limit(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Limit {secrets.token_hex(4)}")
    # the limit is 10 distinct names, known or not
    names = " ".join(f"@nobody{number}x" for number in range(10))

    _comment(cast.b.client, post_path, f"@{cast.c.username} {names}")

    assert _count(cast.c.client) == 0
    assert "Nothing yet." in _page(cast.c.client)


def test_no_self_notification(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Self {secrets.token_hex(4)}")
    mine = _comment(cast.a.client, post_path, "Mine")

    _comment(cast.a.client, post_path, f"Reply to myself @{cast.a.username}", parent=mine)
    _comment(cast.a.client, post_path, "Top level on my own post")

    assert _count(cast.a.client) == 0
    assert "Nothing yet." in _page(cast.a.client)


def test_page_marks_read(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Marks read {secrets.token_hex(4)}")
    _comment(cast.b.client, post_path, "Please read this")

    first = _page(cast.a.client)
    second = _page(cast.a.client)

    assert '<article class="notification new">' in first
    assert "unread-count" not in first
    assert "Please read this" in second
    assert '<article class="notification new">' not in second
    assert "unread-count" not in second
    assert _count(cast.a.client) == 0


def test_edit_adds_and_removes_mention(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Edits {secrets.token_hex(4)}")
    slug = _comment(cast.b.client, post_path, "No mention yet")
    edit_url = f"{_slugless(post_path)}/comments/{slug}/edit"
    assert _count(cast.c.client) == 0

    added = cast.b.client.post(edit_url, data={"text": f"Now @{cast.c.username}", "tags": ""})
    assert added.status_code == 303
    assert _count(cast.c.client) == 1

    removed = cast.b.client.post(edit_url, data={"text": "Mention gone", "tags": ""})
    assert removed.status_code == 303
    assert _count(cast.c.client) == 0


def test_deleted_comment_leaves_list(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Deleted {secrets.token_hex(4)}")
    slug = _comment(cast.b.client, post_path, "Soon deleted words")
    assert _count(cast.a.client) == 1

    deleted = cast.b.client.post(f"{_slugless(post_path)}/comments/{slug}/delete")

    assert deleted.status_code == 303
    assert _count(cast.a.client) == 0
    assert "Soon deleted words" not in _page(cast.a.client)


def test_removed_then_restored(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Removed {secrets.token_hex(4)}")
    slug = _comment(cast.c.client, post_path, "Removable words")
    base = f"{_slugless(post_path)}/comments/{slug}/mod"
    assert _count(cast.a.client) == 1

    assert cast.m.client.post(f"{base}/remove", data={"reason": ""}).status_code == 303
    assert _count(cast.a.client) == 0
    assert cast.m.client.post(f"{base}/restore", data={"reason": ""}).status_code == 303

    # it was unread before the removal, so it's unread again
    assert _count(cast.a.client) == 1
    assert '<article class="notification new">' in _page(cast.a.client)

    # it was read before the removal, so it stays read
    assert cast.m.client.post(f"{base}/remove", data={"reason": ""}).status_code == 303
    assert "Removable words" not in _page(cast.a.client)
    assert cast.m.client.post(f"{base}/restore", data={"reason": ""}).status_code == 303
    assert _count(cast.a.client) == 0
    page = _page(cast.a.client)
    assert "Removable words" in page
    assert '<article class="notification new">' not in page


def test_other_users_notifications_private(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Private {secrets.token_hex(4)}")
    _comment(cast.b.client, post_path, "For A only words")

    assert _count(cast.c.client) == 0
    page = _page(cast.c.client)
    assert "For A only words" not in page
    assert "Nothing yet." in page
