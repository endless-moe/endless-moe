import secrets
from collections.abc import Callable

import httpx2

from tests.integration.conftest import Member

HTMX = {"HX-Request": "true"}


def _new_post(client: httpx2.Client, title: str, text: str) -> str:
    """Submit a text post to ~anime and return its path."""
    response = client.post("/submit", data={"group": "anime", "title": title, "text": text})
    assert response.status_code == 303
    return response.headers["location"]


def _slugless(post_path: str) -> str:
    return post_path.rpartition("/")[0]


def _comment(client: httpx2.Client, post_path: str, text: str) -> str:
    """Comment on the post at `post_path` and return the comment's slug."""
    response = client.post(f"{_slugless(post_path)}/comments", data={"text": text, "tags": ""})
    assert response.status_code == 303
    return response.headers["location"].rpartition("#comment-")[2]


def test_comment_source(register: Callable[[], Member], client: httpx2.Client) -> None:
    author = register().client
    post_path = _new_post(author, f"Source post {secrets.token_hex(4)}", "Hi")
    slug = _comment(author, post_path, "**bold** <b>tag</b>")

    response = client.get(f"{_slugless(post_path)}/comments/{slug}/source", headers=HTMX)

    assert response.status_code == 200
    assert response.text.strip() == (
        '<pre class="markdown-source">**bold** &lt;b&gt;tag&lt;/b&gt;</pre>'
    )
    assert response.headers["vary"] == "HX-Request"


def test_post_source(register: Callable[[], Member], client: httpx2.Client) -> None:
    author = register().client
    post_path = _new_post(author, f"Source post {secrets.token_hex(4)}", "_post_ body")

    response = client.get(f"{_slugless(post_path)}/_source")

    assert response.status_code == 200
    assert "<title>Source - endless.moe</title>" in response.text
    assert '<pre class="markdown-source">_post_ body</pre>' in response.text
    assert f'<a href="{post_path}">Back</a>' in response.text


def test_source_deleted_comment(
    register: Callable[[], Member], client: httpx2.Client, admin_client: httpx2.Client
) -> None:
    author = register().client
    post_path = _new_post(author, f"Source post {secrets.token_hex(4)}", "Hi")
    secret = f"secret {secrets.token_hex(4)}"
    slug = _comment(author, post_path, secret)
    assert author.post(f"{_slugless(post_path)}/comments/{slug}/delete").status_code == 303
    source_url = f"{_slugless(post_path)}/comments/{slug}/source"

    assert client.get(source_url, headers=HTMX).status_code == 404
    assert author.get(source_url, headers=HTMX).status_code == 404
    response = admin_client.get(source_url, headers=HTMX)
    assert response.status_code == 200
    assert secret in response.text
