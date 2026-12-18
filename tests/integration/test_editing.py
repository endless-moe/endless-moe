import os
import re
import secrets
import time
from collections.abc import Callable

import httpx2

from tests.integration.conftest import Member

# the stack's edit grace period; defaults to compose.yaml's
EDIT_GRACE_SECONDS = float(os.environ.get("EDIT_GRACE_SECONDS", "3"))
# the stack's purge retention; defaults to compose.yaml's
PURGE_RETENTION_SECONDS = float(os.environ.get("PURGE_RETENTION_SECONDS", "3"))
# the start of endless_moe.services.posts.title_locked's message; black box, so not imported
TITLE_LOCKED = "Titles can only be changed in the first"


def _new_post(client: httpx2.Client, title: str) -> str:
    """Submit a text post to ~anime and return its path."""
    response = client.post("/submit", data={"group": "anime", "title": title, "text": "Hi"})
    assert response.status_code == 303
    return response.headers["location"]


def _slugless(post_path: str) -> str:
    return post_path.rpartition("/")[0]


def _comment(client: httpx2.Client, post_path: str, text: str) -> str:
    """Comment on the post at `post_path` and return the comment's slug."""
    response = client.post(f"{_slugless(post_path)}/comments", data={"text": text, "tags": ""})
    assert response.status_code == 303
    return response.headers["location"].rpartition("#comment-")[2]


def _edit_comment(
    client: httpx2.Client,
    post_path: str,
    slug: str,
    text: str,
    headers: dict[str, str] | None = None,
) -> httpx2.Response:
    return client.post(
        f"{_slugless(post_path)}/comments/{slug}/edit",
        data={"text": text, "tags": ""},
        headers=headers,
    )


def _comment_article(html: str, slug: str) -> str:
    """Return the comment's own markup, up to its replies or the next comment."""
    start = html.index(f'id="comment-{slug}"')
    end = re.compile(r'<ol class="comment-tree-replies |<li class="comment-tree-item">')
    match = end.search(html, start)
    return html[start : match.start() if match else len(html)]


def test_edit_comment_after_grace(register: Callable[[], Member], client: httpx2.Client) -> None:
    author = register().client
    post_path = _new_post(author, f"Editing post {secrets.token_hex(4)}")
    old, new = f"old {secrets.token_hex(4)}", f"new {secrets.token_hex(4)}"
    slug = _comment(author, post_path, old)
    time.sleep(EDIT_GRACE_SECONDS)

    response = _edit_comment(author, post_path, slug, new)
    assert response.status_code == 303
    assert response.headers["location"] == f"{post_path}#comment-{slug}"

    article = _comment_article(client.get(post_path).text, slug)
    assert new in article
    assert old not in article
    assert f'(edited <a class="time-link" href="{post_path}#comment-{slug}"><time' in article


def test_edit_comment_in_grace(register: Callable[[], Member], client: httpx2.Client) -> None:
    author = register().client
    post_path = _new_post(author, f"Editing post {secrets.token_hex(4)}")
    slug = _comment(author, post_path, "typo")

    assert _edit_comment(author, post_path, slug, "fixed").status_code == 303

    article = _comment_article(client.get(post_path).text, slug)
    assert "fixed" in article
    assert "(edited" not in article


def test_edit_comment_htmx_swaps_in_place(register: Callable[[], Member]) -> None:
    author = register().client
    post_path = _new_post(author, f"Editing post {secrets.token_hex(4)}")
    slug = _comment(author, post_path, "before")

    response = _edit_comment(author, post_path, slug, "after", headers={"HX-Request": "true"})

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == f"#comment-{slug} > .comment-itself"
    assert response.text.lstrip().startswith('<details class="comment-itself" open>')
    assert "after" in response.text


def test_edit_versions_admin_only(
    register: Callable[[], Member],
    client: httpx2.Client,
    admin_client: httpx2.Client,
) -> None:
    author = register().client
    post_path = _new_post(author, f"Editing post {secrets.token_hex(4)}")
    old = f"old {secrets.token_hex(4)}"
    slug = _comment(author, post_path, old)
    time.sleep(EDIT_GRACE_SECONDS)
    assert _edit_comment(author, post_path, slug, "rewritten").status_code == 303

    admin_article = _comment_article(admin_client.get(post_path).text, slug)
    versions = admin_article[admin_article.index('<details class="edit-versions"') :]
    assert old in versions
    assert old not in client.get(post_path).text
    assert old not in author.get(post_path).text


def test_edit_post_title_window(register: Callable[[], Member]) -> None:
    author = register().client
    post_path = _new_post(author, f"Editing post {secrets.token_hex(4)}")
    edit_url = f"{_slugless(post_path)}/edit"
    title = f"Renamed {secrets.token_hex(4)}"

    response = author.post(edit_url, data={"title": title, "text": "Hi", "tags": ""})
    assert response.status_code == 303
    renamed_path = response.headers["location"]
    assert renamed_path != post_path
    assert f"<title>{title}" in author.get(renamed_path).text

    # started after the post was created, so the window is over when it ends
    time.sleep(EDIT_GRACE_SECONDS)
    response = author.post(edit_url, data={"title": "Too late", "text": "Hi", "tags": ""})
    assert response.status_code == 422
    assert TITLE_LOCKED in response.text
    # the form isn't offered a title field after the window
    assert 'name="title"' not in author.get(renamed_path).text.split("edit-form-post")[1]


def test_edit_post_tags(register: Callable[[], Member]) -> None:
    author, other = register().client, register().client
    post_path = _new_post(author, f"Tagged post {secrets.token_hex(4)}")
    tags_url = f"{_slugless(post_path)}/tags"

    assert other.post(tags_url, data={"tags": "theirs"}).status_code == 403
    response = author.post(tags_url, data={"tags": "Frieren\nnews"})
    assert response.status_code == 303
    assert response.headers["location"] == post_path
    assert "<li>frieren</li><li>news</li>" in author.get(post_path).text


def test_edit_not_author(register: Callable[[], Member]) -> None:
    author, other = register().client, register().client
    post_path = _new_post(author, f"Editing post {secrets.token_hex(4)}")
    slug = _comment(author, post_path, "mine")

    assert _edit_comment(other, post_path, slug, "theirs").status_code == 403
    response = other.post(f"{_slugless(post_path)}/edit", data={"text": "theirs", "tags": ""})
    assert response.status_code == 403


def test_edit_deleted_comment_not_found(register: Callable[[], Member]) -> None:
    author = register().client
    post_path = _new_post(author, f"Editing post {secrets.token_hex(4)}")
    slug = _comment(author, post_path, "short-lived")
    assert author.post(f"{_slugless(post_path)}/comments/{slug}/delete").status_code == 303

    assert _edit_comment(author, post_path, slug, "too late").status_code == 404


def test_purge_removes_old_versions(
    register: Callable[[], Member],
    admin_client: httpx2.Client,
    run_admin_cli: Callable[..., str],
) -> None:
    author = register().client
    post_path = _new_post(author, f"Editing post {secrets.token_hex(4)}")
    slug = _comment(author, post_path, f"old {secrets.token_hex(4)}")
    time.sleep(EDIT_GRACE_SECONDS)
    assert _edit_comment(author, post_path, slug, "rewritten").status_code == 303
    assert "edit-versions" in _comment_article(admin_client.get(post_path).text, slug)

    time.sleep(PURGE_RETENTION_SECONDS)
    output = run_admin_cli("purge-deleted")

    match = re.search(r"comment versions: (\d+),", output)
    assert match is not None
    assert int(match.group(1)) >= 1
    assert "edit-versions" not in _comment_article(admin_client.get(post_path).text, slug)
