import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from html import unescape
from typing import Any
from unittest.mock import MagicMock, call

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.groups import GroupNotFound
from endless_moe.data.posts import PostNotFound, PostPage
from endless_moe.models import Group, Post
from endless_moe.models.listed_tag import TagList
from endless_moe.models.listing import (
    FilterKind,
    ListingFilter,
    ListingPeriod,
    ListingView,
    PostSort,
)
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Preferences, Viewer
from endless_moe.services.mod_notes import ModNoteSummary
from endless_moe.services.posts import GroupListing
from endless_moe.services.reports import ItemReports
from tests.unit.builders import make_listed_tag, make_post, make_user, make_viewer
from tests.unit.routers.pages import (
    ITEM_START,
    LISTING_BACK,
    filter_toggle,
    listing_row,
    page_header,
    page_part,
)

NEW_WEEK = ListingView(PostSort.NEW, ListingPeriod.WEEK)
ASK = ListingFilter(FilterKind.TAG, "ask")
DELETED_AT = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
NOTE_AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


def test_front_page_logged_out(client: TestClient, post_service: MagicMock) -> None:
    response = client.get("/")

    assert response.status_code == 200
    text = response.text
    assert "No posts yet." in text
    assert "listing-filter" not in text
    assert 'class="pagination"' not in text
    assert "ban-notice" not in text
    sidebar = page_part(text, '<aside id="sidebar" popover>', "</aside>")
    assert '<a href="/groups">Browse groups</a>' in sidebar
    assert "sidebar-subscriptions" not in text
    assert "tag-list-data" not in text
    post_service.front_page.assert_awaited_once_with(
        None,
        None,
        PostSort.ACTIVITY,
        ListingPeriod.ALL,
        None,
        listing_filter=None,
        all_groups=False,
        unfiltered=False,
    )


def test_front_page_logged_in(
    client: TestClient, group_service: MagicMock, logged_in: Viewer
) -> None:
    group_service.subscribed_paths.return_value = frozenset({"anime"})

    text = client.get("/").text

    assert "No posts yet." in text
    assert "subscribed to any groups" not in text
    assert text.count("Browse groups") == 1
    subscriptions = page_part(text, '<details class="sidebar-subscriptions" open>', "</details>")
    assert "Browse groups" in subscriptions
    assert '<a class="logged-in-user-username" href="/user/MyUser">MyUser</a>' in text
    assert "group-info" not in text
    assert "ban-notice" not in text


@pytest.mark.parametrize(
    ("viewer", "may_add_any"), [(make_viewer(), False), (make_viewer(Grant.EDIT_TAGS), True)]
)
def test_tag_list_data(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    tag_list_service: MagicMock,
    viewer: Viewer,
    may_add_any: bool,
) -> None:
    log_in(viewer)
    tag_list = TagList(
        [
            make_listed_tag(path="ama", mod_only=True),
            make_listed_tag(path="ask", hue=240, description='</script><b>"it\'s" & more'),
        ]
    )
    tag_list_service.tag_list.return_value = tag_list

    text = client.get("/").text

    start = '<script type="application/json" id="tag-list-data">'
    # ends at the first closing tag, so this fails if the description's tag isn't escaped
    data = json.loads(page_part(text, start, "</script>").removeprefix(start))
    assert data == tag_list.input_data(may_add_any=may_add_any)


@pytest.mark.parametrize("query", ["", "?period=3d"])
def test_front_page_without_subscriptions(
    client: TestClient, logged_in: Viewer, query: str
) -> None:
    text = client.get(f"/{query}").text

    assert "You aren't subscribed to any groups." in text
    assert '<a href="/groups">Browse groups</a>' in text
    assert "No posts" not in text


def test_front_page_link_post(
    client: TestClient, post_service: MagicMock, tag_list_service: MagicMock
) -> None:
    tag_list_service.tag_list.return_value = TagList([make_listed_tag(path="news", hue=75)])
    post = make_post(
        link="https://www.example.com/news", tags=["spoilers.cross game", "season 2", "news"]
    )
    post_service.front_page.return_value = PostPage([post], None)

    text = client.get("/").text

    assert '<a href="https://www.example.com/news" rel="nofollow ugc">' in text
    assert '(<a href="/?domain=example.com">example.com</a>)' in text
    assert f'href="{post.url_path}"' in text
    assert '<a href="/~anime">~anime</a>' in text
    assert '<li><a href="/?tag=spoilers.cross+game">spoilers.cross game</a></li>' in text
    assert '<li><a href="/?tag=season+2">season 2</a></li>' in text
    assert '<li class="tag-hue-75"><a href="/?tag=news">news</a></li>' in text
    assert "SomeOne" in text
    assert 'datetime="2026-10-18T12:00:00+00:00"' in text
    assert "post-preview" not in text


def test_front_page_text_post_logged_out(client: TestClient, post_service: MagicMock) -> None:
    post = make_post(title="NGNL season 2 announced", user=make_user(username="SomeOne"))
    post_service.front_page.return_value = PostPage([post], None)

    text = client.get("/").text

    assert f'<a href="{post.url_path}">NGNL season 2 announced</a>' in text
    assert "nofollow" not in text
    assert '<span class="post-author">SomeOne</span>' in text
    assert "/user/" not in text
    assert '<div class="site-header-context"></div>' in page_header(text)
    # listings keep the group in post meta
    assert '<a href="/~anime">~anime</a>' in text.split("</header>", 1)[1]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "/?sort=comments&period=3d",
            call.front_page(
                None,
                None,
                PostSort.COMMENTS,
                ListingPeriod.THREE_DAYS,
                None,
                listing_filter=None,
                all_groups=False,
                unfiltered=False,
            ),
        ),
        (
            "/?sort=votes&period=7d",
            call.front_page(
                None,
                None,
                PostSort.VOTES,
                ListingPeriod.WEEK,
                None,
                listing_filter=None,
                all_groups=False,
                unfiltered=False,
            ),
        ),
        (
            "/?sort=old&period=3d&before=xyz789",
            call.front_page(
                None,
                "xyz789",
                PostSort.OLD,
                ListingPeriod.THREE_DAYS,
                None,
                listing_filter=None,
                all_groups=False,
                unfiltered=False,
            ),
        ),
        (
            "/?after=xyz789",
            call.front_page(
                "xyz789",
                None,
                PostSort.ACTIVITY,
                ListingPeriod.ALL,
                None,
                listing_filter=None,
                all_groups=False,
                unfiltered=False,
            ),
        ),
        (
            "/~anime?sort=old",
            call.group_page(
                "anime",
                None,
                None,
                ListingView(PostSort.OLD, ListingPeriod.ALL),
                None,
                all_subgroups=False,
                listing_filter=None,
                unfiltered=False,
            ),
        ),
        (
            "/~anime?period=3d",
            call.group_page(
                "anime",
                None,
                None,
                ListingView(PostSort.ACTIVITY, ListingPeriod.THREE_DAYS),
                None,
                all_subgroups=False,
                listing_filter=None,
                unfiltered=False,
            ),
        ),
        (
            "/~anime?before=xyz789",
            call.group_page(
                "anime",
                None,
                "xyz789",
                None,
                None,
                all_subgroups=False,
                listing_filter=None,
                unfiltered=False,
            ),
        ),
        (
            "/~anime?after=xyz789",
            call.group_page(
                "anime",
                "xyz789",
                None,
                None,
                None,
                all_subgroups=False,
                listing_filter=None,
                unfiltered=False,
            ),
        ),
        (
            "/~anime?all_subgroups=1",
            call.group_page(
                "anime",
                None,
                None,
                None,
                None,
                all_subgroups=True,
                listing_filter=None,
                unfiltered=False,
            ),
        ),
        (
            "/?tag=Ask.Survey",
            call.front_page(
                None,
                None,
                PostSort.ACTIVITY,
                ListingPeriod.ALL,
                None,
                listing_filter=ListingFilter(FilterKind.TAG, "ask.survey"),
                all_groups=False,
                unfiltered=False,
            ),
        ),
        (
            "/?domain=www.example.com&all_groups=1",
            call.front_page(
                None,
                None,
                PostSort.ACTIVITY,
                ListingPeriod.ALL,
                None,
                listing_filter=ListingFilter(FilterKind.DOMAIN, "example.com"),
                all_groups=True,
                unfiltered=False,
            ),
        ),
        (
            "/~anime?tag=ask&all_subgroups=1",
            call.group_page(
                "anime",
                None,
                None,
                None,
                None,
                all_subgroups=True,
                listing_filter=ListingFilter(FilterKind.TAG, "ask"),
                unfiltered=False,
            ),
        ),
        (
            "/?unfiltered=1",
            call.front_page(
                None,
                None,
                PostSort.ACTIVITY,
                ListingPeriod.ALL,
                None,
                listing_filter=None,
                all_groups=False,
                unfiltered=True,
            ),
        ),
        (
            "/~anime?unfiltered=1",
            call.group_page(
                "anime",
                None,
                None,
                None,
                None,
                all_subgroups=False,
                listing_filter=None,
                unfiltered=True,
            ),
        ),
    ],
)
def test_listing_query(
    client: TestClient, post_service: MagicMock, url: str, expected: Any
) -> None:
    client.get(url)

    assert post_service.mock_calls == [expected]


@pytest.fixture
def home_new_week(log_in: Callable[[Viewer], Viewer]) -> Viewer:
    """Log in MyUser with new, 7 days as their home default."""
    preferences = Preferences(home_sort=NEW_WEEK.sort, home_period=NEW_WEEK.period)
    return log_in(make_viewer(preferences=preferences))


@pytest.mark.parametrize(
    ("query", "sort", "period"),
    [
        ("", PostSort.NEW, ListingPeriod.WEEK),
        # setting either one in the URL ignores the whole default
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

    post_service.front_page.assert_awaited_once_with(
        None,
        None,
        sort,
        period,
        home_new_week,
        listing_filter=None,
        all_groups=False,
        unfiltered=False,
    )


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
    client: TestClient, post_service: MagicMock, logged_in: Viewer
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
    client: TestClient, post_service: MagicMock, logged_in: Viewer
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


SET_HOME = (
    "/preferences/account",
    {"home_sort": "old", "home_period": "3d", "next": "/?sort=old&amp;period=3d"},
    "Set as default",
)


@pytest.mark.parametrize(("query", "forms"), [("?sort=old&period=3d", [SET_HOME]), ("", [])])
def test_front_page_default_button(
    client: TestClient,
    home_new_week: Viewer,
    query: str,
    forms: list[tuple[str, dict[str, str], str]],
) -> None:
    assert _default_forms(client.get(f"/{query}").text) == forms


@pytest.mark.parametrize("path", ["/", "/~anime"])
def test_default_button_logged_out(client: TestClient, path: str) -> None:
    text = client.get(f"{path}?sort=old").text

    assert "listing-default" not in text
    assert "Set as default" not in text


@pytest.mark.parametrize("path", ["/", "/~anime"])
@pytest.mark.parametrize("query", ["sort=best", "period=1y", "sort="])
def test_listing_unknown_sort_or_period_404(
    client: TestClient, post_service: MagicMock, path: str, query: str
) -> None:
    response = client.get(f"{path}?{query}")

    assert response.status_code == 404
    post_service.front_page.assert_not_awaited()
    post_service.group_page.assert_not_awaited()


@pytest.mark.parametrize(
    "url",
    [
        *(
            f"{path}?{query}"
            for path in ("/", "/~anime")
            for query in (
                "tag=",
                "tag=a..b",
                "tag=a%0Ab",
                "domain=",
                "domain=a/b",
                "tag=ask&domain=example.com",
                "unfiltered=0",
                "unfiltered=",
            )
        ),
        "/?tag=ask&all_groups=0",
        "/?all_groups=1",
    ],
)
def test_listing_bad_query_404(client: TestClient, post_service: MagicMock, url: str) -> None:
    assert client.get(url).status_code == 404
    post_service.front_page.assert_not_awaited()
    post_service.group_page.assert_not_awaited()


@pytest.mark.parametrize(
    ("query", "next_after", "prev_before", "links"),
    [
        ("", None, None, []),
        ("", "p2", None, ['<a href="?after=p2" rel="next">Next</a>']),
        (
            "?sort=comments&period=7d",
            "p2",
            None,
            ['<a href="?sort=comments&amp;period=7d&amp;after=p2" rel="next">Next</a>'],
        ),
        (
            "?sort=comments&period=7d&after=p1",
            "p3",
            "p2",
            [
                '<a href="?sort=comments&amp;period=7d&amp;before=p2" rel="prev">Prev</a>'
                '<a href="?sort=comments&amp;period=7d&amp;after=p3" rel="next">Next</a>'
            ],
        ),
    ],
)
def test_front_page_pagination(
    client: TestClient,
    post_service: MagicMock,
    query: str,
    next_after: str | None,
    prev_before: str | None,
    links: list[str],
) -> None:
    post_service.front_page.return_value = PostPage(
        [make_post()], next_after, prev_before=prev_before
    )

    text = client.get(f"/{query}").text

    assert re.findall(r'<nav class="pagination">(.*?)</nav>', text) == links


def test_group_page_prev_without_next(client: TestClient, post_service: MagicMock) -> None:
    post_service.group_page.return_value = _group_listing(
        ListingView(PostSort.NEW, ListingPeriod.ALL),
        ListingView(),
        page=PostPage([make_post()], None, prev_before="p2"),
    )

    text = client.get("/~anime?sort=new&after=p1").text

    assert (
        '<nav class="pagination"><a href="?sort=new&amp;before=p2" rel="prev">Prev</a></nav>'
    ) in text
    assert 'rel="next"' not in text


@pytest.mark.parametrize("path", ["/", "/~anime"])
def test_listing_both_cursors_404(client: TestClient, post_service: MagicMock, path: str) -> None:
    response = client.get(f"{path}?after=p1&before=p2")

    assert response.status_code == 404
    post_service.front_page.assert_not_awaited()
    post_service.group_page.assert_not_awaited()


@pytest.mark.parametrize("query", ["after=gone", "before=gone"])
def test_listing_unknown_cursor(client: TestClient, post_service: MagicMock, query: str) -> None:
    post_service.front_page.side_effect = PostNotFound("gone")

    response = client.get(f"/?{query}")

    assert response.status_code == 404
    assert "404 Not Found" in response.text


@pytest.mark.parametrize(
    ("query", "links"),
    [
        (
            "period=3d",
            [
                '<a href="?period=3d" aria-current="page">Activity</a>',
                '<a href="?sort=new&amp;period=3d">New</a>',
                '<a href="?sort=old&amp;period=3d">Old</a>',
                '<a href="?sort=comments&amp;period=3d">Comments</a>',
                '<a href="?sort=votes&amp;period=3d">Votes</a>',
            ],
        ),
        (
            "sort=votes&period=7d",
            [
                '<a href="?sort=comments&amp;period=7d">Comments</a>',
                '<a href="?sort=votes&amp;period=7d" aria-current="page">Votes</a>',
                '<a href="?sort=votes&amp;period=7d" aria-current="page">7 days</a>',
            ],
        ),
        (
            "sort=new",
            [
                '<a href="?sort=new" aria-current="page">New</a>',
                '<a href="?sort=new" aria-current="page">All time</a>',
                '<a href="?sort=new&amp;period=24h">24 hours</a>',
                '<a href="?sort=new&amp;period=3d">3 days</a>',
                '<a href="?sort=new&amp;period=7d">7 days</a>',
            ],
        ),
        (
            "sort=new&period=3d",
            [
                '<a href="?sort=new">All time</a>',
                '<a href="?sort=new&amp;period=3d" aria-current="page">3 days</a>',
            ],
        ),
    ],
)
def test_listing_view_links(client: TestClient, query: str, links: list[str]) -> None:
    text = client.get(f"/?{query}").text

    sorts = page_part(text, '<ul class="listing-sorts">', "</ul>")
    assert re.findall(r">([^<>]+)</a>", sorts) == ["Activity", "New", "Old", "Comments", "Votes"]
    # each choice is listed once, either marked as current or not
    assert text.count(">All time</a>") == 1
    for link in links:
        assert link in text


@pytest.mark.parametrize(("count", "label"), [(1, "1 comment"), (3, "3 comments")])
def test_listing_comment_count(
    client: TestClient,
    post_service: MagicMock,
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
    logged_in: Viewer,
) -> None:
    post = make_post(comment_count=12)
    post_service.front_page.return_value = PostPage([post], None, {post.id: 3})

    text = client.get("/").text

    new_label = '<span class="post-new-comments">(3 new)</span>'
    assert f'<a href="{post.url_path}#comments">12 comments {new_label}</a>' in text
    post_service.front_page.assert_awaited_once_with(
        None,
        None,
        PostSort.ACTIVITY,
        ListingPeriod.ALL,
        logged_in,
        listing_filter=None,
        all_groups=False,
        unfiltered=False,
    )


def test_listing_no_new_comment_entry(
    client: TestClient,
    post_service: MagicMock,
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
        "anime",
        None,
        None,
        None,
        logged_in,
        all_subgroups=False,
        listing_filter=None,
        unfiltered=False,
    )


@pytest.mark.parametrize(
    ("query", "copy"),
    [("period=3d", "No posts in this period."), ("period=all", "No posts yet.")],
)
def test_listing_empty_copy(client: TestClient, query: str, copy: str) -> None:
    assert copy in client.get(f"/?{query}").text


def _filter_line(html: str) -> tuple[str, list[tuple[str, str]]]:
    """Return the filter line's text and the (href, label) of each link in it."""
    line = page_part(html, '<div class="listing-filter">', "</div>")
    text = " ".join(unescape(re.sub(r"<[^>]*>", "", line)).split())
    links = re.findall(r'<a [^>]*href="([^"]*)"[^>]*>([^<]*)</a>', line)
    return text, [(unescape(href), label) for href, label in links]


@pytest.mark.parametrize(
    ("url", "listing_filter", "text", "links"),
    [
        (
            "/~anime?tag=ask",
            ASK,
            'Posts tagged "ask" in ~anime. Clear See also: all groups',
            [("?", "Clear"), ("/?sort=activity&tag=ask", "all groups")],
        ),
        (
            "/~anime?tag=%3Cb%3E%26%22x%22",
            ListingFilter(FilterKind.TAG, '<b>&"x"'),
            'Posts tagged "<b>&"x"" in ~anime. Clear See also: all groups',
            [("?", "Clear"), ("/?sort=activity&tag=%3Cb%3E%26%22x%22", "all groups")],
        ),
        ("/?tag=ask", ASK, 'Posts tagged "ask" in all groups. Clear', [("?", "Clear")]),
        (
            "/?domain=example.com",
            ListingFilter(FilterKind.DOMAIN, "example.com"),
            "Posts linking to example.com in all groups. Clear",
            [("?", "Clear")],
        ),
    ],
)
def test_filter_line_logged_out(
    client: TestClient,
    ignore_service: MagicMock,
    url: str,
    listing_filter: ListingFilter,
    text: str,
    links: list[tuple[str, str]],
) -> None:
    assert _filter_line(client.get(url).text) == (text, links)
    ignore_service.filter_ignored.assert_awaited_once_with(None, listing_filter)


@pytest.mark.parametrize(
    ("url", "text", "links"),
    [
        (
            "/?tag=ask",
            'Posts tagged "ask" in your subscribed groups. Clear See also: all groups',
            [("?", "Clear"), ("/?sort=activity&all_groups=1&tag=ask", "all groups")],
        ),
        (
            "/?tag=ask&all_groups=1",
            'Posts tagged "ask" in all groups. Clear See also: subscribed groups',
            [("?", "Clear"), ("/?sort=activity&tag=ask", "subscribed groups")],
        ),
    ],
)
def test_front_page_filter_line_logged_in(
    client: TestClient, logged_in: Viewer, url: str, text: str, links: list[tuple[str, str]]
) -> None:
    assert _filter_line(client.get(url).text) == (text, links)


@pytest.mark.parametrize(
    ("query", "view", "links"),
    [
        (
            "sort=new&period=7d&all_subgroups=1",
            NEW_WEEK,
            [
                ("?sort=new&period=7d&all_subgroups=1", "Clear"),
                ("/?sort=new&period=7d&tag=ask", "subscribed groups"),
                ("/?sort=new&period=7d&all_groups=1&tag=ask", "all groups"),
            ],
        ),
        # differs from the viewer's home default, so every link needs the sort
        (
            "sort=activity",
            ListingView(),
            [
                ("?sort=activity", "Clear"),
                ("/?sort=activity&tag=ask", "subscribed groups"),
                ("/?sort=activity&all_groups=1&tag=ask", "all groups"),
            ],
        ),
    ],
)
def test_group_page_filter_line_logged_in(
    client: TestClient,
    post_service: MagicMock,
    home_new_week: Viewer,
    query: str,
    view: ListingView,
    links: list[tuple[str, str]],
) -> None:
    post_service.group_page.return_value = _group_listing(view, NEW_WEEK)

    line = _filter_line(client.get(f"/~anime?{query}&tag=ask").text)

    text = 'Posts tagged "ask" in ~anime. Clear See also: subscribed groups · all groups'
    assert line == (text, links)


@pytest.mark.parametrize("ignored", [False, True])
@pytest.mark.parametrize(
    ("query", "listing_filter", "value"),
    [
        ("tag=ask.survey", ListingFilter(FilterKind.TAG, "ask.survey"), "ask.survey"),
        ("domain=example.com", ListingFilter(FilterKind.DOMAIN, "example.com"), "example.com"),
        (
            "tag=%3Cb%3E%26%22x%22",
            ListingFilter(FilterKind.TAG, '<b>&"x"'),
            "&lt;b&gt;&amp;&#34;x&#34;",
        ),
    ],
    ids=["tag", "domain", "escaped"],
)
def test_filter_ignore_button(
    client: TestClient,
    logged_in: Viewer,
    ignore_service: MagicMock,
    query: str,
    listing_filter: ListingFilter,
    value: str,
    ignored: bool,
) -> None:
    ignore_service.filter_ignored.return_value = ignored

    text = client.get(f"/~anime?{query}").text

    line = " ".join(page_part(text, '<div class="listing-filter">', "</div>").split())
    toggle = filter_toggle(listing_filter.kind.value, value, ignored=ignored)
    assert f">Clear</a> {toggle} <span" in line
    ignore_service.filter_ignored.assert_awaited_once_with(logged_in, listing_filter)


def _ignores_notice(html: str) -> tuple[str, list[tuple[str, str]]]:
    """Return the text of the notice about ignores and the (href, label) of each link in it."""
    notice = page_part(html, '<p class="listing-ignores">', "</p>")
    text = " ".join(unescape(re.sub(r"<[^>]*>", "", notice)).split())
    links = re.findall(r'<a href="([^"]*)">([^<]*)</a>', notice)
    return text, [(unescape(href), label) for href, label in links]


HIDDEN_NOTICE = "Posts with tags or domains you ignore are hidden. Show them · Manage"
SHOWN_NOTICE = "Posts with tags or domains you ignore are shown. Hide them · Manage"


@pytest.mark.parametrize("post_count", [0, 1])
@pytest.mark.parametrize(
    ("url", "text", "toggle"),
    [
        ("/", HIDDEN_NOTICE, ("?unfiltered=1", "Show them")),
        (
            "/~anime?sort=new&after=p1&all_subgroups=1&tag=ask",
            HIDDEN_NOTICE,
            ("?sort=new&all_subgroups=1&unfiltered=1&tag=ask", "Show them"),
        ),
        ("/?unfiltered=1", SHOWN_NOTICE, ("?", "Hide them")),
    ],
)
def test_ignores_notice(
    client: TestClient,
    post_service: MagicMock,
    logged_in: Viewer,
    post: Post,
    post_count: int,
    url: str,
    text: str,
    toggle: tuple[str, str],
) -> None:
    page = PostPage([post] * post_count, None, ignores_apply=True)
    post_service.front_page.return_value = page
    post_service.group_page.return_value = _group_listing(
        ListingView(PostSort.NEW), ListingView(), page=page
    )

    notice = _ignores_notice(client.get(url).text)

    assert notice == (text, [toggle, ("/ignored/tags", "Manage")])


@pytest.mark.parametrize("url", ["/", "/?unfiltered=1", "/~anime", "/~anime?unfiltered=1"])
def test_ignores_notice_absent(client: TestClient, logged_in: Viewer, url: str) -> None:
    assert "listing-ignores" not in client.get(url).text


def _listing_hrefs(html: str) -> list[str]:
    """Return the links in the listing controls and the paging links."""
    controls = page_part(html, '<nav class="listing-controls"', "</nav>")
    pages = page_part(html, '<nav class="pagination"', "</nav>")
    return [unescape(href) for href in re.findall(r'href="([^"]*)"', controls + pages)]


def test_group_page_links_keep_filter(
    client: TestClient, post_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    # the view differs from the default and the default is the viewer's own, so without a filter
    # both default buttons would be shown
    post_service.group_page.return_value = _group_listing(
        ListingView(PostSort.NEW),
        NEW_WEEK,
        has_own_default=True,
        page=PostPage([post], "p3", prev_before="p2"),
        has_subgroups=True,
    )

    text = client.get("/~anime?sort=new&all_subgroups=1&tag=series.re%3Azero").text

    hrefs = _listing_hrefs(text)
    # five sorts, four periods, Subscribed, All, Prev and Next
    assert len(hrefs) == 13
    assert all(href.endswith("tag=series.re%3Azero") for href in hrefs)
    assert _default_forms(text) == []
    assert "<title>series.re:zero - ~anime - endless.moe</title>" in text


def test_links_keep_unfiltered(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.group_page.return_value = _group_listing(
        ListingView(PostSort.NEW),
        ListingView(),
        page=PostPage(
            [make_post(link="https://example.com/a", tags=["news"])], "p3", prev_before="p2"
        ),
        has_subgroups=True,
    )

    text = client.get("/~anime?sort=new&unfiltered=1&tag=ask").text

    hrefs = _listing_hrefs(text)
    # five sorts, four periods, Subscribed, All, Prev and Next
    assert len(hrefs) == 13
    assert all(href.endswith("unfiltered=1&tag=ask") for href in hrefs)
    assert _filter_line(text)[1] == [
        ("?sort=new&unfiltered=1", "Clear"),
        ("/?sort=new&unfiltered=1&tag=ask", "subscribed groups"),
        ("/?sort=new&all_groups=1&unfiltered=1&tag=ask", "all groups"),
    ]
    assert '<a href="/~anime?sort=new&amp;unfiltered=1&amp;tag=news">news</a>' in text
    assert (
        '<a href="/~anime?sort=new&amp;unfiltered=1&amp;domain=example.com">example.com</a>'
    ) in text


def test_front_page_links_keep_filter(
    client: TestClient, post_service: MagicMock, post: Post, home_new_week: Viewer
) -> None:
    post_service.front_page.return_value = PostPage([post], "p3", prev_before="p2")

    text = client.get("/?sort=old&tag=ask&all_groups=1").text

    hrefs = _listing_hrefs(text)
    # five sorts, four periods, Prev and Next
    assert len(hrefs) == 11
    assert all(href.endswith("all_groups=1&tag=ask") for href in hrefs)
    assert _default_forms(text) == []
    assert "<title>ask - endless.moe</title>" in text


@pytest.mark.parametrize(
    ("query", "message"),
    [
        (
            "period=3d&tag=ask",
            'No posts tagged "ask" in this period. <a href="?tag=ask">Show all time</a>',
        ),
        (
            "sort=new&period=3d&tag=ask",
            'No posts tagged "ask" in this period. '
            '<a href="?sort=new&amp;tag=ask">Show all time</a>',
        ),
        ("tag=ask", 'No posts tagged "ask".'),
        ("tag=ask&all_groups=1", 'No posts tagged "ask".'),
        (
            "period=3d&domain=example.com",
            "No posts linking to example.com in this period. "
            '<a href="?domain=example.com">Show all time</a>',
        ),
        ("domain=example.com", "No posts linking to example.com."),
    ],
)
def test_filter_empty_copy(client: TestClient, logged_in: Viewer, query: str, message: str) -> None:
    text = client.get(f"/?{query}").text

    # the viewer has no subscriptions, which has its own message without a filter
    assert "subscribed to any groups" not in text
    assert re.findall(r'<p class="listing-filter-empty">(.*?)</p>', text) == [message]
    assert text.count("No posts") == 1


def test_group_page_empty_without_subscriptions(client: TestClient, logged_in: Viewer) -> None:
    text = client.get("/~anime").text

    assert "No posts yet." in text
    assert "subscribed to any groups" not in text


def test_title_escaped(client: TestClient, post_service: MagicMock) -> None:
    post_service.front_page.return_value = PostPage([make_post(title="<script>x</script>")], None)

    text = client.get("/").text

    assert "<script>x</script>" not in text
    assert "&lt;script&gt;x&lt;/script&gt;" in text


def _group_info(html: str) -> str:
    return page_part(html, '<section class="group-info">', "</section>")


def test_group_page_logged_out(client: TestClient, post_service: MagicMock) -> None:
    response = client.get("/~anime")

    assert response.status_code == 200
    text = response.text
    assert '<h1 class="heading-main heading-main-in-header">~anime</h1>' in text
    assert "<title>~anime - endless.moe</title>" in text
    header_link = '<div class="site-header-context"><a href="/~anime">~anime</a></div>'
    assert header_link in page_header(text)
    assert '<aside id="sidebar" popover>' in text
    info = _group_info(text)
    assert "<h2>~anime</h2>" in info
    assert '<p class="group-description">Japanese animation</p>' in info
    assert '<a href="/groups">Browse groups</a>' in info
    assert "subscription-control" not in text
    assert "Japanese animation" not in text[: text.index("</main>")]
    post_service.group_page.assert_awaited_once_with(
        "anime", None, None, None, None, all_subgroups=False, listing_filter=None, unfiltered=False
    )


def test_nested_group_page_header_context(client: TestClient, post_service: MagicMock) -> None:
    post_service.group_page.return_value = GroupListing(
        Group(id=2, path="anime.episodes"), PostPage([], None), has_subgroups=False
    )

    header = page_header(client.get("/~anime.episodes").text)

    assert (
        '<div class="site-header-context"><a href="/~anime">~anime</a>.'
        '<a href="/~anime.episodes">episodes</a></div>'
    ) in header


@pytest.mark.parametrize(
    ("subscribed", "css_class", "action", "word"),
    [
        (frozenset({"anime"}), "subscribed", "/~anime/unsubscribe", "Unsubscribe"),
        # subscribing to a subgroup doesn't subscribe to its parent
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
        # the links drop the cursor because it's from the current listing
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
    client: TestClient, post_service: MagicMock, logged_in: Viewer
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
    # only the Subscribed link leaves it out
    hrefs.remove("?sort=new")
    # five sorts, four periods, All, Prev and Next
    assert len(hrefs) == 12
    assert all("all_subgroups=1" in href for href in hrefs)


@pytest.mark.parametrize("query", ["", "?sort=new&period=3d&after=p2", "?tag=ask"])
def test_group_page_redirects_to_canonical_case(client: TestClient, query: str) -> None:
    response = client.get(f"/~Anime{query}")

    assert response.status_code == 301
    assert response.headers["location"] == f"/~anime{query}"


@pytest.mark.parametrize("error", [GroupNotFound("nope"), PostNotFound("gone")])
def test_group_page_not_found(
    client: TestClient, post_service: MagicMock, error: Exception
) -> None:
    post_service.group_page.side_effect = error

    assert client.get("/~nope").status_code == 404


def test_author_linked_logged_in(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.front_page.return_value = PostPage([make_post()], None)

    assert '<a class="post-author" href="/user/SomeOne">SomeOne</a>' in client.get("/").text


def test_post_by_deleted_user_logged_out(client: TestClient, post_service: MagicMock) -> None:
    post = make_post(user=make_user(username=None, deleted_at=DELETED_AT))
    post_service.front_page.return_value = PostPage([post], None)

    assert '<span class="post-author">[deleted]</span>' in client.get("/").text


def test_post_by_deleted_user_admin(
    client: TestClient, post_service: MagicMock, admin: Viewer
) -> None:
    post = make_post(user=make_user(username=None, deleted_at=DELETED_AT))
    post_service.front_page.return_value = PostPage([post], None)

    text = client.get("/").text

    assert '<span class="post-author">[deleted user]</span>' in text
    assert 'class="post-author" href=' not in text


def test_post_edited_marker_in_listing(client: TestClient, post_service: MagicMock) -> None:
    post = make_post(edited_at=datetime(2026, 10, 18, 13, 0, tzinfo=UTC))
    post_service.front_page.return_value = PostPage([post], None)

    assert "(edited <time" in client.get("/").text


def _listed(
    client: TestClient,
    post_service: MagicMock,
    post: Post,
) -> str:
    post_service.front_page.return_value = PostPage([post], None)
    return client.get("/").text


def test_listing_preview_uncut(client: TestClient, post_service: MagicMock) -> None:
    post = make_post(text="short", excerpt="short")

    text = _listed(client, post_service, post)

    assert '<p class="post-preview">short</p>' in text
    assert '<details class="post-preview' not in text


def test_listing_preview_cut(client: TestClient, post_service: MagicMock) -> None:
    post = make_post(text="long text", excerpt="The start of a long text…")

    text = _listed(client, post_service, post)

    assert '<details class="post-preview"' in text
    assert 'hx-get="/~anime/abc123/_body"' in text
    assert 'hx-trigger="toggle once"' in text
    assert "<summary>The start of a long text…</summary>" in text
    assert f'<div class="post-preview-body"><a href="{post.url_path}">View post</a></div>' in text


@pytest.mark.parametrize("excerpt", ["short", "The start of a long text…"])
def test_listing_preview_spoiler_gate(
    client: TestClient, post_service: MagicMock, excerpt: str
) -> None:
    post = make_post(text="x", tags=["spoiler.frieren"], excerpt=excerpt)

    text = _listed(client, post_service, post)

    assert '<details class="post-preview concealed"' in text
    assert '<span class="concealed-label">Spoiler: frieren</span>' in text
    assert 'hx-get="/~anime/abc123/_body"' in text
    assert excerpt not in text


def test_listing_preview_nsfw_gate(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(text="x", tags=["nsfw"], excerpt="short")

    text = _listed(client, post_service, post)

    assert '<details class="post-preview concealed concealed-nsfw"' in text
    assert "short" not in text


def test_listing_preview_author_sees_own_spoiler_excerpt(
    client: TestClient,
    post_service: MagicMock,
    logged_in: Viewer,
) -> None:
    post = make_post(text="x", tags=["spoiler.frieren"], excerpt="short", user_id=logged_in.id)

    text = _listed(client, post_service, post)

    assert '<p class="post-preview">short</p>' in text
    assert "concealed-label" not in text


def test_listing_preview_inline_spoiler_placeholder(
    client: TestClient, post_service: MagicMock
) -> None:
    post = make_post(text="Hello ||secret|| world", excerpt="Hello [spoiler] world")

    text = _listed(client, post_service, post)

    assert '<p class="post-preview">Hello [spoiler] world</p>' in text
    assert "secret" not in text


def test_listing_preview_absent_for_hidden_deleted_post(
    client: TestClient,
    post_service: MagicMock,
    logged_in: Viewer,
) -> None:
    post = make_post(
        link="https://example.com/a",
        text="x",
        excerpt="Secret excerpt",
        tags=["news"],
        user_id=logged_in.id,
        deleted_at=DELETED_AT,
        admin_deleted=True,
    )

    text = _listed(client, post_service, post)

    assert "post-preview" not in text
    assert "Secret excerpt" not in text
    assert "post-tags" not in text
    assert "post-domain" not in text


@pytest.mark.parametrize(
    ("viewer", "shown"),
    [
        (make_viewer(is_admin=True), True),
        (make_viewer(Grant.EDIT_TAGS), True),
        (make_viewer(), False),
        (make_viewer(Grant.ALL, is_admin=True, banned=True), False),
    ],
    ids=["admin", "holder", "member", "banned"],
)
def test_mod_tools_link(
    client: TestClient, log_in: Callable[[Viewer], Viewer], viewer: Viewer, shown: bool
) -> None:
    log_in(viewer)

    text = client.get("/").text

    assert ('<a href="/mod">Mod tools</a>' in text) is shown
    assert ('href="/mod"' in text) is shown


def test_ban_notice_for_banned_user(client: TestClient, banned: Viewer) -> None:
    text = client.get("/").text

    notice = text[text.index('<div class="ban-notice" role="status">') :]
    assert notice.index("Your account is banned permanently.") < notice.index("</div>")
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


def test_front_page_note_badges(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    mod_note_service: MagicMock,
) -> None:
    holder = log_in(make_viewer(Grant.USER_MOD_NOTES))
    first = make_post(slug="aaa111", user=make_user(id=3, username="SomeOne"))
    second = make_post(slug="bbb222", user=make_user(id=8, username="Other"))
    post_service.front_page.return_value = PostPage([first, second], None)
    mod_note_service.summaries.return_value = {
        3: ModNoteSummary(3, "spam_warning", "Spam warning", "links to spam", NOTE_AT)
    }

    text = client.get("/").text

    mod_note_service.summaries.assert_awaited_once_with(holder, {3, 8})
    badge = text[text.index('<span id="mod-note-badge-post-aaa111"') :]
    badge = badge[: badge.index("</a>")]
    assert 'class="mod-note-badge mod-note-spam_warning" href="/mod/notes/SomeOne"' in badge
    assert 'title="Spam warning: links to spam · ' in badge
    assert ">links to spam" in badge
    assert '<span class="mod-note-badge-more">+2</span>' in badge
    # without notes the slot is empty but still there as htmx's swap target
    assert '<span id="mod-note-badge-post-bbb222" class="mod-note-badge-slot"></span>' in text


def test_group_page_mod_note_summaries(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    mod_note_service: MagicMock,
) -> None:
    holder = log_in(make_viewer(Grant.USER_MOD_NOTES))
    post = make_post(user=make_user(id=8))
    post_service.group_page.return_value = GroupListing(
        post.group, PostPage([post], None), has_subgroups=False
    )

    client.get("/~anime")

    mod_note_service.summaries.assert_awaited_once_with(holder, {8})


def test_note_badge_label_without_text(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    mod_note_service: MagicMock,
) -> None:
    log_in(make_viewer(Grant.USER_MOD_NOTES))
    post = make_post(user=make_user(id=8, username="B"))
    post_service.front_page.return_value = PostPage([post], None)
    mod_note_service.summaries.return_value = {8: ModNoteSummary(1, "ban", "Ban", None, NOTE_AT)}

    text = client.get("/").text

    assert 'class="mod-note-badge mod-note-ban" href="/mod/notes/B"' in text
    assert 'title="Ban · ' in text
    assert ">Ban</a>" in text
    assert "mod-note-badge-more" not in text


def test_listing_label_only(client: TestClient, post_service: MagicMock) -> None:
    post = make_post(slug="abc123", distinguished_as="admin")
    post_service.front_page.return_value = PostPage([post], None)

    text = client.get("/").text

    assert '<span class="official-label official-admin">Admin</span>' in text
    assert '<article id="post-item-abc123" class="post-listing-item">' in text
    assert "official official-" not in text


def test_listing_actions_logged_out(client: TestClient, post_service: MagicMock) -> None:
    post = make_post(text="body")

    row = listing_row(client, post_service, post)

    assert f'<a class="permalink" href="{post.url_path}">Link</a>' in row
    assert 'hx-get="/~anime/abc123/_source"' in row
    assert "<form" not in row
    assert "post-mod-menu" not in row
    assert "View post" not in row


def test_listing_actions_author(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(text="body", user_id=logged_in.id)

    row = listing_row(client, post_service, post)

    assert '<details class="delete-control" name="actions-post-abc123">' in row
    assert '<details class="tags-control" name="actions-post-abc123">' in row
    assert 'id="tags-form-post-abc123"' in row
    # title and text can only be edited on the post page
    assert "edit-control" not in row
    assert "/edit" not in row
    # delete, tags, Bookmark and Ignore. their routes read the listing out of Referer
    assert row.count("<form") == 4
    assert 'name="back"' not in row


def test_listing_actions_holder(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    report_service: MagicMock,
) -> None:
    viewer = log_in(make_viewer(Grant.ALL))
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
    # includes Bookmark and Ignore. the routes and the ban page read the listing out of Referer
    assert row.count("<form") == 8
    assert 'name="back"' not in row
    assert '<a class="ban-link" href="/mod/bans/SomeOne?post=abc123">Ban</a>' in row


def test_listing_actions_hidden_deleted_for_holder(
    client: TestClient, post_service: MagicMock, log_in: Callable[[Viewer], Viewer]
) -> None:
    # holders of post.remove still get it in listings but can't see it or do anything with it
    log_in(make_viewer(Grant.POST_REMOVE, Grant.POST_LOCK))
    post = make_post(deleted_at=DELETED_AT, admin_deleted=True)

    assert listing_row(client, post_service, post) == ""


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        ("/~anime?sort=new&after=xyz789", "sort=new&amp;"),
        ("/~anime?all_subgroups=1&domain=a.com", "all_subgroups=1&amp;"),
    ],
)
def test_listing_tag_and_domain_links(
    client: TestClient, post_service: MagicMock, url: str, kept: str
) -> None:
    post = make_post(link="https://example.com/a", tags=["news"])
    post_service.group_page.return_value = GroupListing(
        post.group, PostPage([post], None), has_subgroups=False
    )

    text = client.get(url).text

    assert f'<li><a href="/~anime?{kept}tag=news">news</a></li>' in text
    assert f'(<a href="/~anime?{kept}domain=example.com">example.com</a>)' in text


def test_listing_item_has_id(client: TestClient, post_service: MagicMock) -> None:
    post_service.group_page.return_value = GroupListing(
        make_post().group, PostPage([make_post()], None), has_subgroups=False
    )

    assert ITEM_START in client.get(LISTING_BACK).text
