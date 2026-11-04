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


def test_preview(register: Callable[[], Member]) -> None:
    member = register().client

    response = member.post("/preview/markdown", data={"text": "**b** ~anime"}, headers=HTMX)

    assert response.status_code == 200
    assert "<strong>b</strong>" in response.text
    assert 'href="/~anime"' in response.text


def test_preview_logged_out(client: httpx2.Client) -> None:
    assert client.post("/preview/markdown", data={"text": "x"}, headers=HTMX).status_code == 401


def test_comment_invalid_has_preview(register: Callable[[], Member]) -> None:
    author = register().client
    post_path = _new_post(author, f"Preview post {secrets.token_hex(4)}", "Hi")
    tags = "\n".join(f"tag {n}" for n in range(11))

    response = author.post(
        f"{_slugless(post_path)}/comments", data={"text": "**b**", "tags": tags}, headers=HTMX
    )

    assert response.status_code == 422
    body = response.text[response.text.index('class="markdown-preview-body"') :]
    assert body.split("</div>", 1)[0].endswith("<p><strong>b</strong></p>\n")
