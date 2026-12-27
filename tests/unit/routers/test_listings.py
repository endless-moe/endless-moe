import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.groups import GroupNotFound
from endless_moe.data.posts import PostNotFound, PostPage
from endless_moe.models import Group, Post, User
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Preferences, Viewer, ViewerBan
from endless_moe.services.mod_notes import ModNoteSummary
from endless_moe.services.posts import (
    GroupListing,
)
from endless_moe.services.reports import ItemReports
from tests.unit.routers.pages import (
    ITEM_START,
    LISTING_BACK,
    listing_row,
    page_header,
)


def test_front_page_empty(client: TestClient, post_service: MagicMock) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert "No posts yet." in response.text
    post_service.front_page.assert_awaited_once_with(
        None, None, PostSort.ACTIVITY, ListingPeriod.ALL, None
    )


def test_front_page_link_post(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post(link="https://www.example.com/news", tags=["spoilers.cross game", "season 2"])
    post_service.front_page.return_value = PostPage([post], None)

    text = client.get("/").text

    assert '<a href="https://www.example.com/news" rel="nofollow ugc">' in text
    assert "(example.com)" in text
    assert f'href="{post.url_path}"' in text
    assert '<a href="/~anime">~anime</a>' in text
    assert "<li>spoilers.cross game</li>" in text
    assert "<li>season 2</li>" in text
    assert "MyUser" in text
    assert 'datetime="2026-10-18T12:00:00+00:00"' in text


def test_front_page_text_post_links_to_post(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post()
    post_service.front_page.return_value = PostPage([post], None)

    text = client.get("/").text

    assert f'<a href="{post.url_path}">NGNL season 2 announced</a>' in text
    assert "nofollow" not in text


def test_front_page_sort_and_period(client: TestClient, post_service: MagicMock) -> None:
    client.get("/?sort=comments&period=3d")

    post_service.front_page.assert_awaited_once_with(
        None, None, PostSort.COMMENTS, ListingPeriod.THREE_DAYS, None
    )


def test_group_page_sort_and_period(client: TestClient, post_service: MagicMock) -> None:
    client.get("/~anime?sort=old")

    post_service.group_page.assert_awaited_once_with(
        "anime", None, None, ListingView(PostSort.OLD, ListingPeriod.ALL), None, all_subgroups=False
    )


def test_group_page_period_alone(client: TestClient, post_service: MagicMock) -> None:
    client.get("/~anime?period=3d")

    post_service.group_page.assert_awaited_once_with(
        "anime",
        None,
        None,
        ListingView(PostSort.ACTIVITY, ListingPeriod.THREE_DAYS),
        None,
        all_subgroups=False,
    )


NEW_WEEK = ListingView(PostSort.NEW, ListingPeriod.WEEK)


@pytest.fixture
def home_new_week(logged_in: Viewer, auth: MagicMock) -> Viewer:
    """Log in MyUser with new, 7 days as their home default."""
    user = replace(
        logged_in,
        preferences=Preferences(home_sort=NEW_WEEK.sort, home_period=NEW_WEEK.period),
    )
    auth.current_user.return_value = user
    return user


@pytest.mark.parametrize(
    ("query", "sort", "period"),
    [
        ("", PostSort.NEW, ListingPeriod.WEEK),
        # one of the two in the URL sets aside the whole default
        ("?sort=comments", PostSort.COMMENTS, ListingPeriod.ALL),
        ("?period=3d", PostSort.ACTIVITY, ListingPeriod.THREE_DAYS),
    ],
)
def test_front_page_home_default(
    client: TestClient,
    post_service: MagicMock,
    home_new_week: Viewer,
    query: str,
    sort: PostSort,
    period: ListingPeriod,
) -> None:
    client.get(f"/{query}")

    post_service.front_page.assert_awaited_once_with(None, None, sort, period, home_new_week)


def _group_listing(
    view: ListingView,
    default_view: ListingView,
    *,
    has_own_default: bool = False,
    page: PostPage | None = None,
    has_subgroups: bool = False,
) -> GroupListing:
    return GroupListing(
        Group(id=1, path="anime"),
        page or PostPage([], None),
        has_subgroups=has_subgroups,
        view=view,
        default_view=default_view,
        has_own_default=has_own_default,
    )


def test_listing_links_activity_over_default(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post_service.group_page.return_value = _group_listing(
        ListingView(), NEW_WEEK, page=PostPage([make_post()], "p2"), has_subgroups=True
    )

    text = client.get("/~anime?sort=activity").text

    assert '<a href="?sort=activity" aria-current="page">Activity</a>' in text
    assert '<a href="?sort=activity" aria-current="page">All time</a>' in text
    assert '<a href="?sort=new">New</a>' in text
    assert '<a href="?period=7d">7 days</a>' in text
    assert '<a href="?sort=activity&amp;after=p2" rel="next">' in text
    assert '<a href="?sort=activity" aria-current="page">Subscribed</a>' in text
    assert '<a href="?sort=activity&amp;all_subgroups=1">All</a>' in text


def test_listing_links_on_bare_url_with_default(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post_service.group_page.return_value = _group_listing(
        NEW_WEEK, NEW_WEEK, page=PostPage([make_post()], "p2")
    )

    text = client.get("/~anime").text

    assert '<a href="?period=7d">Activity</a>' in text
    assert '<a href="?sort=new">All time</a>' in text
    assert '<a href="?sort=new&amp;period=7d" aria-current="page">New</a>' in text
    assert '<a href="?sort=new&amp;period=7d" aria-current="page">7 days</a>' in text
    assert '<a href="?sort=new&amp;period=7d&amp;after=p2" rel="next">' in text


def test_front_page_links_activity_over_default(client: TestClient, home_new_week: Viewer) -> None:
    text = client.get("/?sort=activity").text

    assert '<a href="?sort=activity" aria-current="page">Activity</a>' in text


def _default_forms(html: str) -> list[tuple[str, dict[str, str], str]]:
    """Return the action, hidden fields and button text of each listing default form."""
    main = html[html.index("<main>") : html.index("</main>")]
    return [
        (
            action,
            dict(re.findall(r'<input type="hidden" name="([^"]*)" value="([^"]*)">', body)),
            label,
        )
        for action, body, label in re.findall(
            r'<form method="post" action="([^"]*)">(.*?)'
            r'<button class="btn-link" type="submit">([^<]*)</button>',
            main,
            re.DOTALL,
        )
    ]


SET_ANIME = (
    "/~anime/listing-default",
    {"sort": "old", "period": "3d"},
    "Set as default",
)


CLEAR_ANIME: tuple[str, dict[str, str], str] = (
    "/~anime/listing-default/clear",
    {},
    "Clear default",
)


@pytest.mark.parametrize(
    ("query", "view", "has_own_default", "forms"),
    [
        (
            "?sort=old&period=3d",
            ListingView(PostSort.OLD, ListingPeriod.THREE_DAYS),
            False,
            [SET_ANIME],
        ),
        (
            "?sort=old&period=3d",
            ListingView(PostSort.OLD, ListingPeriod.THREE_DAYS),
            True,
            [SET_ANIME, CLEAR_ANIME],
        ),
        ("", NEW_WEEK, True, [CLEAR_ANIME]),
        ("", NEW_WEEK, False, []),
    ],
)
def test_group_page_default_buttons(
    client: TestClient,
    post_service: MagicMock,
    logged_in: Viewer,
    query: str,
    view: ListingView,
    has_own_default: bool,
    forms: list[tuple[str, dict[str, str], str]],
) -> None:
    post_service.group_page.return_value = _group_listing(
        view, NEW_WEEK, has_own_default=has_own_default
    )

    text = client.get(f"/~anime{query}").text

    assert _default_forms(text) == forms


def test_front_page_default_button(client: TestClient, home_new_week: Viewer) -> None:
    assert _default_forms(client.get("/?sort=old&period=3d").text) == [
        (
            "/preferences/account",
            {"home_sort": "old", "home_period": "3d", "next": "/?sort=old&amp;period=3d"},
            "Set as default",
        )
    ]
    assert _default_forms(client.get("/").text) == []


@pytest.mark.parametrize("path", ["/", "/~anime"])
def test_default_button_logged_out(client: TestClient, path: str) -> None:
    text = client.get(f"{path}?sort=old").text

    assert "listing-default" not in text
    assert "Set as default" not in text


@pytest.mark.parametrize("path", ["/", "/~anime"])
@pytest.mark.parametrize("query", ["sort=votes", "period=1y", "sort="])
def test_listing_unknown_sort_or_period_404(
    client: TestClient, post_service: MagicMock, path: str, query: str
) -> None:
    response = client.get(f"{path}?{query}")

    assert response.status_code == 404
    post_service.front_page.assert_not_awaited()
    post_service.group_page.assert_not_awaited()


def test_listing_next_link_keeps_params(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.front_page.return_value = PostPage([make_post()], "p2")

    text = client.get("/?sort=comments&period=7d").text

    match = re.search(r'<a href="([^"]*)" rel="next">', text)
    assert match is not None
    assert match.group(1) == "?sort=comments&amp;period=7d&amp;after=p2"
    assert re.search(r'href="\?after=p2" rel="next"', client.get("/").text)


def test_listing_prev_link_keeps_params(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.front_page.return_value = PostPage([make_post()], "p3", prev_before="p2")

    text = client.get("/?sort=comments&period=7d&after=p1").text

    assert (
        '<nav class="pagination"><a href="?sort=comments&amp;period=7d&amp;before=p2" rel="prev">'
        'Prev</a><a href="?sort=comments&amp;period=7d&amp;after=p3" rel="next">Next</a></nav>'
    ) in text


def test_listing_prev_without_next(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.group_page.return_value = GroupListing(
        Group(id=1, path="anime"),
        PostPage([make_post()], None, prev_before="p2"),
        has_subgroups=False,
        view=ListingView(PostSort.NEW, ListingPeriod.ALL),
    )

    text = client.get("/~anime?sort=new&after=p1").text

    assert (
        '<nav class="pagination"><a href="?sort=new&amp;before=p2" rel="prev">Prev</a></nav>'
    ) in text
    assert 'rel="next"' not in text


def test_listing_first_page_without_prev(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.front_page.return_value = PostPage([make_post()], "p2")

    text = client.get("/").text

    assert 'rel="prev"' not in text
    assert '<nav class="pagination"><a href="?after=p2" rel="next">Next</a></nav>' in text


def test_listing_without_pages_has_no_pagination(client: TestClient) -> None:
    assert 'class="pagination"' not in client.get("/").text


def test_front_page_before(client: TestClient, post_service: MagicMock) -> None:
    client.get("/?sort=old&period=3d&before=xyz789")

    post_service.front_page.assert_awaited_once_with(
        None, "xyz789", PostSort.OLD, ListingPeriod.THREE_DAYS, None
    )


def test_group_page_before(client: TestClient, post_service: MagicMock) -> None:
    client.get("/~anime?before=xyz789")

    post_service.group_page.assert_awaited_once_with(
        "anime", None, "xyz789", None, None, all_subgroups=False
    )


@pytest.mark.parametrize("path", ["/", "/~anime"])
def test_listing_both_cursors_404(client: TestClient, post_service: MagicMock, path: str) -> None:
    response = client.get(f"{path}?after=p1&before=p2")

    assert response.status_code == 404
    post_service.front_page.assert_not_awaited()
    post_service.group_page.assert_not_awaited()


def test_unknown_before_not_found(client: TestClient, post_service: MagicMock) -> None:
    post_service.front_page.side_effect = PostNotFound("gone")

    assert client.get("/?before=gone").status_code == 404


def test_listing_sort_links(client: TestClient) -> None:
    text = client.get("/?period=3d").text

    assert '<a href="?period=3d" aria-current="page">Activity</a>' in text
    assert '<a href="?sort=new&amp;period=3d">New</a>' in text
    assert '<a href="?sort=old&amp;period=3d">Old</a>' in text
    assert '<a href="?sort=comments&amp;period=3d">Comments</a>' in text


def test_listing_period_links(client: TestClient) -> None:
    text = client.get("/?sort=new").text

    assert '<a href="?sort=new">All time</a>' not in text
    assert '<a href="?sort=new" aria-current="page">All time</a>' in text
    assert '<a href="?sort=new&amp;period=24h">24 hours</a>' in text
    assert '<a href="?sort=new&amp;period=3d">3 days</a>' in text
    assert '<a href="?sort=new&amp;period=7d">7 days</a>' in text
    assert '<a href="?sort=new" aria-current="page">New</a>' in text


def test_listing_period_link_to_all(client: TestClient) -> None:
    text = client.get("/?sort=new&period=3d").text

    assert '<a href="?sort=new">All time</a>' in text
    assert '<a href="?sort=new&amp;period=3d" aria-current="page">3 days</a>' in text


@pytest.mark.parametrize(("count", "label"), [(1, "1 comment"), (3, "3 comments")])
def test_listing_comment_count(
    client: TestClient,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    count: int,
    label: str,
) -> None:
    post = make_post(comment_count=count)
    post_service.front_page.return_value = PostPage([post], None)

    text = client.get("/").text

    assert f'<a href="{post.url_path}#comments">{label}</a>' in text


def test_listing_new_comment_count(
    client: TestClient,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post(comment_count=12)
    post_service.front_page.return_value = PostPage([post], None, {post.id: 3})

    text = client.get("/").text

    new_label = '<span class="post-new-comments">(3 new)</span>'
    assert f'<a href="{post.url_path}#comments">12 comments {new_label}</a>' in text
    post_service.front_page.assert_awaited_once_with(
        None, None, PostSort.ACTIVITY, ListingPeriod.ALL, logged_in
    )


def test_listing_no_new_comment_entry(
    client: TestClient,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post(comment_count=12)
    post_service.front_page.return_value = PostPage([post], None, {post.id + 1: 3})

    text = client.get("/").text

    assert f'<a href="{post.url_path}#comments">12 comments</a>' in text
    assert "new)" not in text


def test_group_page_passes_viewer(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    client.get("/~anime")

    post_service.group_page.assert_awaited_once_with(
        "anime", None, None, None, logged_in, all_subgroups=False
    )


@pytest.mark.parametrize(
    ("query", "copy"),
    [("period=3d", "No posts in this period."), ("period=all", "No posts yet.")],
)
def test_listing_empty_copy(client: TestClient, query: str, copy: str) -> None:
    assert copy in client.get(f"/?{query}").text


def test_front_page_without_subscriptions(client: TestClient, logged_in: Viewer) -> None:
    for path in ("/", "/?period=3d"):
        text = client.get(path).text

        assert "You aren't subscribed to any groups." in text
        assert '<a href="/groups">Browse groups</a>' in text
        assert "No posts" not in text


def test_front_page_empty_with_subscriptions(
    client: TestClient, group_service: MagicMock, logged_in: Viewer
) -> None:
    group_service.subscribed_paths.return_value = frozenset({"anime"})

    text = client.get("/").text

    assert "No posts yet." in text
    assert "subscribed to any groups" not in text


def test_group_page_empty_without_subscriptions(client: TestClient, logged_in: Viewer) -> None:
    text = client.get("/~anime").text

    assert "No posts yet." in text
    assert "subscribed to any groups" not in text


def test_front_page_after(client: TestClient, post_service: MagicMock) -> None:
    client.get("/?after=xyz789")

    post_service.front_page.assert_awaited_once_with(
        "xyz789", None, PostSort.ACTIVITY, ListingPeriod.ALL, None
    )


def test_next_page_link(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.front_page.return_value = PostPage([make_post()], "abc123")

    assert 'href="?after=abc123"' in client.get("/").text


def test_no_next_link_on_last_page(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.front_page.return_value = PostPage([make_post()], None)

    assert "?after=" not in client.get("/").text


def test_unknown_after_not_found(client: TestClient, post_service: MagicMock) -> None:
    post_service.front_page.side_effect = PostNotFound("gone")

    response = client.get("/?after=gone")

    assert response.status_code == 404
    assert "404 Not Found" in response.text


def test_title_escaped(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.front_page.return_value = PostPage([make_post(title="<script>x</script>")], None)

    text = client.get("/").text

    assert "<script>x</script>" not in text
    assert "&lt;script&gt;x&lt;/script&gt;" in text


def test_group_page(client: TestClient, post_service: MagicMock) -> None:
    response = client.get("/~anime")

    assert response.status_code == 200
    assert '<h1 class="heading-main heading-main-in-header">~anime</h1>' in response.text
    assert "<title>~anime - endless.moe</title>" in response.text
    assert "Japanese animation" in response.text
    post_service.group_page.assert_awaited_once_with(
        "anime", None, None, None, None, all_subgroups=False
    )


def _group_info(html: str) -> str:
    """Return the sidebar's group section."""
    section = html[html.index('<section class="group-info">') :]
    return section[: section.index("</section>")]


def test_group_page_sidebar_logged_out(client: TestClient) -> None:
    text = client.get("/~anime").text

    assert '<aside id="sidebar" popover>' in text
    info = _group_info(text)
    assert "<h2>~anime</h2>" in info
    assert '<p class="group-description">Japanese animation</p>' in info
    assert '<a href="/groups">Browse groups</a>' in info
    assert "subscription-control" not in text
    assert "Japanese animation" not in text[: text.index("</main>")]


@pytest.mark.parametrize(
    ("subscribed", "css_class", "action", "word"),
    [
        (frozenset({"anime"}), "subscribed", "/~anime/unsubscribe", "Unsubscribe"),
        # subscriptions cover exact groups
        (frozenset({"anime.episodes"}), "not-subscribed", "/~anime/subscribe", "Subscribe"),
    ],
)
def test_group_page_sidebar_logged_in(
    client: TestClient,
    group_service: MagicMock,
    logged_in: Viewer,
    subscribed: frozenset[str],
    css_class: str,
    action: str,
    word: str,
) -> None:
    group_service.subscribed_paths.return_value = subscribed

    text = client.get("/~anime").text

    info = _group_info(text)
    assert f'<form class="subscription-control {css_class}" method="post" action="{action}"' in info
    assert f'type="submit">{word}</button>' in info
    assert "Browse groups" not in info
    assert text.count("Japanese animation") == 1


def test_group_page_sidebar_without_description(
    client: TestClient, post_service: MagicMock
) -> None:
    post_service.group_page.return_value = GroupListing(
        Group(id=1, path="anime"), PostPage([], None), has_subgroups=False
    )

    text = client.get("/~anime").text

    assert "<h2>~anime</h2>" in _group_info(text)
    assert "group-description" not in text


def test_front_page_without_group_info(client: TestClient, logged_in: Viewer) -> None:
    assert "group-info" not in client.get("/").text


def test_group_page_after(client: TestClient, post_service: MagicMock) -> None:
    client.get("/~anime?after=xyz789")

    post_service.group_page.assert_awaited_once_with(
        "anime", "xyz789", None, None, None, all_subgroups=False
    )


def test_group_page_all_subgroups(client: TestClient, post_service: MagicMock) -> None:
    client.get("/~anime?all_subgroups=1")

    post_service.group_page.assert_awaited_once_with(
        "anime", None, None, None, None, all_subgroups=True
    )


@pytest.mark.parametrize("value", ["yes", "0", ""])
def test_group_page_unknown_all_subgroups_404(
    client: TestClient, post_service: MagicMock, value: str
) -> None:
    assert client.get(f"/~anime?all_subgroups={value}").status_code == 404
    post_service.group_page.assert_not_awaited()


def test_front_page_ignores_all_subgroups(client: TestClient) -> None:
    response = client.get("/?all_subgroups=1")

    assert response.status_code == 200
    assert not re.search(r'href="[^"]*all_subgroups', response.text)


@pytest.mark.parametrize(
    ("query", "view", "subscribed", "every"),
    [
        (
            "",
            ListingView(),
            '<a href="?" aria-current="page">Subscribed</a>',
            '<a href="?all_subgroups=1">All</a>',
        ),
        (
            "?all_subgroups=1",
            ListingView(),
            '<a href="?">Subscribed</a>',
            '<a href="?all_subgroups=1" aria-current="page">All</a>',
        ),
        # the page cursor belongs to the listing being left
        (
            "?sort=new&period=3d&after=p1",
            ListingView(PostSort.NEW, ListingPeriod.THREE_DAYS),
            '<a href="?sort=new&amp;period=3d" aria-current="page">Subscribed</a>',
            '<a href="?sort=new&amp;period=3d&amp;all_subgroups=1">All</a>',
        ),
        (
            "?sort=new&all_subgroups=1",
            ListingView(PostSort.NEW, ListingPeriod.ALL),
            '<a href="?sort=new">Subscribed</a>',
            '<a href="?sort=new&amp;all_subgroups=1" aria-current="page">All</a>',
        ),
    ],
)
def test_group_page_subgroups_links(
    client: TestClient,
    post_service: MagicMock,
    logged_in: Viewer,
    query: str,
    view: ListingView,
    subscribed: str,
    every: str,
) -> None:
    post_service.group_page.return_value = GroupListing(
        Group(id=1, path="anime"), PostPage([], None), has_subgroups=True, view=view
    )

    text = client.get(f"/~anime{query}").text

    assert subscribed in text
    assert every in text


@pytest.mark.parametrize("query", ["", "?all_subgroups=1"])
def test_group_page_without_subgroups_links(
    client: TestClient, logged_in: Viewer, query: str
) -> None:
    assert "listing-subgroups" not in client.get(f"/~anime{query}").text


def test_group_page_links_keep_all_subgroups(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post_service.group_page.return_value = GroupListing(
        Group(id=1, path="anime"),
        PostPage([make_post()], "p3", prev_before="p2"),
        has_subgroups=True,
        view=ListingView(PostSort.NEW, ListingPeriod.ALL),
    )

    text = client.get("/~anime?sort=new&after=p1&all_subgroups=1").text

    controls = text[text.index('<nav class="listing-controls"') :]
    hrefs = re.findall(r'href="([^"]*)"', controls[: controls.index("</nav>")])
    pages = text[text.index('<nav class="pagination"') :]
    hrefs += re.findall(r'href="([^"]*)"', pages[: pages.index("</nav>")])
    # the Subscribed link
    hrefs.remove("?sort=new")
    # four sorts, four periods, All, Prev and Next
    assert len(hrefs) == 11
    assert all("all_subgroups=1" in href for href in hrefs)


def test_group_page_redirects_to_canonical_case(client: TestClient) -> None:
    response = client.get("/~Anime")

    assert response.status_code == 301
    assert response.headers["location"] == "/~anime"


def test_group_page_redirect_keeps_query(client: TestClient) -> None:
    response = client.get("/~Anime?sort=new&period=3d&after=p2")

    assert response.status_code == 301
    assert response.headers["location"] == "/~anime?sort=new&period=3d&after=p2"


@pytest.mark.parametrize("error", [GroupNotFound("nope"), PostNotFound("gone")])
def test_group_page_not_found(
    client: TestClient, post_service: MagicMock, error: Exception
) -> None:
    post_service.group_page.side_effect = error

    assert client.get("/~nope").status_code == 404


def test_author_linked_logged_in(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, make_post: Callable[..., Post]
) -> None:
    post_service.front_page.return_value = PostPage([make_post()], None)

    assert '<a class="post-author" href="/user/MyUser">MyUser</a>' in client.get("/").text


def test_author_not_linked_logged_out(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.front_page.return_value = PostPage([make_post()], None)

    text = client.get("/").text

    assert '<span class="post-author">MyUser</span>' in text
    assert "/user/" not in text


def test_sidebar_username_links_to_user_page(client: TestClient, logged_in: Viewer) -> None:
    text = client.get("/").text

    assert '<a class="logged-in-user-username" href="/user/MyUser">MyUser</a>' in text


def test_front_page_sidebar_logged_out(client: TestClient) -> None:
    text = client.get("/").text

    sidebar = text[text.index('<aside id="sidebar" popover>') : text.index("</aside>")]
    assert '<a href="/groups">Browse groups</a>' in sidebar
    assert "sidebar-subscriptions" not in text


def test_front_page_browse_groups_logged_in(
    client: TestClient, group_service: MagicMock, logged_in: Viewer
) -> None:
    group_service.subscribed_paths.return_value = frozenset({"anime"})

    text = client.get("/").text

    assert text.count("Browse groups") == 1
    section = text[text.index('<details class="sidebar-subscriptions" open>') :]
    assert "Browse groups" in section[: section.index("</details>")]


DELETED_AT = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)


def _admin_deleted_post(make_post: Callable[..., Post], *, admin: bool = True) -> Post:
    post = make_post(title="Secret title", text="x", tags=["secret-tag"])
    post.user_id = 7
    post.deleted_at = DELETED_AT
    post.admin_deleted = admin
    return post


def test_post_by_deleted_user(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post()
    post.user = User(id=7, username=None, deleted_at=DELETED_AT)
    post_service.front_page.return_value = PostPage([post], None)

    assert '<span class="post-author">[deleted]</span>' in client.get("/").text
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None
    )
    text = client.get("/").text
    assert '<span class="post-author">[deleted user]</span>' in text
    assert 'class="post-author" href=' not in text


def test_post_edited_marker_in_listing(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post()
    post.edited_at = datetime(2026, 10, 18, 13, 0, tzinfo=UTC)
    post_service.front_page.return_value = PostPage([post], None)

    assert "(edited <time" in client.get("/").text


def _listed(
    client: TestClient,
    post_service: MagicMock,
    post: Post,
) -> str:
    post_service.front_page.return_value = PostPage([post], None)
    return client.get("/").text


def test_listing_preview_uncut(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post(text="short")
    post.excerpt = "short"

    text = _listed(client, post_service, post)

    assert '<p class="post-preview">short</p>' in text
    assert '<details class="post-preview' not in text


def test_listing_preview_cut(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post(text="long text")
    post.excerpt = "The start of a long text…"

    text = _listed(client, post_service, post)

    assert '<details class="post-preview"' in text
    assert 'hx-get="/~anime/abc123/_body"' in text
    assert 'hx-trigger="toggle once"' in text
    assert "<summary>The start of a long text…</summary>" in text
    assert f'<div class="post-preview-body"><a href="{post.url_path}">View post</a></div>' in text


@pytest.mark.parametrize("excerpt", ["short", "The start of a long text…"])
def test_listing_preview_spoiler_gate(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], excerpt: str
) -> None:
    post = make_post(text="x", tags=["spoiler.frieren"])
    post.user_id = 7
    post.excerpt = excerpt

    text = _listed(client, post_service, post)

    assert '<details class="post-preview concealed"' in text
    assert '<span class="concealed-label">Spoiler: frieren</span>' in text
    assert 'hx-get="/~anime/abc123/_body"' in text
    assert excerpt not in text


def test_listing_preview_nsfw_gate(
    client: TestClient,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    auth: MagicMock,
) -> None:
    other = Viewer(id=8, username="Other", is_admin=False, grants=frozenset(), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = other
    post = make_post(text="x", tags=["nsfw"])
    post.user_id = 7
    post.excerpt = "short"

    text = _listed(client, post_service, post)

    assert '<details class="post-preview concealed concealed-nsfw"' in text
    assert "short" not in text


def test_listing_preview_author_sees_own_spoiler_excerpt(
    client: TestClient,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post(text="x", tags=["spoiler.frieren"])
    post.user_id = logged_in.id
    post.excerpt = "short"

    text = _listed(client, post_service, post)

    assert '<p class="post-preview">short</p>' in text
    assert "concealed-label" not in text


def test_listing_preview_inline_spoiler_placeholder(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post(text="Hello ||secret|| world")
    post.excerpt = "Hello [spoiler] world"

    text = _listed(client, post_service, post)

    assert '<p class="post-preview">Hello [spoiler] world</p>' in text
    assert "secret" not in text


def test_listing_preview_absent_without_text(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post(link="https://example.com/")

    text = _listed(client, post_service, post)

    assert "post-preview" not in text


def test_listing_preview_absent_for_hidden_deleted_post(
    client: TestClient,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = _admin_deleted_post(make_post)
    post.excerpt = "Secret excerpt"

    text = _listed(client, post_service, post)

    assert "post-preview" not in text
    assert "Secret excerpt" not in text


def _log_in_holder(client: TestClient, auth: MagicMock, *grants: Grant, user_id: int = 9) -> Viewer:
    user = Viewer(id=user_id, username="Helper", is_admin=False, grants=frozenset(grants), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


@pytest.mark.parametrize(
    ("is_admin", "grants", "shown"),
    [(True, (), True), (False, (Grant.EDIT_TAGS,), True), (False, (), False)],
)
def test_mod_tools_link(
    client: TestClient, auth: MagicMock, is_admin: bool, grants: tuple[Grant, ...], shown: bool
) -> None:
    user = Viewer(id=9, username="Someone", is_admin=is_admin, grants=frozenset(grants), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user

    text = client.get("/").text

    assert ('<a href="/mod">Mod tools</a>' in text) is shown


def test_mod_tools_link_hidden_for_banned_holder(client: TestClient, auth: MagicMock) -> None:
    user = Viewer(
        id=9,
        username="Someone",
        is_admin=True,
        grants=frozenset({Grant.ALL}),
        ban=ViewerBan(id=1, expires_at=None),
    )
    client.cookies.set("session", "token")
    auth.current_user.return_value = user

    assert 'href="/mod"' not in client.get("/").text


def test_ban_notice_for_banned_user(client: TestClient, banned: Viewer) -> None:
    text = client.get("/").text

    notice = text[text.index('<div class="ban-notice" role="status">') :]
    assert notice.index("Your account is banned permanently.") < notice.index("</div>")
    # the notice sits at the top of <main>
    assert text.index("<main>") < text.index('class="ban-notice"') < text.index("</main>")
    assert "sidebar-submit" not in text
    assert '<a class="sidebar-modmail" href="/messages/mods">Message the moderators</a>' in text


def test_ban_notice_links_conversation(
    client: TestClient, banned: Viewer, ban_service: MagicMock
) -> None:
    ban_service.conversation_slug.return_value = "convaaaa"

    text = client.get("/").text

    notice = text[text.index('<div class="ban-notice" role="status">') :]
    link = '<a href="/messages/convaaaa">Conversation with the moderators</a>'
    assert notice.index(link) < notice.index("</div>")
    ban_service.conversation_slug.assert_awaited_once_with(banned)


def test_no_ban_notice_for_others(client: TestClient, logged_in: Viewer) -> None:
    assert "ban-notice" not in client.get("/").text


def test_no_ban_notice_logged_out(client: TestClient) -> None:
    assert "ban-notice" not in client.get("/").text


# notes about users

NOTE_AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


def _authored(post: Post, user_id: int, username: str) -> Post:
    post.user_id = user_id
    post.user = User(id=user_id, username=username)
    return post


def test_front_page_note_badges(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    mod_note_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    holder = _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    first = _authored(make_post(slug="aaa111"), 7, "MyUser")
    second = _authored(make_post(slug="bbb222"), 8, "Other")
    post_service.front_page.return_value = PostPage([first, second], None)
    mod_note_service.summaries.return_value = {
        7: ModNoteSummary(3, "spam_warning", "Spam warning", "links to spam", NOTE_AT)
    }

    text = client.get("/").text

    mod_note_service.summaries.assert_awaited_once_with(holder, {7, 8})
    badge = text[text.index('<span id="mod-note-badge-post-aaa111"') :]
    badge = badge[: badge.index("</a>")]
    assert 'class="mod-note-badge mod-note-spam_warning" href="/mod/notes/MyUser"' in badge
    assert 'title="Spam warning: links to spam · ' in badge
    assert ">links to spam" in badge
    assert '<span class="mod-note-badge-more">+2</span>' in badge
    # no notes: the slot is there, empty
    assert '<span id="mod-note-badge-post-bbb222" class="mod-note-badge-slot"></span>' in text


def test_group_page_mod_note_summaries(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    mod_note_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    holder = _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    group = Group(id=1, path="anime", short_description="Japanese animation")
    post_service.group_page.return_value = GroupListing(
        group, PostPage([_authored(make_post(), 8, "B")], None), has_subgroups=False
    )

    client.get("/~anime")

    mod_note_service.summaries.assert_awaited_once_with(holder, {8})


def test_note_badge_label_without_text(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    mod_note_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    post_service.front_page.return_value = PostPage([_authored(make_post(), 8, "B")], None)
    mod_note_service.summaries.return_value = {8: ModNoteSummary(1, "ban", "Ban", None, NOTE_AT)}

    text = client.get("/").text

    assert 'class="mod-note-badge mod-note-ban" href="/mod/notes/B"' in text
    assert 'title="Ban · ' in text
    assert ">Ban</a>" in text
    assert "mod-note-badge-more" not in text


def _distinguished_post(
    make_post: Callable[..., Post], value: str = "moderator", **overrides: object
) -> Post:
    post = make_post(**overrides)
    post.user_id = 7
    post.distinguished_as = value
    return post


def test_listing_label_only(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.front_page.return_value = PostPage([_distinguished_post(make_post, "admin")], None)

    text = client.get("/").text

    assert '<span class="official-label official-admin">Admin</span>' in text
    assert '<article id="post-item-abc123" class="post-listing-item">' in text
    assert "official official-" not in text


def test_group_page_header_context(client: TestClient, post_service: MagicMock) -> None:
    header = page_header(client.get("/~anime").text)

    assert '<div class="site-header-context"><a href="/~anime">~anime</a></div>' in header


def test_nested_group_page_header_context(client: TestClient, post_service: MagicMock) -> None:
    post_service.group_page.return_value = GroupListing(
        Group(id=2, path="anime.episodes"), PostPage([], None), has_subgroups=False
    )

    header = page_header(client.get("/~anime.episodes").text)

    assert (
        '<div class="site-header-context"><a href="/~anime">~anime</a>.'
        '<a href="/~anime.episodes">episodes</a></div>'
    ) in header


def test_front_page_header_context_empty(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.front_page.return_value = PostPage([make_post()], None)

    text = client.get("/").text

    assert '<div class="site-header-context"></div>' in page_header(text)
    # listings keep the group in post meta
    assert '<a href="/~anime">~anime</a>' in text.split("</header>", 1)[1]


def test_listing_actions_logged_out(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post(text="body")

    row = listing_row(client, post_service, post)

    assert f'<a class="permalink" href="{post.url_path}">Link</a>' in row
    assert 'hx-get="/~anime/abc123/_source"' in row
    assert "<form" not in row
    assert "post-mod-menu" not in row
    assert "View post" not in row


def test_listing_actions_author(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post(text="body")
    post.user_id = logged_in.id

    row = listing_row(client, post_service, post)

    assert '<details class="delete-control" name="actions-post-abc123">' in row
    assert '<details class="tags-control" name="actions-post-abc123">' in row
    assert 'id="tags-form-post-abc123"' in row
    # title and text stay an edit on the post page
    assert "edit-control" not in row
    assert "/edit" not in row
    # delete, tags, Bookmark and Ignore; their routes read the listing out of Referer
    assert row.count("<form") == 4
    assert 'name="back"' not in row


def test_listing_actions_holder(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    report_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    viewer = _log_in_holder(client, auth, Grant.ALL)
    post = make_post(text="body")
    history = ItemReports(open=[], closed=[])
    report_service.listing_reports.return_value = {post.id: history}

    row = listing_row(client, post_service, post)

    report_service.listing_reports.assert_awaited_once_with(viewer, [post])
    assert '<details class="post-mod-menu" name="actions-post-abc123">' in row
    assert 'id="report-form-post-abc123"' in row
    assert 'id="grant-edit-form-post-abc123"' in row
    assert "Remove" in row and "Lock comments" in row and "Move" in row and "Add mod note" in row
    # no edit history on the listing
    assert "edit-versions" not in row
    # Bookmark and Ignore among them; the forms' routes and the ban page read the listing out
    # of Referer
    assert row.count("<form") == 8
    assert 'name="back"' not in row
    assert '<a class="ban-link" href="/mod/bans/MyUser?post=abc123">Ban</a>' in row


def test_listing_actions_hidden_deleted_for_holder(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    # listed to a post.remove holder, who can't see it and has nothing left to do on it
    _log_in_holder(client, auth, Grant.POST_REMOVE, Grant.POST_LOCK)
    post = _admin_deleted_post(make_post)

    assert listing_row(client, post_service, post) == ""


def test_listing_item_has_id(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.group_page.return_value = GroupListing(
        make_post().group, PostPage([make_post()], None), has_subgroups=False
    )

    assert ITEM_START in client.get(LISTING_BACK).text
