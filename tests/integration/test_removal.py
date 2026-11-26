import re
import secrets
from collections.abc import Callable
from typing import NamedTuple

import httpx2
import pytest

from tests.integration.conftest import Member


class Cast(NamedTuple):
    """A: author. B: removes posts and comments. C: another member. D: removes comments only."""

    a: Member
    b: Member
    c: Member
    d: Member


@pytest.fixture
def cast(admin_client: httpx2.Client, register: Callable[[], Member]) -> Cast:
    a, b, c, d = register(), register(), register(), register()
    _grant(admin_client, b.username, "post.remove", "comment.remove")
    _grant(admin_client, d.username, "comment.remove")
    return Cast(a, b, c, d)


def _grant(admin_client: httpx2.Client, username: str, *grants: str) -> None:
    response = admin_client.post(f"/user/{username}/grants", data={"grants": list(grants)})
    assert response.status_code == 303


def _new_post(client: httpx2.Client, title: str, tags: str = "") -> str:
    """Submit a text post to ~anime and return its titled path."""
    response = client.post(
        "/submit", data={"group": "anime", "title": title, "text": "Body words", "tags": tags}
    )
    assert response.status_code == 303
    return response.headers["location"]


def _slugless(post_path: str) -> str:
    return post_path.rpartition("/")[0]


def _comment(
    client: httpx2.Client, post_path: str, text: str, parent: str | None = None
) -> httpx2.Response:
    data = {"text": text, "tags": ""} | ({"parent": parent} if parent else {})
    return client.post(f"{_slugless(post_path)}/comments", data=data)


def _comment_slug(response: httpx2.Response) -> str:
    assert response.status_code == 303
    return response.headers["location"].rpartition("#comment-")[2]


def _remove_post(client: httpx2.Client, post_path: str, reason: str = "") -> httpx2.Response:
    return client.post(f"{_slugless(post_path)}/mod/remove", data={"reason": reason})


def _comment_article(html: str, slug: str) -> str:
    """Return the comment's own markup, up to its replies or the next comment."""
    start = html.index(f'id="comment-{slug}"')
    end = re.compile(r'<ol class="comment-tree-replies">|<li class="comment-tree-item">')
    match = end.search(html, start)
    return html[start : match.start() if match else len(html)]


def _flat(html: str) -> str:
    """Return `html` with each run of whitespace made one space."""
    return " ".join(html.split())


def _post_log(html: str) -> str:
    start = html.index('<section id="post-log"')
    return html[start : html.index("</section>", start)]


def test_removed_post_matrix(cast: Cast, client: httpx2.Client) -> None:
    title = f"Removal {secrets.token_hex(4)}"
    tag = f"tag-{secrets.token_hex(3)}"
    post_path = _new_post(cast.a.client, title, tag)
    page = _slugless(post_path)

    removed = _remove_post(cast.b.client, post_path, "spam")
    assert removed.status_code == 303
    assert removed.headers["location"] == page

    for viewer in (client, cast.c.client, cast.d.client):
        assert title not in viewer.get("/").text
        assert title not in viewer.get("/~anime").text
        response = viewer.get(page)
        assert response.status_code == 200
        assert "<title>[removed] - " in response.text
        for hidden in (title, "Body words", tag, cast.a.username, "spam"):
            assert hidden not in response.text
        assert viewer.get(f"{page}/_source").status_code == 404
    for viewer in (cast.c.client, cast.d.client):
        assert title not in viewer.get(f"/user/{cast.a.username}").text

    author_view = cast.a.client.get(page).text
    assert title in author_view
    assert "Body words" in author_view
    post_slug = page.rpartition("/")[2]
    assert (
        '<p class="removed-label">Removed by a moderator '
        f'<a class="appeal-link" href="/messages/appeal/{post_slug}">Appeal</a></p>'
    ) in author_view
    assert cast.b.username not in author_view
    assert "spam" not in author_view
    user_page = _flat(cast.a.client.get(f"/user/{cast.a.username}").text)
    assert f'{title}</a> <span class="removed-label">Removed</span>' in user_page

    holder_view = cast.b.client.get(page).text
    assert f'<p class="removed-label">Removed by {cast.b.username}: spam</p>' in holder_view


def test_removed_comment_matrix(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Comments {secrets.token_hex(4)}")
    parent = _comment_slug(_comment(cast.a.client, post_path, "parent words"))
    reply = _comment_slug(_comment(cast.c.client, post_path, "reply words", parent))

    removed = cast.d.client.post(
        f"{_slugless(post_path)}/comments/{parent}/mod/remove", data={"reason": "off topic"}
    )
    assert removed.status_code == 303

    other_view = cast.c.client.get(post_path).text
    article = _comment_article(other_view, parent)
    assert '<div class="comment-text">[removed]</div>' in article
    assert "parent words" not in other_view
    assert "reply words" in _comment_article(other_view, reply)
    source = f"{_slugless(post_path)}/comments/{parent}/source"
    assert cast.c.client.get(source).status_code == 404

    author_article = _comment_article(cast.a.client.get(post_path).text, parent)
    assert "parent words" in author_article
    post_slug = _slugless(post_path).rpartition("/")[2]
    assert (
        '<p class="removed-label">Removed by a moderator <a class="appeal-link" '
        f'href="/messages/appeal/{post_slug}/{parent}">Appeal</a></p>'
    ) in author_article
    assert "off topic" not in author_article

    assert _comment(cast.c.client, post_path, "to a removed comment", parent).status_code == 404
    assert _comment(cast.a.client, post_path, "author replies", parent).status_code == 303


def test_comment_on_removed_post(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Still open {secrets.token_hex(4)}")
    _remove_post(cast.b.client, post_path)

    assert _comment(cast.c.client, post_path, "commenting anyway").status_code == 303


def test_author_edits_removed_post(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Edited {secrets.token_hex(4)}")
    page = _slugless(post_path)
    _remove_post(cast.b.client, post_path)

    edited = cast.a.client.post(f"{page}/edit", data={"text": "Changed words", "tags": ""})

    assert edited.status_code == 303
    assert "Changed words" in cast.a.client.get(page).text
    other_view = cast.c.client.get(page).text
    assert "<title>[removed] - " in other_view
    assert "Changed words" not in other_view


def test_restore_post(cast: Cast) -> None:
    title = f"Restored {secrets.token_hex(4)}"
    post_path = _new_post(cast.a.client, title)
    _remove_post(cast.b.client, post_path)
    assert cast.c.client.get(post_path).status_code == 301

    restored = cast.b.client.post(f"{_slugless(post_path)}/mod/restore", data={"reason": ""})

    assert restored.status_code == 303
    assert restored.headers["location"] == post_path
    assert title in cast.c.client.get("/~anime").text
    response = cast.c.client.get(post_path)
    assert response.status_code == 200
    assert f"<title>{title} - " in response.text


def test_remove_needs_grant(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Not yours {secrets.token_hex(4)}")
    slug = _comment_slug(_comment(cast.a.client, post_path, "words"))

    assert _remove_post(cast.c.client, post_path).status_code == 403
    # comment.remove alone doesn't remove posts
    assert _remove_post(cast.d.client, post_path).status_code == 403
    comment_url = f"{_slugless(post_path)}/comments/{slug}/mod/remove"
    assert cast.c.client.post(comment_url, data={"reason": ""}).status_code == 403
    assert cast.a.client.get(post_path).status_code == 200


def test_post_log_hides_moderator(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Log {secrets.token_hex(4)}")
    page = _slugless(post_path)
    reason = f"reason {secrets.token_hex(4)}"
    _remove_post(cast.b.client, post_path, reason)

    for viewer in (cast.c.client, cast.a.client):
        log = _flat(_post_log(viewer.get(page).text))
        assert '<span class="log-user">a moderator</span>' in log
        assert "removed the post" in log
        assert cast.b.username not in log
        assert reason not in log
    holder_log = _flat(_post_log(cast.b.client.get(page).text))
    assert f">{cast.b.username}</a>" in holder_log
    assert reason not in holder_log
    assert f"Reason: {reason}" in cast.b.client.get("/mod/log").text


def test_site_log_removal_per_grant(cast: Cast) -> None:
    title = f"Site log {secrets.token_hex(4)}"
    post_path = _new_post(cast.a.client, title)
    slug = _comment_slug(_comment(cast.a.client, post_path, "words"))
    comment_reason = f"comment {secrets.token_hex(4)}"
    post_reason = f"post {secrets.token_hex(4)}"
    cast.b.client.post(
        f"{_slugless(post_path)}/comments/{slug}/mod/remove", data={"reason": comment_reason}
    )
    _remove_post(cast.b.client, post_path, post_reason)

    d_log = cast.d.client.get("/mod/log").text
    assert f"Reason: {comment_reason}" in d_log
    assert f"#comment-{slug}" in d_log
    assert f"Reason: {post_reason}" not in d_log
    # D can't see the removed post, so the comment entry's post link reads [removed]
    assert title not in d_log
    assert ">[removed]</a>" in d_log
    b_log = cast.b.client.get("/mod/log").text
    assert f"Reason: {post_reason}" in b_log
    assert title in b_log


def test_comment_removal_not_in_post_log(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Quiet {secrets.token_hex(4)}")
    slug = _comment_slug(_comment(cast.c.client, post_path, "words"))

    removed = cast.d.client.post(
        f"{_slugless(post_path)}/comments/{slug}/mod/remove", data={"reason": ""}
    )

    assert removed.status_code == 303
    for viewer in (cast.a.client, cast.d.client):
        assert "removed a comment" not in _post_log(viewer.get(post_path).text)
    # in the moderation log only, where "a comment" links to it
    assert f'#comment-{slug}">a comment</a>' in cast.d.client.get("/mod/log").text


def test_admin_delete_comment_hides_content(
    cast: Cast, admin_client: httpx2.Client, client: httpx2.Client
) -> None:
    post_path = _new_post(cast.a.client, f"Admin delete {secrets.token_hex(4)}")
    secret = f"secret {secrets.token_hex(4)}"
    slug = _comment_slug(_comment(cast.a.client, post_path, secret))
    # a reply keeps the deleted comment's placeholder in the tree
    _comment_slug(_comment(cast.c.client, post_path, "reply words", slug))
    log_before = _post_log(cast.a.client.get(post_path).text)
    reason = f"reason {secrets.token_hex(4)}"

    deleted = admin_client.post(
        f"{_slugless(post_path)}/comments/{slug}/mod/delete", data={"reason": reason}
    )
    assert deleted.status_code == 303

    for viewer in (client, cast.a.client, cast.b.client, cast.c.client):
        view = viewer.get(post_path).text
        assert '<div class="comment-text">[deleted]</div>' in _comment_article(view, slug)
        assert secret not in view
    admin_article = _comment_article(admin_client.get(post_path).text, slug)
    assert secret in admin_article
    assert "Deleted by an admin · purges" in admin_article
    assert _post_log(cast.a.client.get(post_path).text) == log_before

    admin_log = _flat(admin_client.get("/mod/log").text)
    assert f'deleted <a href="{post_path}#comment-{slug}">a comment</a>' in admin_log
    assert f"Reason: {reason}" in admin_log
    assert f"#comment-{slug}" not in cast.d.client.get("/mod/log").text


def test_remove_then_admin_delete(cast: Cast, admin_client: httpx2.Client) -> None:
    title = f"Removed then deleted {secrets.token_hex(4)}"
    post_path = _new_post(cast.a.client, title)
    _remove_post(cast.b.client, post_path, "spam")

    deleted = admin_client.post(f"{_slugless(post_path)}/mod/delete", data={"reason": ""})
    assert deleted.status_code == 303
    page = deleted.headers["location"]
    assert page == _slugless(post_path)

    for viewer in (cast.a.client, cast.b.client):
        view = viewer.get(page).text
        assert "<title>[deleted] - " in view
        assert title not in view
        assert "Removed by" not in view
    admin_view = admin_client.get(page).text
    assert title in admin_view
    assert "Deleted by an admin · purges" in admin_view
    assert f"Removed by {cast.b.username}: spam" in admin_view


def test_remove_then_author_delete(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"Author deletes {secrets.token_hex(4)}")
    secret = f"secret {secrets.token_hex(4)}"
    slug = _comment_slug(_comment(cast.a.client, post_path, secret))
    _comment_slug(_comment(cast.c.client, post_path, "reply words", slug))
    comment_path = f"{_slugless(post_path)}/comments/{slug}"
    cast.b.client.post(f"{comment_path}/mod/remove", data={"reason": "off topic"})

    assert cast.a.client.post(f"{comment_path}/delete").status_code == 303

    for viewer in (cast.a.client, cast.b.client):
        view = viewer.get(post_path).text
        assert '<div class="comment-text">[deleted]</div>' in _comment_article(view, slug)
        assert secret not in view
        assert "off topic" not in view


def test_moderator_cannot_delete(cast: Cast) -> None:
    post_path = _new_post(cast.a.client, f"No delete {secrets.token_hex(4)}")
    slug = _comment_slug(_comment(cast.a.client, post_path, "words"))

    assert cast.b.client.post(f"{_slugless(post_path)}/mod/delete").status_code == 403
    refused = cast.b.client.post(f"{_slugless(post_path)}/comments/{slug}/mod/delete")
    assert refused.status_code == 403
    assert "words" in cast.c.client.get(post_path).text
