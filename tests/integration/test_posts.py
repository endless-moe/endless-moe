import html
import re
import secrets
from collections.abc import Callable

import httpx2
import pytest

from tests.integration.conftest import BASE_URL, Member

# random because the account outlives the run and can be on a deployed stack
PASSWORD = secrets.token_urlsafe(18)
SEED_GROUP_PATHS = (
    "anime",
    "anime.episodes",
    "anime.rewatches",
    "animation",
    "manga",
    "light_novels",
    "meta",
    "meta.announcements",
    "sports",
    "games",
    "technology",
)
FIRST_ITEM = re.compile(
    r'<article id="post-item-[a-z0-9]+" class="post-listing-item">.*?</article>', re.DOTALL
)


def _title() -> str:
    return f"Integration post {secrets.token_hex(4)}"


def _submit(client: httpx2.Client, group: str = "anime", **fields: str) -> httpx2.Response:
    data = {"title": _title(), "link": "", "text": "", "tags": ""} | fields
    return client.post(f"/~{group}/submit", data=data)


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

    _submit(member, group="anime.rewatches", title=title)

    assert title in _first_item(member.get("/~anime.rewatches").text)
    assert title in _first_item(member.get("/~anime").text)
    assert title not in member.get("/~animation").text


def test_post_page(member: httpx2.Client) -> None:
    title = _title()
    location = _submit(
        member,
        title=title,
        text="<b>hi</b>\r\nsecond line\r\n\r\n**bold** ~anime/wiki ~no_such_group",
        tags="Spoilers . Frieren\r\nSeries . season_2\r\n",
    ).headers["location"]

    page = member.get(location)

    assert page.status_code == 200
    assert title in page.text
    assert "<p>&lt;b&gt;hi&lt;/b&gt;\nsecond line</p>" in page.text
    assert "<strong>bold</strong>" in page.text
    assert '<a href="/~anime/wiki" rel="nofollow ugc">~anime/wiki</a>' in page.text
    assert " ~no_such_group</p>" in page.text
    assert (
        '<li class="tag-spoiler"><a href="/~anime?tag=spoiler.frieren">spoiler.frieren</a></li>'
    ) in page.text
    assert '<li><a href="/~anime?tag=series.season+2">series.season 2</a></li>' in page.text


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
        assert response.status_code == 302
        assert response.headers["location"] == location


def test_after_pages_past_a_post(member: httpx2.Client) -> None:
    older = _title()
    newer = _title()
    _submit(member, title=older)
    newer_slug = _slug(_submit(member, title=newer).headers["location"])

    page = member.get(f"/?after={newer_slug}").text

    assert newer not in page
    assert older in _first_item(page)


POST_ITEM_ID = re.compile(r'<article id="(post-item-[a-z0-9]+)" class="post-listing-item">')


def _page_link(page: str, rel: str) -> str:
    match = re.search(rf'<a href="([^"]*)" rel="{rel}">', page)
    assert match is not None
    # the listing links are query-only, relative to the front page
    return "/" + html.unescape(match.group(1))


def test_next_then_prev_returns_to_first_page(member: httpx2.Client) -> None:
    # more than one page of posts
    for _ in range(26):
        _submit(member)
    first = member.get("/?sort=new").text
    first_ids = POST_ITEM_ID.findall(first)
    assert len(first_ids) == 25
    assert 'rel="prev"' not in first

    second = member.get(_page_link(first, "next")).text
    assert POST_ITEM_ID.findall(second)[0] not in first_ids
    back = member.get(_page_link(second, "prev")).text

    assert POST_ITEM_ID.findall(back) == first_ids
    assert 'rel="prev"' not in back


def test_invalid_submission_refused(member: httpx2.Client) -> None:
    response = _submit(member, title=" ", link="javascript:alert(1)", tags="a..b")

    assert response.status_code == 422
    assert "Titles can&#39;t be blank." in response.text


def test_control_characters_refused(member: httpx2.Client) -> None:
    response = _submit(member, title="nul\x00title", text="nul\x00text", tags="nul\x00tag")

    assert response.status_code == 422


def test_submit_unknown_group(member: httpx2.Client) -> None:
    response = _submit(member, group="nosuchgroup")

    assert response.status_code == 404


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


def _comment(client: httpx2.Client, post_path: str) -> str:
    # /~group/slug/title_slug
    _, group, slug, _ = post_path.split("/")
    response = client.post(f"/{group}/{slug}/comments", data={"text": "Hi", "tags": ""})
    assert response.status_code == 303
    return response.headers["location"].rpartition("#comment-")[2]


def _title_order(html: str, first: str, second: str) -> bool:
    return html.index(first) < html.index(second)


def test_activity_sort_bumps_commented_post(member: httpx2.Client) -> None:
    title_a, title_b = _title(), _title()
    path_a = _submit(member, title=title_a).headers["location"]
    _submit(member, title=title_b)

    _comment(member, path_a)

    for path in ("/", "/~anime"):
        assert _title_order(member.get(path).text, title_a, title_b)
    assert _title_order(member.get("/?sort=new").text, title_b, title_a)


def test_removed_comment_unbumps(
    member: httpx2.Client, admin_client: httpx2.Client, register: Callable[[], Member]
) -> None:
    mod = register()
    grant = admin_client.post(f"/user/{mod.username}/grants", data={"grants": ["comment.remove"]})
    assert grant.status_code == 303
    title_a, title_b = _title(), _title()
    path_a = _submit(member, title=title_a).headers["location"]
    _submit(member, title=title_b)
    comment = _comment(member, path_a)
    assert _title_order(member.get("/").text, title_a, title_b)

    group_slug = path_a.rpartition("/")[0]
    removed = mod.client.post(f"{group_slug}/comments/{comment}/mod/remove", data={"reason": ""})

    assert removed.status_code == 303
    assert _title_order(member.get("/").text, title_b, title_a)


def test_remove_returns_to_listing(
    member: httpx2.Client, admin_client: httpx2.Client, register: Callable[[], Member]
) -> None:
    holder = register()
    grant = admin_client.post(f"/user/{holder.username}/grants", data={"grants": ["post.remove"]})
    assert grant.status_code == 303
    slug = _slug(_submit(member).headers["location"])
    listing = f"/~anime?sort=new&after={slug}"

    removed = holder.client.post(
        f"/~anime/{slug}/mod/remove",
        data={"reason": ""},
        headers={"referer": f"{BASE_URL}{listing}"},
    )

    assert removed.status_code == 303
    assert removed.headers["location"] == listing


def test_comments_sort_and_count(member: httpx2.Client) -> None:
    title_a, title_b = _title(), _title()
    # no other test posts to ~sports, so earlier runs' commented posts don't fill the first page
    path_a = _submit(member, group="sports", title=title_a).headers["location"]
    _submit(member, group="sports", title=title_b)
    _comment(member, path_a)
    _comment(member, path_a)

    page = member.get("/~sports?sort=comments&period=24h").text

    assert _title_order(page, title_a, title_b)
    assert f'<a href="{path_a}#comments">2 comments</a>' in page


def test_unknown_sort_404(member: httpx2.Client) -> None:
    assert member.get("/?sort=votes").status_code == 404
    assert member.get("/~anime?period=1y").status_code == 404
