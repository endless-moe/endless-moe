import re
import secrets
from collections.abc import Callable
from typing import NamedTuple

import httpx2
import pytest

from tests.integration.conftest import Member


class Cast(NamedTuple):
    """A: another member. B: holds "Distinguish". C: a reader."""

    a: Member
    b: Member
    c: Member


@pytest.fixture
def cast(admin_client: httpx2.Client, register: Callable[[], Member]) -> Cast:
    a, b, c = register(), register(), register()
    response = admin_client.post(f"/user/{b.username}/grants", data={"grants": "distinguish"})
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


def _comment(client: httpx2.Client, page: Page, text: str) -> str:
    response = client.post(f"{page.base}/comments", data={"text": text, "tags": ""})
    assert response.status_code == 303
    return response.headers["location"].rpartition("#comment-")[2]


def _comment_article(html: str, slug: str) -> str:
    """Return the comment's own markup, up to its replies or the next comment."""
    start = html.index(f'id="comment-{slug}"')
    end = re.compile(r'<ol class="comment-tree-replies |<li class="comment-tree-item">')
    match = end.search(html, start)
    return html[start : match.start() if match else len(html)]


def _post_article(html: str) -> str:
    start = html.index('<article id="post"')
    return html[start : html.index("</article>", start)]


def _post_log(html: str) -> str:
    start = html.index('<section id="post-log"')
    return " ".join(html[start : html.index("</section>", start)].split())


MODERATOR_LABEL = '<span class="official-label official-moderator">Moderator</span>'
ADMIN_LABEL = '<span class="official-label official-admin">Admin</span>'


def test_distinguish_comment(cast: Cast, client: httpx2.Client) -> None:
    page = _new_post(cast.a.client, f"Distinguish {secrets.token_hex(4)}")
    marked = _comment(cast.b.client, page, "official words")
    other = _comment(cast.b.client, page, "opinion words")

    response = cast.b.client.post(f"{page.base}/comments/{marked}/mod/distinguish")
    assert response.status_code == 303
    assert response.headers["location"] == f"{page.view}#comment-{marked}"

    for viewer in (cast.c.client, client):
        html = viewer.get(page.view).text
        article = _comment_article(html, marked)
        assert '<details class="comment-itself official official-moderator" open>' in article
        assert MODERATOR_LABEL in article
        # the last comment: its markup runs on to the end of the page
        other_article = _comment_article(html, other)
        assert '<details class="comment-itself" open>' in other_article
        assert "official-label" not in other_article
    log = _post_log(client.get(page.view).text)
    assert (
        f'<span class="log-user">{cast.b.username}</span> '
        f'<span class="log-description">marked <a href="#comment-{marked}">a comment</a>'
        " as official (Moderator)</span>"
    ) in log


def test_admin_label(admin_client: httpx2.Client, client: httpx2.Client) -> None:
    page = _new_post(admin_client, f"Admin label {secrets.token_hex(4)}")
    as_admin = _comment(admin_client, page, "admin words")
    as_moderator = _comment(admin_client, page, "moderator words")

    for slug, value in ((as_admin, "admin"), (as_moderator, "moderator")):
        response = admin_client.post(
            f"{page.base}/comments/{slug}/mod/distinguish", data={"as": value}
        )
        assert response.status_code == 303
    response = admin_client.post(f"{page.base}/mod/distinguish", data={"as": "admin"})
    assert response.status_code == 303

    html = client.get(page.view).text
    assert ADMIN_LABEL in _comment_article(html, as_admin)
    assert MODERATOR_LABEL in _comment_article(html, as_moderator)
    post_article = _post_article(html)
    assert '<article id="post" class="post official official-admin">' in post_article
    assert ADMIN_LABEL in post_article


def test_undistinguish(cast: Cast, client: httpx2.Client) -> None:
    page = _new_post(cast.b.client, f"Undistinguish {secrets.token_hex(4)}")
    assert cast.b.client.post(f"{page.base}/mod/distinguish").status_code == 303
    assert MODERATOR_LABEL in _post_article(client.get(page.view).text)

    response = cast.b.client.post(f"{page.base}/mod/undistinguish")
    assert response.status_code == 303

    html = client.get(page.view).text
    assert "official" not in _post_article(html)
    log = _post_log(html)
    assert "marked the post as official (Moderator)" in log
    assert "removed the official mark from the post" in log


def test_distinguish_others_refused(cast: Cast) -> None:
    page = _new_post(cast.a.client, f"Refused {secrets.token_hex(4)}")
    theirs = _comment(cast.a.client, page, "member words")

    assert cast.b.client.post(f"{page.base}/mod/distinguish").status_code == 403
    response = cast.b.client.post(f"{page.base}/comments/{theirs}/mod/distinguish")
    assert response.status_code == 403
    # the author without the grant
    assert cast.a.client.post(f"{page.base}/mod/distinguish").status_code == 403
    assert "official" not in _post_article(cast.c.client.get(page.view).text)


def test_mark_survives_grant_removal(cast: Cast, admin_client: httpx2.Client) -> None:
    page = _new_post(cast.a.client, f"Survives {secrets.token_hex(4)}")
    marked = _comment(cast.b.client, page, "official words")
    assert cast.b.client.post(f"{page.base}/comments/{marked}/mod/distinguish").status_code == 303

    assert admin_client.post(f"/user/{cast.b.username}/grants").status_code == 303

    article = _comment_article(cast.c.client.get(page.view).text, marked)
    assert MODERATOR_LABEL in article
    assert "distinguish-control" not in _comment_article(cast.b.client.get(page.view).text, marked)
    response = cast.b.client.post(f"{page.base}/comments/{marked}/mod/undistinguish")
    assert response.status_code == 403

    response = admin_client.post(f"{page.base}/comments/{marked}/mod/undistinguish")
    assert response.status_code == 303
    # the only comment: its markup runs on to the end of the page
    article = _comment_article(cast.c.client.get(page.view).text, marked)
    assert '<details class="comment-itself" open>' in article
    assert "official-label" not in article
