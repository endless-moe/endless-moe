import os
import re
import secrets
from collections.abc import Callable, Iterator

import httpx2
import pytest

# black box: talks to a running stack over HTTP, never imports the app
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000")
# random per run: the accounts outlive the run, and may be on a deployed stack
PASSWORD = secrets.token_urlsafe(18)
SEED_GROUP_PATHS = (
    "anime",
    "anime.episodes",
    "anime.rewatches",
    "animation",
    "manga",
    "light_novels",
    "meta",
    "sports",
    "games",
    "technology",
)
FIRST_ITEM = re.compile(r'<article class="post-listing-item">.*?</article>', re.DOTALL)


@pytest.fixture
def client() -> Iterator[httpx2.Client]:
    with httpx2.Client(base_url=BASE_URL) as client:
        yield client


@pytest.fixture
def member(client: httpx2.Client, new_invite_code: Callable[[], str]) -> httpx2.Client:
    """Return `client`, logged in as a new user."""
    username = f"it-{secrets.token_hex(4)}"
    data = {
        "invite_code": new_invite_code(),
        "username": username,
        "password": PASSWORD,
        "password_confirm": PASSWORD,
    }
    assert client.post("/register", data=data).status_code == 303
    login = client.post("/login", data={"username": username, "password": PASSWORD})
    assert login.status_code == 303
    return client


def _title() -> str:
    return f"Integration post {secrets.token_hex(4)}"


def _submit(client: httpx2.Client, **fields: str) -> httpx2.Response:
    data = {"group": "anime", "title": _title(), "link": "", "text": "", "tags": ""} | fields
    return client.post("/submit", data=data)


def _slug(location: str) -> str:
    # /~group/slug/title_slug
    return location.split("/")[2]


def _first_item(html: str) -> str:
    match = FIRST_ITEM.search(html)
    assert match is not None
    return match.group(0)


@pytest.mark.parametrize("path", SEED_GROUP_PATHS)
def test_seeded_groups(client: httpx2.Client, path: str) -> None:
    assert client.get(f"/~{path}").status_code == 200


def test_submitted_post_listed_first(member: httpx2.Client) -> None:
    title = _title()

    response = _submit(member, title=title, link="example.com:8080/news")

    assert response.status_code == 303
    assert response.headers["location"].startswith("/~anime/")
    item = _first_item(member.get("/").text)
    assert title in item
    assert 'href="https://example.com:8080/news"' in item
    assert title in _first_item(member.get("/~anime").text)


def test_group_page_includes_subgroups(member: httpx2.Client) -> None:
    title = _title()

    _submit(member, group="anime.episodes", title=title)

    assert title in _first_item(member.get("/~anime.episodes").text)
    assert title in _first_item(member.get("/~anime").text)
    assert title not in member.get("/~animation").text


def test_post_page(member: httpx2.Client) -> None:
    title = _title()
    location = _submit(
        member,
        title=title,
        text="<b>hi</b>\r\nsecond line\r\n\r\n**bold** ~anime/wiki ~no_such_group",
        tags="Spoilers . Frieren\r\nseason_2\r\n",
    ).headers["location"]

    page = member.get(location)

    assert page.status_code == 200
    assert title in page.text
    assert "<p>&lt;b&gt;hi&lt;/b&gt;\nsecond line</p>" in page.text
    assert "<strong>bold</strong>" in page.text
    assert '<a href="/~anime/wiki" rel="nofollow ugc">~anime/wiki</a>' in page.text
    assert " ~no_such_group</p>" in page.text
    assert "<li>spoilers.frieren</li>" in page.text
    assert "<li>season 2</li>" in page.text


def test_non_ascii_title_redirect_followed(member: httpx2.Client) -> None:
    title = f"呪術廻戦 {secrets.token_hex(4)}"

    location = _submit(member, title=title).headers["location"]
    page = member.get(location)

    assert location.isascii()
    assert page.status_code == 200
    assert title in page.text


def test_canonical_redirects(member: httpx2.Client) -> None:
    location = _submit(member).headers["location"]
    slug = _slug(location)

    for path in (f"/~anime/{slug}", f"/~games/{slug}/wrong", f"/~anime/{slug.upper()}"):
        response = member.get(path)
        assert response.status_code == 301
        assert response.headers["location"] == location


def test_after_pages_past_a_post(member: httpx2.Client) -> None:
    older = _title()
    newer = _title()
    _submit(member, title=older)
    newer_slug = _slug(_submit(member, title=newer).headers["location"])

    page = member.get(f"/?after={newer_slug}").text

    assert newer not in page
    assert older in _first_item(page)


def test_invalid_submission_refused(member: httpx2.Client) -> None:
    response = _submit(member, title=" ", link="javascript:alert(1)", tags="a..b")

    assert response.status_code == 422
    assert "Titles can&#39;t be blank." in response.text


def test_control_characters_refused(member: httpx2.Client) -> None:
    response = _submit(member, title="nul\x00title", text="nul\x00text", tags="nul\x00tag")

    assert response.status_code == 422


def test_nul_in_group_refused(member: httpx2.Client) -> None:
    response = _submit(member, group="an\x00ime")

    assert response.status_code == 422


def test_submit_requires_login(client: httpx2.Client) -> None:
    response = _submit(client)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_unknown_post_not_found(client: httpx2.Client) -> None:
    response = client.get("/~anime/zzzzzzzzzz")

    assert response.status_code == 404
    assert "404 Not Found" in response.text


@pytest.mark.parametrize("path", ["/?after=%00", "/~anime%00", "/~anime/%00"])
def test_nul_in_url_rejected(client: httpx2.Client, path: str) -> None:
    assert client.get(path).status_code == 400


def test_user_page_lists_own_posts(
    client: httpx2.Client, new_invite_code: Callable[[], str]
) -> None:
    username = f"It-{secrets.token_hex(4)}"
    data = {
        "invite_code": new_invite_code(),
        "username": username,
        "password": PASSWORD,
        "password_confirm": PASSWORD,
    }
    assert client.post("/register", data=data).status_code == 303
    assert client.get(f"/user/{username}").status_code == 404  # logged out
    client.post("/login", data={"username": username, "password": PASSWORD})
    title = _title()
    _submit(client, title=title)

    response = client.get(f"/user/{username}")

    assert response.status_code == 200
    assert title in _first_item(response.text)
    moved = client.get(f"/user/{username.lower()}")
    assert moved.status_code == 301
    assert moved.headers["location"] == f"/user/{username}"


def test_user_page_unknown(member: httpx2.Client) -> None:
    assert member.get("/user/nobody-here").status_code == 404
