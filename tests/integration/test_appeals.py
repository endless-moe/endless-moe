import re
import secrets
from collections.abc import Callable
from typing import NamedTuple

import httpx2
import pytest

from tests.integration.conftest import BASE_URL, Member


class Cast(NamedTuple):
    """A: author. B: removes posts and comments, bans. C: another member."""

    a: Member
    b: Member
    c: Member


@pytest.fixture
def cast(admin_client: httpx2.Client, register: Callable[[], Member]) -> Cast:
    a, b, c = register(), register(), register()
    response = admin_client.post(
        f"/user/{b.username}/grants",
        data={"grants": ["post.remove", "comment.remove", "user.ban"]},
    )
    assert response.status_code == 303
    return Cast(a, b, c)


def _flat(html: str) -> str:
    """Return `html` with each run of whitespace made one space."""
    return " ".join(html.split())


def _new_post(client: httpx2.Client) -> str:
    """Submit a text post to ~anime and return its slugless path."""
    title = f"Appeals post {secrets.token_hex(4)}"
    response = client.post("/submit", data={"group": "anime", "title": title, "text": "Words"})
    assert response.status_code == 303
    return response.headers["location"].rpartition("/")[0]


def _new_comment(client: httpx2.Client, page: str) -> str:
    """Comment on the post at `page` and return the comment's slug."""
    response = client.post(f"{page}/comments", data={"text": "A comment"})
    assert response.status_code == 303
    return response.headers["location"].rpartition("#comment-")[2]


def _appeal_path(page: str, comment: str | None = None) -> str:
    post_slug = page.rpartition("/")[2]
    return f"/messages/appeal/{post_slug}" + (f"/{comment}" if comment else "")


def _send_appeal(member: Member, path: str, text: str = "Please look again.") -> str:
    """Send an appeal from `member` and return the conversation's slug."""
    response = member.client.post(path, data={"text": text})
    assert response.status_code == 303
    return response.headers["location"].removeprefix("/messages/")


def test_appeal_flow(cast: Cast) -> None:
    a, b, c = cast
    page = _new_post(a.client)
    assert b.client.post(f"{page}/mod/remove", data={"reason": "spam"}).status_code == 303
    path = _appeal_path(page)

    post_html = _flat(a.client.get(page).text)
    assert f'Removed by a moderator <a class="appeal-link" href="{path}">Appeal</a>' in post_html
    assert "appeal-link" not in b.client.get(page).text

    compose = _flat(a.client.get(path).text)
    assert '<p class="compose-subject">Subject: Appeal: removed post</p>' in compose
    assert f'<a href="{page}">the removed post</a>' in compose

    slug = _send_appeal(a, path)
    listing = a.client.get("/messages").text
    assert f'href="/messages/{slug}">Appeal: removed post</a>' in listing
    thread = _flat(a.client.get(f"/messages/{slug}").text)
    assert f'About: <a href="{page}">this post</a>' in thread
    assert "Please look again." in thread

    # a second visit and a second send land in the same conversation
    again = a.client.get(path)
    assert again.status_code == 303
    assert again.headers["location"] == f"/messages/{slug}"
    # a second send (a form loaded before the first went) is refused with its text kept
    stale = a.client.post(path, data={"text": "Once more."})
    assert stale.status_code == 422
    assert f'<a href="/messages/{slug}">Reply there</a>' in stale.text
    assert ">Once more.</textarea>" in stale.text
    assert "Once more." not in a.client.get(f"/messages/{slug}").text

    assert c.client.get(path).status_code == 403
    assert c.client.post(path, data={"text": "Mine?"}).status_code == 403

    # after restore the link and the appeal route go; the conversation stays
    assert b.client.post(f"{page}/mod/restore").status_code == 303
    assert "appeal-link" not in a.client.get(page).text
    assert a.client.get(path).status_code == 404
    assert a.client.get(f"/messages/{slug}").status_code == 200


def test_appeal_comment(cast: Cast) -> None:
    a, b, c = cast
    page = _new_post(c.client)
    # the post isn't removed, so its canonical path carries the title
    titled = c.client.get(page).headers["location"]
    comment = _new_comment(a.client, page)
    removed = b.client.post(f"{page}/comments/{comment}/mod/remove", data={"reason": "rude"})
    assert removed.status_code == 303
    path = _appeal_path(page, comment)

    assert f'<a class="appeal-link" href="{path}">Appeal</a>' in a.client.get(titled).text

    slug = _send_appeal(a, path)
    assert f'href="/messages/{slug}">Appeal: removed comment</a>' in a.client.get("/messages").text
    thread = _flat(a.client.get(f"/messages/{slug}").text)
    assert f'About: <a href="{titled}#comment-{comment}">this comment</a>' in thread

    # the author deletes the comment: the conversation says so, and the route is gone
    assert a.client.post(f"{page}/comments/{comment}/delete").status_code == 303
    thread = _flat(a.client.get(f"/messages/{slug}").text)
    assert "About: a deleted comment" in thread
    assert a.client.get(path).status_code == 404


def test_appeal_comment_on_removed_post(cast: Cast) -> None:
    a, b, c = cast
    title = f"Hidden post {secrets.token_hex(4)}"
    submitted = c.client.post(
        "/submit", data={"group": "anime", "title": title, "text": "Hidden body words"}
    )
    assert submitted.status_code == 303
    page = submitted.headers["location"].rpartition("/")[0]
    comment = _new_comment(a.client, page)
    assert b.client.post(f"{page}/comments/{comment}/mod/remove").status_code == 303
    assert b.client.post(f"{page}/mod/remove", data={"reason": "spam"}).status_code == 303
    path = _appeal_path(page, comment)

    assert f'<a class="appeal-link" href="{path}">Appeal</a>' in a.client.get(page).text

    compose = _flat(a.client.get(path).text)
    assert f'<a href="{page}#comment-{comment}">the removed comment</a>' in compose
    slug = _send_appeal(a, path)
    thread = _flat(a.client.get(f"/messages/{slug}").text)
    assert f'About: <a href="{page}#comment-{comment}">this comment</a>' in thread
    # nothing of the hidden post reaches the comment's author
    for html in (compose, thread):
        assert title not in html
        assert "Hidden body words" not in html
        assert "spam" not in html


def test_appeal_while_banned(cast: Cast) -> None:
    a, b, _ = cast
    page = _new_post(a.client)
    assert b.client.post(f"{page}/mod/remove").status_code == 303
    banned = b.client.post(f"/mod/bans/{a.username}", data={"duration": "7"})
    assert banned.status_code == 303
    path = _appeal_path(page)

    assert a.client.get(path).status_code == 200
    slug = _send_appeal(a, path)
    assert a.client.post(f"/messages/{slug}/reply", data={"text": "Still here."}).status_code == 303
    assert "Still here." in a.client.get(f"/messages/{slug}").text


def test_admin_deletion_appeal(cast: Cast, admin_client: httpx2.Client) -> None:
    a, b, c = cast
    title = f"Admin deleted {secrets.token_hex(4)}"
    submitted = a.client.post(
        "/submit", data={"group": "anime", "title": title, "text": "Unique body words"}
    )
    assert submitted.status_code == 303
    page = submitted.headers["location"].rpartition("/")[0]
    assert admin_client.post(f"{page}/mod/delete", data={"reason": "illegal"}).status_code == 303
    path = _appeal_path(page)

    post_html = _flat(a.client.get(page).text)
    assert '<h1 class="heading-main">[deleted]</h1>' in post_html
    assert (
        f'<p class="deleted-label">Deleted by an admin <a class="appeal-link" href="{path}">'
        "Appeal</a></p>"
    ) in post_html
    assert title not in post_html
    assert "Unique body words" not in post_html

    holder_html = _flat(b.client.get(page).text)
    assert '<p class="deleted-label">Deleted by an admin</p>' in holder_html
    assert title not in holder_html
    other_html = c.client.get(page).text
    assert '<h1 class="heading-main">[deleted]</h1>' in other_html
    assert "deleted-label" not in other_html
    assert "Deleted by an admin · purges" in _flat(admin_client.get(page).text)

    # listed on A's page to A, by its slugless path; not to C
    listing = _flat(a.client.get(f"/user/{a.username}").text)
    assert (
        f'<a href="{page}">[deleted]</a> <span class="deleted-label">Deleted by an admin</span>'
    ) in listing
    assert title not in listing
    assert page not in c.client.get(f"/user/{a.username}").text

    compose = _flat(a.client.get(path).text)
    assert '<p class="compose-subject">Subject: Appeal: deleted post</p>' in compose
    assert f'<a href="{page}">the deleted post</a>' in compose
    assert c.client.get(path).status_code == 403

    slug = _send_appeal(a, path)
    assert f'href="/messages/{slug}">Appeal: deleted post</a>' in a.client.get("/messages").text
    assert "About: a deleted post" in _flat(a.client.get(f"/messages/{slug}").text)
    assert a.client.get(path).headers["location"] == f"/messages/{slug}"


def test_admin_deletion_appeal_comment(cast: Cast, admin_client: httpx2.Client) -> None:
    a, b, c = cast
    page = _new_post(c.client)
    comment = _new_comment(a.client, page)
    deleted = admin_client.post(f"{page}/comments/{comment}/mod/delete", data={"reason": ""})
    assert deleted.status_code == 303
    path = _appeal_path(page, comment)
    titled = c.client.get(page).headers["location"]

    # no reply below it, yet the author and the holder still get the comment and its notice
    author_html = _flat(a.client.get(titled).text)
    assert (
        f'<p class="deleted-label">Deleted by an admin <a class="appeal-link" href="{path}">'
        "Appeal</a></p>"
    ) in author_html
    assert "A comment" not in author_html
    assert '<p class="deleted-label">Deleted by an admin</p>' in _flat(b.client.get(titled).text)
    assert f'id="comment-{comment}"' not in c.client.get(titled).text

    slug = _send_appeal(a, path)
    assert f'href="/messages/{slug}">Appeal: deleted comment</a>' in a.client.get("/messages").text
    assert "About: a deleted comment" in _flat(a.client.get(f"/messages/{slug}").text)


def test_author_deletion_no_notice(cast: Cast) -> None:
    a, _, _ = cast
    page = _new_post(a.client)
    assert a.client.post(f"{page}/delete").status_code == 303

    post_html = a.client.get(page).text
    assert "deleted-label" not in post_html
    assert "appeal-link" not in post_html
    assert a.client.get(_appeal_path(page)).status_code == 404
    assert page not in a.client.get(f"/user/{a.username}").text


def _grant(admin_client: httpx2.Client, username: str, *grants: str) -> None:
    response = admin_client.post(f"/user/{username}/grants", data={"grants": list(grants)})
    assert response.status_code == 303


def test_appeal_handled(cast: Cast, admin_client: httpx2.Client) -> None:
    a, b, _ = cast
    _grant(admin_client, b.username, "modmail", "post.remove")
    page = _new_post(a.client)
    reason = f"spam {secrets.token_hex(4)}"
    assert b.client.post(f"{page}/mod/remove", data={"reason": reason}).status_code == 303
    path = _appeal_path(page)
    slug = _send_appeal(a, path)

    inbox = _flat(b.client.get("/mod/mail").text)
    row = inbox.partition(f'href="/mod/mail/{slug}">')[2].partition("</li>")[0]
    assert '<span class="reference-label">Appeal</span>' in row
    thread = _flat(b.client.get(f"/mod/mail/{slug}").text)
    assert '<h2 class="mail-reference-heading">Appealed post</h2>' in thread
    assert f'<p class="removed-label">Removed by {b.username}: {reason}</p>' in thread
    assert "Words" in thread

    restored = b.client.post(
        f"{page}/mod/restore", headers={"referer": f"{BASE_URL}/mod/mail/{slug}"}
    )
    assert restored.status_code == 303
    assert restored.headers["location"] == f"/mod/mail/{slug}"
    post_html = a.client.get(page, follow_redirects=True).text
    assert "removed-label" not in post_html
    assert "appeal-link" not in post_html
    assert a.client.get(f"/messages/{slug}").status_code == 200
    thread = _flat(b.client.get(f"/mod/mail/{slug}").text)
    assert "removed-label" not in thread
    assert f'action="{page}/mod/remove"' in thread


def test_ban_reference_unban(cast: Cast, admin_client: httpx2.Client) -> None:
    a, b, _ = cast
    _grant(admin_client, b.username, "modmail", "user.ban")
    banned = b.client.post(f"/mod/bans/{a.username}", data={"duration": "7", "message": "Stop."})
    assert banned.status_code == 303
    listing = a.client.get("/messages").text
    match = re.search(r'href="/messages/(\w+)">Your account has been banned</a>', listing)
    assert match is not None
    slug = match.group(1)

    thread = _flat(b.client.get(f"/mod/mail/{slug}").text)
    assert '<h2 class="mail-reference-heading">Ban</h2>' in thread
    assert '<dd class="ban-state">Active</dd>' in thread
    assert f'action="/mod/bans/{a.username}/unban"' in thread

    unbanned = b.client.post(
        f"/mod/bans/{a.username}/unban", headers={"referer": f"{BASE_URL}/mod/mail/{slug}"}
    )
    assert unbanned.status_code == 303
    assert unbanned.headers["location"] == f"/mod/mail/{slug}"
    thread = _flat(b.client.get(f"/mod/mail/{slug}").text)
    assert '<dd class="ban-state">Lifted <time' in thread
    assert "/unban" not in thread


def test_reference_without_grant(cast: Cast, admin_client: httpx2.Client) -> None:
    a, b, c = cast
    _grant(admin_client, c.username, "modmail")
    page = _new_post(a.client)
    assert b.client.post(f"{page}/mod/remove", data={"reason": "spam"}).status_code == 303
    slug = _send_appeal(a, _appeal_path(page))

    thread = _flat(c.client.get(f"/mod/mail/{slug}").text)
    assert '<p class="mail-reference-hidden">A removed post</p>' in thread
    assert "Appeals post" not in thread
    assert "Removed by" not in thread
    assert (
        "<button"
        not in thread.partition('<section class="mail-reference">')[2].partition("</section>")[0]
    )
    assert (
        c.client.post(
            f"{page}/mod/restore", headers={"referer": f"{BASE_URL}/mod/mail/{slug}"}
        ).status_code
        == 403
    )
