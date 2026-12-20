import re
import secrets
from collections.abc import Callable
from html.parser import HTMLParser

import httpx2

from tests.integration.conftest import BASE_URL, Member


class _Articles(HTMLParser):
    """Records, per comment article id, the ids of the comment articles around it."""

    def __init__(self) -> None:
        super().__init__()
        self.enclosing: dict[str, list[str]] = {}
        self._open: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "article":
            return
        attributes = dict(attrs)
        id = attributes.get("id") or ""
        if attributes.get("class") == "comment":
            self.enclosing[id] = list(self._open)
        self._open.append(id)

    def handle_endtag(self, tag: str) -> None:
        if tag == "article":
            self._open.pop()


def _new_post(client: httpx2.Client) -> str:
    """Submit a text post to ~anime and return its path."""
    data = {"group": "anime", "title": f"Comments post {secrets.token_hex(4)}", "text": "Hi"}
    response = client.post("/submit", data=data)
    assert response.status_code == 303
    return response.headers["location"]


HTMX = {"HX-Request": "true"}


def _comment(
    client: httpx2.Client,
    post_path: str,
    *,
    headers: dict[str, str] | None = None,
    **fields: str,
) -> httpx2.Response:
    # /~group/slug/title_slug
    _, group, slug, _ = post_path.split("/")
    return client.post(
        f"/{group}/{slug}/comments", data={"text": "Hi", "tags": ""} | fields, headers=headers
    )


def _comment_slug(response: httpx2.Response, post_path: str) -> str:
    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith(f"{post_path}#comment-")
    return location.removeprefix(f"{post_path}#comment-")


def _section(html: str) -> str:
    start = html.index('<section class="comments"')
    return html[start : html.index("</section>", start)]


def test_comment_reply_and_nested_reply(member: httpx2.Client) -> None:
    post_path = _new_post(member)

    c1 = _comment_slug(_comment(member, post_path, text="first"), post_path)
    c2 = _comment_slug(_comment(member, post_path, text="second", parent=c1), post_path)
    c3 = _comment_slug(_comment(member, post_path, text="third", parent=c2), post_path)

    page = member.get(post_path)
    assert '<h2 data-comment-count="3">3 comments</h2>' in page.text
    articles = _Articles()
    articles.feed(page.text)
    assert articles.enclosing[f"comment-{c1}"] == []
    assert articles.enclosing[f"comment-{c2}"] == [f"comment-{c1}"]
    assert articles.enclosing[f"comment-{c3}"] == [f"comment-{c1}", f"comment-{c2}"]


def test_comment_markdown_and_tags(member: httpx2.Client) -> None:
    post_path = _new_post(member)

    _comment(member, post_path, text="**bold** ||secret||", tags="Spoilers . Frieren")

    section = _section(member.get(post_path).text)
    assert "<strong>bold</strong>" in section
    assert 'class="spoiler"' in section
    assert '<li class="tag-spoiler">spoiler.frieren</li>' in section


def test_reply_parent_case_insensitive(member: httpx2.Client) -> None:
    post_path = _new_post(member)
    parent = _comment_slug(_comment(member, post_path), post_path)

    response = _comment(member, post_path, parent=parent.upper())

    _comment_slug(response, post_path)


def test_logged_out_sees_tree_without_forms(member: httpx2.Client) -> None:
    post_path = _new_post(member)
    text = f"visible {secrets.token_hex(4)}"
    _comment(member, post_path, text=text)

    with httpx2.Client(base_url=member.base_url) as logged_out:
        section = _section(logged_out.get(post_path).text)

    assert text in section
    assert "<form" not in section


def test_comment_requires_login(member: httpx2.Client) -> None:
    post_path = _new_post(member)

    with httpx2.Client(base_url=member.base_url) as logged_out:
        response = _comment(logged_out, post_path)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_blank_comment_422(member: httpx2.Client) -> None:
    post_path = _new_post(member)
    parent = _comment_slug(_comment(member, post_path), post_path)

    response = _comment(member, post_path, text=" \r\n ", parent=parent)

    assert response.status_code == 422
    assert "Comments can&#39;t be blank." in response.text
    assert f'<details class="comment-reply" name="actions-{parent}" open>' in response.text


def test_unknown_post_404(member: httpx2.Client) -> None:
    assert _comment(member, "/~anime/zzzzzzzzzz/x").status_code == 404


def test_parent_from_other_post_404(member: httpx2.Client) -> None:
    post_a = _new_post(member)
    post_b = _new_post(member)
    parent = _comment_slug(_comment(member, post_a), post_a)

    response = _comment(member, post_b, parent=parent)

    assert response.status_code == 404
    assert '<h2 data-comment-count="0">0 comments</h2>' in member.get(post_b).text


def test_htmx_reply_created(member: httpx2.Client) -> None:
    post_path = _new_post(member)
    parent = _comment_slug(_comment(member, post_path), post_path)

    response = _comment(member, post_path, text="**bold**", parent=parent.upper(), headers=HTMX)

    assert response.status_code == 201
    assert "<html" not in response.text
    match = re.search(r'<article id="comment-([a-z0-9]+)"', response.text)
    assert match is not None
    reply = match.group(1)
    # the author's name and the rendered text, from the committed comment
    assert 'class="comment-author"' in response.text
    assert "<strong>bold</strong>" in response.text
    # the fresh form for the same parent, slug as stored
    assert f'<form id="comment-form-{parent}"' in response.text
    assert f'<input type="hidden" name="parent" value="{parent}">' in response.text
    page = member.get(post_path).text
    assert '<h2 data-comment-count="2">2 comments</h2>' in page
    articles = _Articles()
    articles.feed(page)
    assert articles.enclosing[f"comment-{reply}"] == [f"comment-{parent}"]


def test_htmx_blank_comment_returns_form(member: httpx2.Client) -> None:
    post_path = _new_post(member)

    response = _comment(member, post_path, text=" ", headers=HTMX)

    assert response.status_code == 422
    assert response.text.startswith('<form id="comment-form-post"')
    assert "Comments can&#39;t be blank." in response.text
    assert '<h2 data-comment-count="0">0 comments</h2>' in member.get(post_path).text


def test_new_comments_since_last_visit(register: Callable[[], Member]) -> None:
    reader, commenter = register().client, register().client
    post_path = _new_post(reader)
    reader.get(post_path)

    slug = _comment_slug(_comment(commenter, post_path, text="news"), post_path)

    new_label = '<span class="post-new-comments">(1 new)</span>'
    listing = f'<a href="{post_path}#comments">1 comment {new_label}</a>'
    assert listing in reader.get("/?sort=new").text
    page = reader.get(post_path).text
    assert f'<article id="comment-{slug}" class="comment comment-new"' in page
    assert '<h2 data-comment-count="1" data-comment-new="1">1 comment (1 new)</h2>' in page

    # referred by the post page itself, as after one of its forms: the marks stay
    page = reader.get(post_path, headers={"Referer": f"{BASE_URL}{post_path}"}).text
    assert f'<article id="comment-{slug}" class="comment comment-new"' in page

    page = reader.get(post_path).text
    assert "comment-new" not in _section(page)
    assert '<h2 data-comment-count="1">1 comment</h2>' in page
    front = reader.get("/?sort=new").text
    assert f'<a href="{post_path}#comments">1 comment</a>' in front
    assert listing not in front


def test_bookmark_comment(register: Callable[[], Member]) -> None:
    author, reader = register().client, register().client
    post_path = _new_post(author)
    slug = _comment_slug(_comment(author, post_path), post_path)
    _, group, post_slug, _ = post_path.split("/")
    comment_url = f"/{group}/{post_slug}/comments/{slug}"

    response = reader.post(f"{comment_url}/bookmark", headers={"Referer": f"{BASE_URL}{post_path}"})

    assert response.status_code == 303
    assert response.headers["location"] == f"/{group}/{post_slug}#comment-{slug}"
    section = _section(reader.get(post_path).text)
    assert f'action="{comment_url}/unbookmark"' in section
    assert '<button type="submit">Unbookmark</button>' in section
    with httpx2.Client(base_url=reader.base_url) as logged_out:
        assert "bookmark-control" not in logged_out.get(post_path).text
