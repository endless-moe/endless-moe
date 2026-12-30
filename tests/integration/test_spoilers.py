import secrets
from collections.abc import Callable
from html.parser import HTMLParser

import httpx2

from tests.integration.conftest import Member


def _new_post(client: httpx2.Client, tags: str) -> str:
    """Submit a text post to ~anime with `tags` and return its path."""
    data = {
        "title": f"Spoilers post {secrets.token_hex(4)}",
        "link": "",
        "text": "Secret text",
        "tags": tags,
    }
    response = client.post("/~anime/submit", data=data)
    assert response.status_code == 303
    return response.headers["location"]


def _post_article(html: str) -> str:
    start = html.index('<article id="post"')
    return html[start : html.index("</article>", start)]


class _Gates(HTMLParser):
    """Records each text node and whether a concealing <details> encloses it."""

    def __init__(self) -> None:
        super().__init__()
        self.gated: dict[str, bool] = {}
        self._details: list[bool] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "details":
            classes = (dict(attrs).get("class") or "").split()
            self._details.append("concealed" in classes)

    def handle_endtag(self, tag: str) -> None:
        if tag == "details":
            self._details.pop()

    def handle_data(self, data: str) -> None:
        self.gated[data.strip()] = any(self._details)


def test_spoiler_post_gated_for_others_not_author(
    client: httpx2.Client, register: Callable[[], Member]
) -> None:
    author = register().client
    path = _new_post(author, "spoilers.frieren")
    # /~group/slug/title_slug
    _, group, slug, _ = path.split("/")
    response = author.post(f"/{group}/{slug}/comments", data={"text": "Hi", "tags": ""})
    assert response.status_code == 303

    assert 'class="concealed' not in author.get(path).text
    for viewer in (register().client, client):
        text = viewer.get(path).text
        article = _post_article(text)
        gate_at = article.index('<details class="concealed">')
        label_at = article.index(
            '<li class="tag-spoiler"><a href="/~anime?tag=spoiler.frieren">spoiler.frieren</a></li>'
        )
        assert label_at < gate_at
        assert '<span class="concealed-label">Spoiler: frieren</span>' in article
        assert gate_at < article.index("<p>Secret text</p>")
        assert '<p class="comments-concealed">' in text


def test_off_series_comment_gated_in_revealed_thread(
    client: httpx2.Client, register: Callable[[], Member]
) -> None:
    author = register().client
    path = _new_post(author, "spoiler.frieren")
    _, group, slug, _ = path.split("/")
    for text, tags in (
        ("Comment A", "spoiler.frieren"),
        ("Comment B", "spoiler.frieren\nspoiler.oshi no ko"),
    ):
        response = author.post(f"/{group}/{slug}/comments", data={"text": text, "tags": tags})
        assert response.status_code == 303

    html = register().client.get(path).text
    gates = _Gates()
    gates.feed(html[html.index('<section class="comments"') :])

    assert gates.gated["Comment A"] is False
    assert gates.gated["Comment B"] is True


def test_reply_to_spoiler_post_gated_in_notifications(register: Callable[[], Member]) -> None:
    member, poster = register(), register()
    data = {
        "title": f"Spoilers post {secrets.token_hex(4)}",
        "link": "",
        "text": f"Mention for @{member.username}",
        "tags": "spoiler.frieren",
    }
    response = poster.client.post("/~anime/submit", data=data)
    assert response.status_code == 303
    _, group, slug, _ = response.headers["location"].split("/")
    comment = member.client.post(
        f"/{group}/{slug}/comments", data={"text": "Member comment", "tags": ""}
    )
    assert comment.status_code == 303
    parent = comment.headers["location"].rpartition("#comment-")[2]
    reply = poster.client.post(
        f"/{group}/{slug}/comments",
        data={"text": "Poster reply", "tags": "", "parent": parent},
    )
    assert reply.status_code == 303

    gates = _Gates()
    gates.feed(member.client.get("/notifications").text)

    assert gates.gated["Mention for"] is True
    assert gates.gated["Poster reply"] is True
