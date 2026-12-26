import re
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.groups import GroupNotFound
from endless_moe.models import Group
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from endless_moe.models.viewer import Viewer

HTMX = {"HX-Request": "true"}
ANIME = Group(id=1, path="anime", short_description="Japanese animation")
EPISODES = Group(id=2, path="anime.episodes")
MANGA = Group(id=3, path="manga", short_description="Japanese comics")


def _outline(html: str) -> list[str]:
    """Return the group list's tags and links, in order."""
    main = html[html.index("<main>") : html.index("</main>")]
    return re.findall(r'<ol class="group-list">|</ol>|<li>|</li>|<a href="/~[^>]*>[^<]*</a>', main)


def _links(html: str) -> list[str]:
    return re.findall(r'<a href="/~([^"]*)">', html)


@pytest.mark.parametrize(
    ("route", "css_class", "action", "button_class", "word"),
    [
        ("subscribe", "subscribed", "/~anime/unsubscribe", "btn", "Unsubscribe"),
        ("unsubscribe", "not-subscribed", "/~anime/subscribe", "btn btn-primary", "Subscribe"),
    ],
)
def test_toggle_htmx(
    client: TestClient,
    group_service: MagicMock,
    logged_in: Viewer,
    route: str,
    css_class: str,
    action: str,
    button_class: str,
    word: str,
) -> None:
    getattr(group_service, route).return_value = ANIME

    response = client.post(f"/~Anime/{route}", headers=HTMX)

    assert response.status_code == 200
    text = response.text.strip()
    # the returned group's path, not the one in the URL
    assert text.startswith(
        f'<form class="subscription-control {css_class}" method="post" action="{action}"'
        f' hx-post="{action}" hx-target="this" hx-swap="outerHTML"'
    )
    assert text.endswith(f'<button class="{button_class}" type="submit">{word}</button>\n</form>')
    getattr(group_service, route).assert_awaited_once_with(logged_in, "Anime")


@pytest.mark.parametrize("route", ["subscribe", "unsubscribe"])
@pytest.mark.parametrize(
    ("headers", "location"),
    [
        ({"referer": "http://testserver/groups"}, "/groups"),
        ({"referer": "http://testserver/~anime?sort=new"}, "/~anime?sort=new"),
        ({"referer": "http://evil.example/groups"}, "/~anime"),
        ({}, "/~anime"),
    ],
)
def test_toggle_no_js(
    client: TestClient,
    group_service: MagicMock,
    logged_in: Viewer,
    route: str,
    headers: dict[str, str],
    location: str,
) -> None:
    getattr(group_service, route).return_value = ANIME

    response = client.post(f"/~Anime/{route}", headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == location


@pytest.mark.parametrize("route", ["subscribe", "unsubscribe"])
def test_toggle_logged_out(client: TestClient, group_service: MagicMock, route: str) -> None:
    response = client.post(f"/~anime/{route}")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    getattr(group_service, route).assert_not_awaited()


@pytest.mark.parametrize("route", ["subscribe", "unsubscribe"])
def test_toggle_unknown_group(
    client: TestClient, group_service: MagicMock, logged_in: Viewer, route: str
) -> None:
    getattr(group_service, route).side_effect = GroupNotFound("nope")

    assert client.post(f"/~nope/{route}", headers=HTMX).status_code == 404


def test_subscribe_banned(client: TestClient, group_service: MagicMock, banned: Viewer) -> None:
    group_service.subscribe.return_value = ANIME

    assert client.post("/~anime/subscribe", headers=HTMX).status_code == 200


NEW_WEEK_FORM = {"sort": "new", "period": "7d"}


@pytest.mark.parametrize(
    ("headers", "location"),
    [
        (
            {"Referer": "http://testserver/~anime?sort=new&period=7d"},
            "/~anime?sort=new&period=7d",
        ),
        # the returned group's path, not the one in the URL
        ({}, "/~anime"),
    ],
)
def test_set_listing_default(
    client: TestClient,
    group_service: MagicMock,
    logged_in: Viewer,
    headers: dict[str, str],
    location: str,
) -> None:
    group_service.set_listing_default.return_value = ANIME

    response = client.post("/~Anime/listing-default", data=NEW_WEEK_FORM, headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == location
    group_service.set_listing_default.assert_awaited_once_with(
        logged_in, "Anime", ListingView(PostSort.NEW, ListingPeriod.WEEK)
    )


@pytest.mark.parametrize(
    "data",
    [
        {"sort": "votes", "period": "7d"},
        {"sort": "new", "period": "1y"},
        {"sort": "new"},
        {"period": "7d"},
    ],
)
def test_set_listing_default_invalid(
    client: TestClient, group_service: MagicMock, logged_in: Viewer, data: dict[str, str]
) -> None:
    assert client.post("/~anime/listing-default", data=data).status_code == 404
    group_service.set_listing_default.assert_not_awaited()


# the redirect drops the page cursor of the page the form was on
@pytest.mark.parametrize("headers", [{"Referer": "http://testserver/~anime?after=abc12"}, {}])
def test_clear_listing_default(
    client: TestClient, group_service: MagicMock, logged_in: Viewer, headers: dict[str, str]
) -> None:
    group_service.clear_listing_default.return_value = ANIME

    response = client.post("/~Anime/listing-default/clear", headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == "/~anime"
    group_service.clear_listing_default.assert_awaited_once_with(logged_in, "Anime")


LISTING_DEFAULT_ROUTES = [
    ("/listing-default", "set_listing_default"),
    ("/listing-default/clear", "clear_listing_default"),
]


@pytest.mark.parametrize(("route", "method"), LISTING_DEFAULT_ROUTES)
def test_listing_default_logged_out(
    client: TestClient, group_service: MagicMock, route: str, method: str
) -> None:
    response = client.post(f"/~anime{route}", data=NEW_WEEK_FORM)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    getattr(group_service, method).assert_not_awaited()


@pytest.mark.parametrize(("route", "method"), LISTING_DEFAULT_ROUTES)
def test_listing_default_unknown_group(
    client: TestClient, group_service: MagicMock, logged_in: Viewer, route: str, method: str
) -> None:
    getattr(group_service, method).side_effect = GroupNotFound("nope")

    assert client.post(f"/~nope{route}", data=NEW_WEEK_FORM).status_code == 404


@pytest.mark.parametrize(("route", "method"), LISTING_DEFAULT_ROUTES)
def test_listing_default_banned(
    client: TestClient, group_service: MagicMock, banned: Viewer, route: str, method: str
) -> None:
    getattr(group_service, method).return_value = ANIME

    response = client.post(f"/~anime{route}", data=NEW_WEEK_FORM)

    assert response.headers["location"] == "/~anime"
    getattr(group_service, method).assert_awaited_once()


def test_groups_page_logged_out(client: TestClient, post_service: MagicMock) -> None:
    post_service.groups.return_value = [ANIME, EPISODES, MANGA]

    response = client.get("/groups")

    assert response.status_code == 200
    assert '<h1 class="heading-main">Groups</h1>' in response.text
    assert _outline(response.text) == [
        '<ol class="group-list">',
        "<li>",
        '<a href="/~anime">~anime</a>',
        '<ol class="group-list">',
        "<li>",
        '<a href="/~anime.episodes">~anime.episodes</a>',
        "</li>",
        "</ol>",
        "</li>",
        "<li>",
        '<a href="/~manga">~manga</a>',
        "</li>",
        "</ol>",
    ]
    assert '<p class="group-description">Japanese animation</p>' in response.text
    # ~anime.episodes has none
    assert response.text.count("group-description") == 2
    assert "subscription-control" not in response.text


def test_groups_page_logged_in(
    client: TestClient, post_service: MagicMock, group_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.groups.return_value = [ANIME, EPISODES, MANGA]
    group_service.subscribed_paths.return_value = frozenset({"anime"})

    text = client.get("/groups").text

    assert re.findall(
        r'<form class="subscription-control ([^"]*)" method="post" action="([^"]*)"', text
    ) == [
        ("subscribed", "/~anime/unsubscribe"),
        ("not-subscribed", "/~anime.episodes/subscribe"),
        ("not-subscribed", "/~manga/subscribe"),
    ]
    assert re.findall(r">((?:Uns|S)ubscribe)</button>", text) == [
        "Unsubscribe",
        "Subscribe",
        "Subscribe",
    ]
    # each toggle comes before its group's link
    assert re.search(r'</form>\s*<a href="/~anime">~anime</a>', text)


def test_groups_page_order_and_missing_parent(client: TestClient, post_service: MagicMock) -> None:
    # an order a collation that skips punctuation can give; ~a.b and ~z have no group
    paths = ["a", "ab", "a.b.c", "a.b.c.d", "a_c", "z.y"]
    post_service.groups.return_value = [Group(id=n, path=path) for n, path in enumerate(paths, 1)]

    text = client.get("/groups").text

    assert _links(text) == ["a", "a.b.c", "a.b.c.d", "a_c", "ab", "z.y"]
    depth = 0
    depths = []
    for tag in _outline(text):
        depth += {'<ol class="group-list">': 1, "</ol>": -1}.get(tag, 0)
        if tag.startswith("<a"):
            depths.append(depth)
    assert depths == [1, 2, 3, 1, 1, 1]


def test_groups_page_empty(client: TestClient) -> None:
    text = client.get("/groups").text

    assert "No groups yet." in text
    assert "group-list" not in text
