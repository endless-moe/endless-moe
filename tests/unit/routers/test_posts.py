import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from html import escape
from unittest.mock import MagicMock
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from endless_moe.config import Settings, get_settings
from endless_moe.data.groups import GroupNotFound
from endless_moe.data.posts import PostNotFound, PostPage
from endless_moe.data.rate_limits import RateLimited
from endless_moe.errors import Banned, NotAllowed
from endless_moe.main import app
from endless_moe.models import Comment, Group, Post, PostEdit, User
from endless_moe.models.audit_event import Origin
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from endless_moe.models.post import TITLE_MAX_LENGTH, DistinguishedAs
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Preferences, Viewer, ViewerBan
from endless_moe.services.bookmarks import BookmarkState
from endless_moe.services.comment_tree import build_tree, flatten_tree
from endless_moe.services.comments import Thread
from endless_moe.services.mod_log import LogEntry
from endless_moe.services.mod_notes import ModNoteSummary
from endless_moe.services.posts import (
    GroupListing,
    NotPostAuthor,
    PostEditInvalid,
    PostingRestricted,
    SubmissionInvalid,
)
from endless_moe.services.reports import ItemReports, ReportInvalid, ReportView

TITLE_LOCKED = "Titles can only be changed in the first 5 minutes."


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


def test_post_page(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    post = make_post(link="https://example.com/news", text="x")
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread("<p>rendered</p>", [], 0)

    response = client.get(post.url_path)

    assert response.status_code == 200
    assert '<h1 class="heading-main">NGNL season 2 announced</h1>' in response.text
    assert "<title>NGNL season 2 announced - endless.moe</title>" in response.text
    assert '<a href="https://example.com/news" rel="nofollow ugc">' in response.text
    assert '<div class="post-text" hx-ignore><p>rendered</p></div>' in response.text
    post_service.post.assert_awaited_once_with("abc123")
    post_service.record_visit.assert_not_awaited()
    comment_service.thread.assert_awaited_once_with(post, None, None)


def test_post_page_passes_viewer(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    client.cookies.set("session", "token")
    viewer = Viewer(id=9, username="Someone", is_admin=False, grants=frozenset(), ban=None)
    auth.current_user.return_value = viewer
    post = make_post()
    post_service.post.return_value = post
    last_visit = datetime(2026, 12, 1, tzinfo=UTC)
    post_service.record_visit.return_value = last_visit

    client.get(post.url_path)

    post_service.record_visit.assert_awaited_once_with(post, viewer)
    comment_service.thread.assert_awaited_once_with(post, viewer, last_visit)


def _log_in(client: TestClient, auth: MagicMock) -> Viewer:
    client.cookies.set("session", "token")
    viewer = Viewer(id=9, username="Someone", is_admin=False, grants=frozenset(), ban=None)
    auth.current_user.return_value = viewer
    return viewer


def test_post_page_referred_by_itself_keeps_previous_visit(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    viewer = _log_in(client, auth)
    post = make_post(title="Kōhai news")
    post_service.post.return_value = post
    previous = datetime(2026, 12, 1, tzinfo=UTC)
    post_service.previous_visit.return_value = previous

    client.get(post.url_path, headers={"Referer": f"http://testserver{quote(post.url_path)}"})

    post_service.record_visit.assert_not_awaited()
    post_service.previous_visit.assert_awaited_once_with(post, viewer)
    comment_service.thread.assert_awaited_once_with(post, viewer, previous)


@pytest.mark.parametrize(
    "path",
    [
        # before a move
        "/~manga/abc123/ngnl_season_2_announced",
        # before a title edit
        "/~anime/abc123/other",
        # while removed
        "/~anime/abc123",
    ],
)
def test_post_page_referred_by_former_path_keeps_previous_visit(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    path: str,
) -> None:
    viewer = _log_in(client, auth)
    post = make_post()
    post_service.post.return_value = post

    client.get(post.url_path, headers={"Referer": f"http://testserver{path}"})

    post_service.record_visit.assert_not_awaited()
    post_service.previous_visit.assert_awaited_once_with(post, viewer)


@pytest.mark.parametrize(
    "referrer",
    [
        "http://testserver/",
        "http://testserver/~anime",
        "http://testserver/~anime/def456/other",
        "http://testserver/~anime/abc123/_source",
        "https://elsewhere.example{path}",
        "not a url",
    ],
)
def test_post_page_other_referrer_records_visit(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
    referrer: str,
) -> None:
    viewer = _log_in(client, auth)
    post = make_post()
    post_service.post.return_value = post

    client.get(post.url_path, headers={"Referer": referrer.format(path=post.url_path)})

    post_service.record_visit.assert_awaited_once_with(post, viewer)
    post_service.previous_visit.assert_not_awaited()


def test_pages_load_spoiler_script(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post(text="||x||")
    post_service.post.return_value = post

    # url_for gives an absolute URL
    script = '<script src="http://testserver/static/js/spoilers.js" defer></script>'
    assert script in client.get(post.url_path).text


def test_spoiler_script_served(client: TestClient) -> None:
    response = client.get("/static/js/spoilers.js")

    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]


def test_post_page_without_text(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post()
    post_service.post.return_value = post

    assert "post-text" not in client.get(post.url_path).text


@pytest.mark.parametrize(
    "path",
    [
        "/~anime/abc123",
        "/~anime/abc123/old_title",
        "/~games/abc123/ngnl_season_2_announced",
        "/~ANIME/ABC123/ngnl_season_2_announced",
    ],
)
def test_post_page_redirects_to_canonical(
    client: TestClient,
    post_service: MagicMock,
    path: str,
    make_post: Callable[..., Post],
) -> None:
    post_service.post.return_value = make_post()

    response = client.get(path)

    assert response.status_code == 302
    assert response.headers["location"] == "/~anime/abc123/ngnl_season_2_announced"


def test_post_page_without_title_slug(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.post.return_value = make_post(title="?!")

    assert client.get("/~anime/abc123").status_code == 200
    assert client.get("/~anime/abc123/x").headers["location"] == "/~anime/abc123"


def test_non_ascii_title_redirect_followable(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.post.return_value = make_post(title="呪術廻戦")

    location = client.get("/~anime/abc123").headers["location"]

    assert location == "/~anime/abc123/" + quote("呪術廻戦")
    assert client.get(location).status_code == 200


def test_post_page_not_found(client: TestClient) -> None:
    assert client.get("/~anime/nope").status_code == 404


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


def test_no_sidebar_logged_out(client: TestClient) -> None:
    assert "<aside" not in client.get("/login").text


FIELDS = {
    "title": "NGNL season 2 announced",
    "link": "example.com",
    "text": "Body",
    "tags": "spoilers\r\nfrieren",
}


def test_submit_form_requires_login(client: TestClient, post_service: MagicMock) -> None:
    response = client.get("/~anime/submit")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    post_service.submit_group.assert_not_awaited()


def test_submit_form_renders(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.get("/~anime/submit")

    assert response.status_code == 200
    for name in ("title", "link", "text", "tags"):
        assert f'name="{name}"' in response.text
    assert 'name="group"' not in response.text
    assert 'action="/~anime/submit"' in response.text
    post_service.submit_group.assert_awaited_once_with(logged_in, "anime")
    # the route wins over the post page's /~{group_path}/{slug}
    post_service.post.assert_not_awaited()
    assert f'maxlength="{TITLE_MAX_LENGTH}"' in response.text


def test_submit_form_canonical_redirect(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.get("/~Anime/submit")

    assert response.status_code == 301
    assert response.headers["location"] == "/~anime/submit"
    post_service.submit_group.assert_awaited_once_with(logged_in, "Anime")


@pytest.mark.parametrize(
    ("error", "status"), [(PostingRestricted("anime"), 403), (GroupNotFound("anime"), 404)]
)
def test_submit_form_group_refused(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, error: Exception, status: int
) -> None:
    post_service.submit_group.side_effect = error

    response = client.get("/~anime/submit")

    assert response.status_code == status
    assert 'id="submit-form"' not in response.text


@pytest.mark.parametrize(
    ("error", "status"), [(PostingRestricted("anime"), 403), (GroupNotFound("anime"), 404)]
)
def test_submit_group_refused(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, error: Exception, status: int
) -> None:
    post_service.submit.side_effect = error

    response = client.post("/~anime/submit", data=FIELDS)

    assert response.status_code == status
    assert 'id="submit-form"' not in response.text


def test_submit_form_banned(client: TestClient, post_service: MagicMock, banned: Viewer) -> None:
    post_service.submit_group.side_effect = Banned

    response = client.get("/~anime/submit")

    assert response.status_code == 403
    assert '<h1 class="heading-main">Account banned</h1>' in response.text


@pytest.mark.parametrize("headers", [{}, {"HX-Request": "true"}])
def test_submit_banned(
    client: TestClient, post_service: MagicMock, banned: Viewer, headers: dict[str, str]
) -> None:
    post_service.submit.side_effect = Banned

    response = client.post("/~anime/submit", data=FIELDS, headers=headers)

    assert response.status_code == 403
    assert '<h1 class="heading-main">Account banned</h1>' in response.text


def test_submit_redirects_to_post(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, make_post: Callable[..., Post]
) -> None:
    post = make_post()
    post_service.submit.return_value = post

    response = client.post("/~anime/submit", data=FIELDS)

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    # normalization is the service's job
    post_service.submit.assert_awaited_once_with(
        actor=logged_in,
        group_path="anime",
        title="NGNL season 2 announced",
        link="example.com",
        text="Body",
        tags="spoilers\r\nfrieren",
    )


def test_submit_non_ascii_title_redirect(
    client: TestClient,
    post_service: MagicMock,
    logged_in: Viewer,
    make_post: Callable[..., Post],
) -> None:
    post_service.submit.return_value = make_post(title="呪術廻戦")

    response = client.post("/~anime/submit", data=FIELDS)

    assert response.headers["location"] == "/~anime/abc123/" + quote("呪術廻戦")


def test_submit_missing_fields_reach_service(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.submit.side_effect = SubmissionInvalid(
        {"title": "", "link": "", "text": "Only text", "tags": ""},
        {"title": "Titles can't be blank."},
    )

    response = client.post("/~anime/submit", data={"text": "Only text"})

    assert response.status_code == 422
    post_service.submit.assert_awaited_once_with(
        actor=logged_in, group_path="anime", title="", link="", text="Only text", tags=""
    )


def test_submit_logged_out_redirects_to_login(client: TestClient, post_service: MagicMock) -> None:
    # login session ended between loading the form and posting it
    response = client.post("/~anime/submit", data=FIELDS)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    post_service.submit.assert_not_awaited()


def test_submit_refused_rerenders(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.submit.side_effect = SubmissionInvalid(
        {
            "title": "",
            "link": "https://javascript:alert(1)",
            "text": "<b>body</b>",
            "tags": "spoilers\nfrieren",
        },
        {"title": "Titles can't be blank.", "link": "Links must be valid URLs."},
    )

    response = client.post("/~Anime/submit", data=FIELDS)

    assert response.status_code == 422
    assert "Titles can&#39;t be blank." in response.text
    assert "Links must be valid URLs." in response.text
    assert 'aria-invalid="true" aria-describedby="title-error"' in response.text
    assert 'value="https://javascript:alert(1)"' in response.text
    assert "&lt;b&gt;body&lt;/b&gt;</textarea>" in response.text
    assert "spoilers\nfrieren</textarea>" in response.text
    assert 'action="/~anime/submit"' in response.text


def test_submit_invalid_keeps_title(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.submit.side_effect = SubmissionInvalid(
        {"title": "Typed title", "link": "", "text": "", "tags": "a..b"}, {"tags": "Bad tags."}
    )

    response = client.post("/~Anime/submit", data=FIELDS)

    assert response.status_code == 422
    assert 'action="/~anime/submit"' in response.text
    assert 'value="Typed title"' in response.text


def test_submit_rate_limited(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.submit.side_effect = RateLimited(timedelta(minutes=20))

    response = client.post("/~Anime/submit", data=FIELDS)

    assert response.status_code == 429
    assert 'action="/~anime/submit"' in response.text
    assert response.headers["retry-after"] == "1200"
    assert "Too many attempts. Try again in 20 minutes." in response.text
    assert 'value="NGNL season 2 announced"' in response.text


HTMX = {"HX-Request": "true"}


def test_submit_htmx_invalid_returns_form(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.submit.side_effect = SubmissionInvalid(
        {"title": "", "link": "", "text": "Body", "tags": ""},
        {"title": "Titles can't be blank."},
    )

    response = client.post("/~anime/submit", data=FIELDS, headers=HTMX)

    assert response.status_code == 422
    assert response.text.startswith('<form id="submit-form"')
    assert "<html" not in response.text
    assert "Titles can&#39;t be blank." in response.text
    assert ">Body</textarea>" in response.text
    assert 'hx-post="/~anime/submit"' in response.text


def test_submit_htmx_rate_limited(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.submit.side_effect = RateLimited(timedelta(minutes=20))

    response = client.post("/~anime/submit", data=FIELDS, headers=HTMX)

    assert response.status_code == 429
    assert response.headers["retry-after"] == "1200"
    assert response.text.startswith('<form id="submit-form"')
    assert '<p class="form-error" role="alert">Too many attempts.' in response.text


def test_submit_htmx_success(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, make_post: Callable[..., Post]
) -> None:
    post = make_post()
    post_service.submit.return_value = post

    response = client.post("/~anime/submit", data=FIELDS, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == post.url_path
    assert "location" not in response.headers


def test_submit_htmx_logged_out(client: TestClient, post_service: MagicMock) -> None:
    response = client.post("/~anime/submit", data=FIELDS, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/login"
    assert "location" not in response.headers
    post_service.submit.assert_not_awaited()


def test_submit_page_has_htmx_form(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    text = client.get("/~anime/submit").text

    assert 'hx-post="/~anime/submit"' in text
    assert 'id="submit-form"' in text


DELETED_AT = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)


def test_delete_post_logged_out(client: TestClient, post_service: MagicMock) -> None:
    response = client.post("/~anime/abc123/delete")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    post_service.delete_post.assert_not_awaited()


def test_delete_post(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post()
    post.deleted_at = DELETED_AT
    post_service.delete_post.return_value = post

    # the group in the URL is ignored: the post is found by slug
    response = client.post("/~manga/ABC123/delete")

    assert response.status_code == 303
    assert response.headers["location"] == "/~anime/abc123"
    post_service.delete_post.assert_awaited_once_with(actor=logged_in, slug="ABC123")


def test_delete_post_not_author(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.delete_post.side_effect = NotPostAuthor("abc123")

    assert client.post("/~anime/abc123/delete").status_code == 403


def test_deleted_post_page_hides_title(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    post = make_post(
        title="Secret title", link="https://example.com/secret", text="x", tags=["secret-tag"]
    )
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    response = client.get("/~anime/abc123")

    assert response.status_code == 200
    assert "Secret title" not in response.text
    assert "secret" not in response.text
    assert "MyUser" not in response.text
    assert "<title>[deleted] - endless.moe</title>" in response.text
    assert '<h1 class="heading-main">[deleted]</h1>' in response.text
    assert '<a href="/~anime">~anime</a>' in response.text
    assert 'datetime="2026-10-18T12:00:00+00:00"' in response.text
    assert "deleted-visible" not in response.text


def test_deleted_post_admin_sees_content(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None
    )
    post = make_post(title="Secret title")
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0)

    text = client.get("/~anime/abc123").text

    assert '<h1 class="heading-main">Secret title</h1>' in text
    assert '<article id="post" class="post deleted-visible">' in text
    assert "Deleted · purges Nov 19" in text
    assert "<p>secret text</p>" in text
    # admins can't delete other users' posts, and this post is deleted already
    assert "/delete" not in text


def _admin_deleted_post(make_post: Callable[..., Post], *, admin: bool = True) -> Post:
    post = make_post(title="Secret title", text="x", tags=["secret-tag"])
    post.user_id = 7
    post.deleted_at = DELETED_AT
    post.admin_deleted = admin
    return post


ADMIN_DELETED_NOTICE = '<p class="deleted-label">Deleted by an admin'


def test_admin_deleted_notice_author(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post_service.post.return_value = _admin_deleted_post(make_post)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get("/~anime/abc123").text

    assert (
        '<p class="deleted-label">Deleted by an admin '
        '<a class="appeal-link" href="/messages/appeal/abc123">Appeal</a></p>'
    ) in text
    # the author's content stays hidden
    assert '<h1 class="heading-main">[deleted]</h1>' in text
    assert "Secret title" not in text
    assert "secret" not in text


def test_admin_deleted_notice_banned_author(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
    banned: Viewer,
) -> None:
    post_service.post.return_value = _admin_deleted_post(make_post)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    assert 'class="appeal-link"' in client.get("/~anime/abc123").text


def test_admin_deleted_notice_admin(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_admin(client, auth)
    post_service.post.return_value = _admin_deleted_post(make_post)
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0)

    text = client.get("/~anime/abc123").text

    assert '<p class="deleted-label">Deleted by an admin · purges Nov 19</p>' in text
    assert "<p>secret text</p>" in text
    assert "appeal-link" not in text


def test_admin_deleted_notice_admin_purged(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_admin(client, auth)
    post_service.post.return_value = _admin_deleted_post(make_post)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get("/~anime/abc123").text

    assert f"{ADMIN_DELETED_NOTICE}</p>" in text
    assert "appeal-link" not in text


def test_admin_deleted_notice_remove_holder(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post_service.post.return_value = _admin_deleted_post(make_post)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get("/~anime/abc123").text

    assert f"{ADMIN_DELETED_NOTICE}</p>" in text
    assert "appeal-link" not in text
    assert "Secret title" not in text


@pytest.mark.parametrize(
    "grants",
    [(), (Grant.POST_LOCK,), (Grant.COMMENT_REMOVE, Grant.EDIT_TAGS)],
    ids=["member", "lock", "other_remove"],
)
def test_admin_deleted_notice_other_viewer(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
    grants: tuple[Grant, ...],
) -> None:
    _log_in_holder(client, auth, *grants)
    post_service.post.return_value = _admin_deleted_post(make_post)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get("/~anime/abc123").text

    assert '<h1 class="heading-main">[deleted]</h1>' in text
    assert "deleted-label" not in text
    assert "appeal-link" not in text


def test_admin_deleted_notice_logged_out_and_banned_holder(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    post_service.post.return_value = _admin_deleted_post(make_post)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    assert "deleted-label" not in client.get("/~anime/abc123").text

    holder = _log_in_holder(client, auth, Grant.POST_REMOVE)
    auth.current_user.return_value = replace(holder, ban=ViewerBan(id=1, expires_at=None))

    assert "deleted-label" not in client.get("/~anime/abc123").text


def test_admin_deleted_notice_author_deletion(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post_service.post.return_value = _admin_deleted_post(make_post, admin=False)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get("/~anime/abc123").text

    assert "deleted-label" not in text
    assert "appeal-link" not in text

    _log_in_admin(client, auth)
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0)

    assert (
        '<p class="deleted-label">Deleted · purges Nov 19</p>' in client.get("/~anime/abc123").text
    )


REMOVER = User(id=5, username="ModName")


def _removed_post(make_post: Callable[..., Post], *, reason: str | None = "spam") -> Post:
    post = make_post(
        title="Secret title", link="https://example.com/secret", text="x", tags=["secret-tag"]
    )
    post.removed_at = DELETED_AT
    post.removed_by_id = REMOVER.id
    post.removed_by = REMOVER
    post.removal_reason = reason
    return post


def test_removed_post_hidden(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth)
    post_service.post.return_value = _removed_post(make_post)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    response = client.get("/~anime/abc123")

    assert response.status_code == 200
    assert "<title>[removed] - endless.moe</title>" in response.text
    assert '<h1 class="heading-main">[removed]</h1>' in response.text
    assert "Secret title" not in response.text
    assert "secret" not in response.text
    assert "MyUser" not in response.text
    assert "spam" not in response.text
    assert "ModName" not in response.text
    # comments on a removed post stay open
    assert 'id="comment-form-post"' in response.text


def test_removed_post_titled_url_redirects(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    post_service.post.return_value = _removed_post(make_post)

    response = client.get("/~anime/abc123/secret_title", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "/~anime/abc123"
    comment_service.thread.assert_not_awaited()


def test_removed_post_author_sees_notice(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = _removed_post(make_post)
    post.user_id = logged_in.id
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0)

    text = client.get("/~anime/abc123").text

    assert '<h1 class="heading-main">Secret title</h1>' in text
    assert (
        '<p class="removed-label">Removed by a moderator '
        '<a class="appeal-link" href="/messages/appeal/abc123">Appeal</a></p>'
    ) in text
    assert "ModName" not in text
    assert "spam" not in text


def test_removed_post_holder_no_appeal_link(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    post = _removed_post(make_post)
    post.user_id = 7
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0)

    text = client.get("/~anime/abc123").text

    assert "removed-label" in text
    assert "appeal-link" not in text


def test_post_author_no_appeal_link_when_not_removed(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post()
    post.user_id = logged_in.id
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0)

    assert "appeal-link" not in client.get("/~anime/abc123").text


def test_removed_deleted_post_admin_author_no_appeal_link(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    admin = _log_in_admin(client, auth)
    post = _removed_post(make_post)
    post.user_id = admin.id
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0)

    text = client.get("/~anime/abc123").text

    assert "removed-label" in text
    assert "appeal-link" not in text


def test_removed_post_holder_sees_remover(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post_service.post.return_value = _removed_post(make_post)
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0)

    text = client.get("/~anime/abc123").text

    assert '<p class="removed-label">Removed by ModName: spam</p>' in text


def test_removed_post_no_reason(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post_service.post.return_value = _removed_post(make_post, reason=None)
    comment_service.thread.return_value = Thread(None, [], 0)

    text = client.get("/~anime/abc123").text

    assert '<p class="removed-label">Removed by ModName</p>' in text


def test_post_page_uses_settings_dependency(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        database_url="", redis_url="", edit_grace_seconds=10**9, purge_retention_seconds=86400
    )
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=7, username="MyUser", is_admin=True, grants=frozenset(), ban=None
    )
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post
    deleted = make_post(slug="def456")
    deleted.deleted_at = DELETED_AT

    # the 2026-10-18 post is still in the overridden grace period
    assert 'name="title"' in client.get(post.url_path).text
    post_service.post.return_value = deleted
    assert "Deleted · purges Oct 21" in client.get(deleted.url_path).text


def test_deleted_post_no_comment_form(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post()
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get("/~anime/abc123").text

    assert "comment-form-post" not in text
    assert 'class="comment-form"' not in text


@pytest.mark.parametrize(("user_id", "shown"), [(7, True), (9, False)])
def test_delete_control_only_for_author(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    user_id: int,
    shown: bool,
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=user_id, username="Someone", is_admin=False, grants=frozenset(), ban=None
    )
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert ('action="/~anime/abc123/delete"' in text) is shown
    assert ("Delete this post" in text) is shown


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


EDIT_URL = "/~anime/abc123/edit"


def _edit_section(text: str) -> str:
    start = text.index('<details class="edit-control"')
    return text[start : text.index("</details>", start)]


def test_edit_post_logged_out(client: TestClient, post_service: MagicMock) -> None:
    response = client.post(EDIT_URL, data={"text": "x"})

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    post_service.edit_post.assert_not_awaited()


def test_edit_post(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post_service.edit_post.return_value = make_post(title="New")

    # the group in the URL is ignored: the post is found by slug
    response = client.post(
        "/~manga/ABC123/edit", data={"title": "New", "text": "words", "tags": "a\nb"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/~anime/abc123/new"
    post_service.edit_post.assert_awaited_once_with(
        actor=logged_in, slug="ABC123", title="New", text="words", tags="a\nb"
    )


def test_edit_post_without_title_field(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post_service.edit_post.return_value = make_post()

    client.post(EDIT_URL, data={"text": "words"})

    assert post_service.edit_post.await_args is not None
    assert post_service.edit_post.await_args.kwargs["title"] is None


def test_edit_post_ignores_link(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post_service.edit_post.return_value = make_post()

    response = client.post(EDIT_URL, data={"text": "words", "link": "https://example.com/"})

    assert response.status_code == 303
    assert post_service.edit_post.await_args is not None
    assert "link" not in post_service.edit_post.await_args.kwargs


def test_edit_post_htmx_swaps_article(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post(text="new words")
    post.text_html = "<p>new words</p>"
    post.edited_at = datetime.now(UTC)
    post_service.edit_post.return_value = post

    response = client.post(EDIT_URL, data={"text": "new words"}, headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#post"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert response.text.lstrip().startswith('<article id="post" class="post">')
    assert "<p>new words</p>" in response.text
    assert "(edited <time" in response.text
    assert "<html" not in response.text


def test_edit_post_htmx_with_title_redirects(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post_service.edit_post.return_value = make_post(title="New")

    response = client.post(EDIT_URL, data={"title": "New", "text": ""}, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/~anime/abc123/new"


def test_edit_post_invalid_htmx_keeps_values(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post_service.edit_post.side_effect = PostEditInvalid(
        make_post(), {"title": "X", "text": "typed", "tags": ""}, {"title": TITLE_LOCKED}
    )

    response = client.post(EDIT_URL, data={"title": "X", "text": "typed"}, headers=HTMX)

    assert response.status_code == 422
    assert response.text.lstrip().startswith('<form id="edit-form-post"')
    assert ">typed</textarea>" in response.text
    assert 'value="X"' in response.text
    assert TITLE_LOCKED in response.text
    assert 'aria-describedby="edit-title-error-post"' in response.text
    assert "<html" not in response.text


def test_edit_post_invalid_htmx_without_title_field(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post_service.edit_post.side_effect = PostEditInvalid(
        make_post(), {"title": "NGNL", "text": "", "tags": "x"}, {"tags": "Bad tags."}
    )

    response = client.post(EDIT_URL, data={"text": "", "tags": "x"}, headers=HTMX)

    assert response.status_code == 422
    assert 'name="title"' not in response.text
    assert "Bad tags." in response.text


def test_edit_post_invalid_no_js(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post()
    post.user_id = 7
    post_service.edit_post.side_effect = PostEditInvalid(
        post, {"title": "NGNL", "text": "typed", "tags": "x"}, {"tags": "Bad tags."}
    )

    response = client.post(EDIT_URL, data={"text": "typed", "tags": "x"})

    assert response.status_code == 422
    assert "<html" in response.text
    section = _edit_section(response.text)
    assert section.startswith('<details class="edit-control" name="actions-post" open>')
    assert ">typed</textarea>" in section
    assert "Bad tags." in section
    assert 'action="/~anime/abc123/edit"' in section


@pytest.mark.parametrize(
    ("error", "status_code"), [(PostNotFound("abc123"), 404), (NotPostAuthor("abc123"), 403)]
)
def test_edit_post_refused(
    client: TestClient,
    post_service: MagicMock,
    logged_in: Viewer,
    error: Exception,
    status_code: int,
) -> None:
    post_service.edit_post.side_effect = error

    assert client.post(EDIT_URL, data={"text": "x"}).status_code == status_code


@pytest.mark.parametrize(("user_id", "shown"), [(7, True), (8, False), (None, False)])
def test_post_edit_control_author_only(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    user_id: int | None,
    shown: bool,
) -> None:
    if user_id is not None:
        client.cookies.set("session", "token")
        auth.current_user.return_value = Viewer(
            id=user_id, username="Someone", is_admin=False, grants=frozenset(), ban=None
        )
    post = make_post(text="body", tags=["a", "b"])
    post.user_id = 7
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert ('action="/~anime/abc123/edit"' in text) is shown
    if shown:
        section = _edit_section(text)
        assert ">body</textarea>" in section
        assert ">a\nb</textarea>" in section
        assert 'name="link"' not in section
        assert '<details class="delete-control" name="actions-post">' in text


def test_post_edit_control_hidden_when_deleted(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post()
    post.user_id = 7
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post

    assert 'class="edit-control"' not in client.get(post.url_path).text


@pytest.mark.parametrize(
    ("age", "shown"), [(timedelta(minutes=1), True), (timedelta(hours=1), False)]
)
def test_post_edit_title_field(
    client: TestClient,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
    age: timedelta,
    shown: bool,
) -> None:
    post = make_post()
    post.user_id = 7
    post.created_at = datetime.now(UTC) - age
    post_service.post.return_value = post

    section = _edit_section(client.get(post.url_path).text)

    assert ('name="title"' in section) is shown


def test_post_edited_marker(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post()
    post.edited_at = datetime(2026, 10, 18, 13, 0, tzinfo=UTC)
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert '<span class="edited">(edited <time datetime="2026-10-18T13:00:00+00:00"' in text
    assert 'title="2026-10-18 13:00 UTC"' in text


def test_post_edited_marker_hidden_post(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    post = make_post()
    post.edited_at = datetime(2026, 10, 18, 13, 0, tzinfo=UTC)
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    assert "(edited" not in client.get("/~anime/abc123").text


def test_post_edited_marker_in_listing(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post()
    post.edited_at = datetime(2026, 10, 18, 13, 0, tzinfo=UTC)
    post_service.front_page.return_value = PostPage([post], None)

    assert "(edited <time" in client.get("/").text


def test_post_versions_admin(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None
    )
    post_service.post.return_value = make_post()
    edits = [
        PostEdit(
            created_at=datetime(2026, 10, 19, tzinfo=UTC), text="<b>old</b> words", tags=["x"]
        ),
        PostEdit(created_at=datetime(2026, 10, 18, tzinfo=UTC), text=None, tags=[]),
    ]
    comment_service.thread.return_value = Thread(None, [], 0, post_edits=edits)

    text = client.get("/~anime/abc123/ngnl_season_2_announced").text

    # in the Mod menu, in its group; the admin isn't the author
    assert '<details class="edit-versions" name="mod-post-abc123">' in _mod_tools(text)
    article = text[text.index('<article id="post"') : text.index("</article>")]
    assert 'class="edit-control"' not in article
    # the admin's delete, not the author's
    assert '<details class="delete-control" name="actions-post">' not in article
    assert "<summary>2 earlier versions</summary>" in text
    assert '<pre class="markdown-source">&lt;b&gt;old&lt;/b&gt; words</pre>' in text
    assert '<pre class="markdown-source"></pre>' in text
    assert "purges Nov 18" in text
    assert text.index("purges Nov 18") < text.index("purges Nov 17")


def test_post_versions_one(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    post_service.post.return_value = make_post()
    edits = [PostEdit(created_at=datetime(2026, 10, 19, tzinfo=UTC), text="old", tags=[])]
    comment_service.thread.return_value = Thread(None, [], 0, post_edits=edits)

    assert (
        "<summary>1 earlier version</summary>"
        in client.get("/~anime/abc123/ngnl_season_2_announced").text
    )


def test_post_versions_absent_without_edits(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.post.return_value = make_post()

    assert "edit-versions" not in client.get("/~anime/abc123/ngnl_season_2_announced").text


def test_deleted_post_versions_admin(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=7, username="MyUser", is_admin=True, grants=frozenset(), ban=None
    )
    post = make_post()
    post.user_id = 7
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post
    edits = [PostEdit(created_at=datetime(2026, 10, 19, tzinfo=UTC), text="old", tags=[])]
    comment_service.thread.return_value = Thread(None, [], 0, post_edits=edits)

    text = client.get(post.url_path).text

    # the author is an admin, but a deleted post has no edit or delete control
    assert '<details class="edit-versions" name="mod-post-abc123">' in text
    assert 'class="edit-control"' not in text
    assert "delete-control" not in text


BODY_URL = "/~anime/abc123/_body"


def test_post_body_htmx(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post(text="**hi**")
    post_service.post_body.return_value = (post, "<p><strong>hi</strong></p>")

    response = client.get(BODY_URL, headers=HTMX)

    assert response.status_code == 200
    assert (
        response.text.strip() == '<div class="post-text" hx-ignore><p><strong>hi</strong></p></div>'
    )
    assert response.headers["vary"] == "HX-Request"
    post_service.post_body.assert_awaited_once_with("abc123", None)
    post_service.record_visit.assert_not_awaited()
    post_service.previous_visit.assert_not_awaited()
    post_service.post.assert_not_awaited()


def test_post_body_without_htmx_redirects(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post(text="x")
    post_service.post_body.return_value = (post, "<p>x</p>")

    response = client.get(BODY_URL, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    assert response.headers["vary"] == "HX-Request"


def test_post_body_not_found(client: TestClient, post_service: MagicMock) -> None:
    post_service.post_body.side_effect = PostNotFound("abc123")

    assert client.get(BODY_URL, headers=HTMX).status_code == 404


def test_post_body_passes_viewer(
    client: TestClient,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post_service.post_body.return_value = (make_post(text="x"), "<p>x</p>")

    client.get(BODY_URL, headers=HTMX)

    post_service.post_body.assert_awaited_once_with("abc123", logged_in)
    post_service.record_visit.assert_not_awaited()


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


SOURCE_URL = "/~anime/abc123/_source"


def test_post_source_htmx(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post(text="**hi** <b>x</b>")
    post_service.post_source.return_value = (post, "**hi** <b>x</b>")

    response = client.get(SOURCE_URL, headers=HTMX)

    assert response.status_code == 200
    assert response.text.strip() == '<pre class="markdown-source">**hi** &lt;b&gt;x&lt;/b&gt;</pre>'
    assert response.headers["vary"] == "HX-Request"
    post_service.post_source.assert_awaited_once_with("abc123", None)


def test_post_source_page(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post(text="**hi**")
    post_service.post_source.return_value = (post, "**hi**")

    response = client.get(SOURCE_URL)

    assert response.status_code == 200
    assert "<title>Source - endless.moe</title>" in response.text
    assert '<a href="/~anime/abc123/ngnl_season_2_announced">Back</a>' in response.text
    assert '<pre class="markdown-source">**hi**</pre>' in response.text
    assert response.headers["vary"] == "HX-Request"


def test_post_source_not_found(client: TestClient, post_service: MagicMock) -> None:
    post_service.post_source.side_effect = PostNotFound("abc123")

    assert client.get(SOURCE_URL).status_code == 404


def test_post_source_passes_viewer(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    client.cookies.set("session", "token")
    viewer = Viewer(id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None)
    auth.current_user.return_value = viewer
    post_service.post_source.return_value = (make_post(text="x"), "x")

    client.get(SOURCE_URL)

    post_service.post_source.assert_awaited_once_with("abc123", viewer)


def test_post_source_route_not_title(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.post_source.return_value = (make_post(text="x"), "x")

    client.get(SOURCE_URL)

    # the titled post page would have looked the post up instead
    post_service.post.assert_not_awaited()


def test_post_source_control(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post(text="body")
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert (
        '<details class="source-control" name="actions-post" hx-get="/~anime/abc123/_source"'
        in text
    )
    assert 'hx-trigger="toggle once"' in text
    assert '<a href="/~anime/abc123/_source">View source</a>' in text


def test_post_source_control_absent_without_text(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post(link="https://example.com/")
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "source-control" not in text
    # logged out: the row holds Link alone
    actions = _actions(text)
    assert actions.startswith('<div class="actions">\n\n<a class="permalink"')
    assert "<details" not in actions


def _preview_body(html: str, field_id: str) -> str:
    start = html.index(f'id="{field_id}-preview-body" hx-ignore>') + len(
        f'id="{field_id}-preview-body" hx-ignore>'
    )
    return html[start : html.index("</div>", start)]


def test_submit_form_has_preview(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    text = client.get("/~anime/submit").text

    assert _preview_body(text, "text") == ""
    assert 'hx-post="/preview/markdown"' in text


@pytest.mark.parametrize("headers", [HTMX, {}])
def test_submit_invalid_preview(
    client: TestClient,
    post_service: MagicMock,
    preview_service: MagicMock,
    logged_in: Viewer,
    headers: dict[str, str],
) -> None:
    post_service.submit.side_effect = SubmissionInvalid(
        {"title": "T", "link": "", "text": "**typed**", "tags": ""},
        {"tags": "Bad tags."},
    )
    preview_service.form_preview.return_value = "<p><strong>typed</strong></p>"

    response = client.post("/~anime/submit", data=FIELDS, headers=headers)

    assert response.status_code == 422
    assert _preview_body(response.text, "text") == "<p><strong>typed</strong></p>"
    preview_service.form_preview.assert_awaited_once_with("**typed**")


def test_post_edit_preview_fetched_on_open(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post(text="**body**")
    post.user_id = 7
    post_service.post.return_value = post
    # the stored HTML has the post's element ids; a copy in the preview would repeat them
    comment_service.thread.return_value = Thread("<p><strong>body</strong></p>", [], 0)

    text = client.get(post.url_path).text

    assert _preview_body(text, "edit-text-post") == ""
    assert "from:'closest details'" in text


@pytest.mark.parametrize("headers", [HTMX, {}])
def test_post_edit_invalid_preview(
    client: TestClient,
    post_service: MagicMock,
    preview_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
    headers: dict[str, str],
) -> None:
    post = make_post()
    post.user_id = 7
    post_service.edit_post.side_effect = PostEditInvalid(
        post, {"title": "X", "text": "typed", "tags": ""}, {"tags": "Bad."}
    )
    preview_service.form_preview.return_value = "<p>typed</p>"

    response = client.post(EDIT_URL, data={"text": "typed"}, headers=headers)

    assert response.status_code == 422
    assert _preview_body(response.text, "edit-text-post") == "<p>typed</p>"
    preview_service.form_preview.assert_awaited_once_with("typed")


GRANT_EDIT_URL = "/~anime/abc123/mod-edit"


TAGS_URL = "/~anime/abc123/tags"


def _tags_section(text: str) -> str:
    start = text.index('<details class="tags-control"')
    return text[start : text.index("</details>", start)]


def test_edit_post_tags_logged_out(client: TestClient, post_service: MagicMock) -> None:
    response = client.post(TAGS_URL, data={"tags": "x"})

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    post_service.edit_post_tags.assert_not_awaited()


def test_edit_post_tags(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post()
    post_service.edit_post_tags.return_value = post

    # the group in the URL is ignored: the post is found by slug
    response = client.post("/~manga/ABC123/tags", data={"tags": "a\nb"})

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    post_service.edit_post_tags.assert_awaited_once_with(
        actor=logged_in, slug="ABC123", tags="a\nb"
    )


def test_edit_post_tags_htmx_swaps_article(
    client: TestClient,
    post_service: MagicMock,
    mod_log_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post(tags=["frieren"])
    post.user_id = 7
    post_service.edit_post_tags.return_value = post
    mod_log_service.post_log.return_value = [_log_entry(actor=logged_in, is_op=True)]

    response = client.post(TAGS_URL, data={"tags": "frieren"}, headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#post"
    assert response.headers["hx-reswap"] == "outerHTML"
    article_at = response.text.index('<article id="post" class="post">')
    log_at = response.text.index('<section id="post-log" class="post-log" hx-swap-oob="true">')
    assert article_at < log_at
    assert "frieren" in response.text[article_at:log_at]
    assert "<summary>Post log (1)</summary>" in response.text
    assert "<html" not in response.text
    mod_log_service.post_log.assert_awaited_once_with(post, logged_in)


def test_edit_post_tags_invalid_htmx(
    client: TestClient,
    post_service: MagicMock,
    mod_log_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post_service.edit_post_tags.side_effect = PostEditInvalid(
        make_post(), {"tags": "typed"}, {"tags": "Bad tags."}
    )

    response = client.post(TAGS_URL, data={"tags": "typed"}, headers=HTMX)

    assert response.status_code == 422
    assert response.text.lstrip().startswith('<form id="tags-form-post"')
    assert 'hx-post="/~anime/abc123/tags"' in response.text
    assert ">typed</textarea>" in response.text
    assert "Bad tags." in response.text
    assert 'aria-invalid="true"' in response.text
    assert "<html" not in response.text
    mod_log_service.post_log.assert_not_awaited()


def test_edit_post_tags_invalid_no_js(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post(tags=["old"])
    post.user_id = 7
    post_service.edit_post_tags.side_effect = PostEditInvalid(
        post, {"tags": "typed"}, {"tags": "Bad tags."}
    )

    response = client.post(TAGS_URL, data={"tags": "typed"})

    assert response.status_code == 422
    assert "<html" in response.text
    section = _tags_section(response.text)
    assert section.startswith(
        '<details class="tags-control" name="actions-post" open>\n  <summary>Change tags</summary>'
    )
    assert ">typed</textarea>" in section
    assert "Bad tags." in section
    assert 'action="/~anime/abc123/tags"' in section
    # the Edit form keeps the post's tags
    assert ">old</textarea>" in _edit_section(response.text)


@pytest.mark.parametrize(
    ("error", "status_code"), [(PostNotFound("abc123"), 404), (NotPostAuthor("abc123"), 403)]
)
def test_edit_post_tags_refused(
    client: TestClient,
    post_service: MagicMock,
    logged_in: Viewer,
    error: Exception,
    status_code: int,
) -> None:
    post_service.edit_post_tags.side_effect = error

    assert client.post(TAGS_URL, data={"tags": "x"}).status_code == status_code


@pytest.mark.parametrize(("user_id", "shown"), [(7, True), (8, False), (None, False)])
def test_post_tags_control_author_only(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    user_id: int | None,
    shown: bool,
) -> None:
    if user_id is not None:
        client.cookies.set("session", "token")
        auth.current_user.return_value = Viewer(
            id=user_id, username="Someone", is_admin=False, grants=frozenset(), ban=None
        )
    post = make_post(text="body", tags=["a", "b"])
    post.user_id = 7
    post.pinned_tags = ["a"]
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert ('action="/~anime/abc123/tags"' in text) is shown
    if shown:
        section = _tags_section(text)
        assert section.startswith('<details class="tags-control" name="actions-post">')
        assert '<form id="tags-form-post"' in section
        assert ">a\nb</textarea>" in section
        assert "Added by a moderator and can't be removed: a." in section
        # besides Edit, after Delete
        assert text.index('class="edit-control"') < text.index('class="delete-control"')
        assert text.index('class="delete-control"') < text.index('class="tags-control"')


def test_post_tags_control_title_grant_author(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.EDIT_TITLE, Grant.EDIT_TAGS, user_id=7)
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert '<details class="tags-control"' in text
    assert "grant-edit-control" not in text


def _grant_section(text: str) -> str:
    start = text.index('<details class="grant-edit-control"')
    return text[start : text.index("</details>", start)]


def _log_in_holder(client: TestClient, auth: MagicMock, *grants: Grant, user_id: int = 9) -> Viewer:
    user = Viewer(id=user_id, username="Helper", is_admin=False, grants=frozenset(grants), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def test_grant_edit_logged_out(client: TestClient, post_service: MagicMock) -> None:
    response = client.post(GRANT_EDIT_URL, data={"title": "x"})

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    post_service.edit_post_by_grant.assert_not_awaited()


def test_grant_edit(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    user = _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.return_value = make_post(title="New")

    # the group in the URL is ignored: the post is found by slug
    response = client.post(
        "/~manga/ABC123/mod-edit", data={"title": "New", "tags": "a\nb", "reason": "why"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/~anime/abc123/new"
    post_service.edit_post_by_grant.assert_awaited_once_with(
        actor=user,
        slug="ABC123",
        title="New",
        tags="a\nb",
        reason="why",
        origin=Origin("testclient", "testclient"),
    )


def test_grant_edit_htmx_tags_only_swaps_article(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    mod_log_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    holder = _log_in_holder(client, auth, Grant.EDIT_TAGS)
    post = make_post(tags=["frieren"])
    post_service.edit_post_by_grant.return_value = post

    response = client.post(GRANT_EDIT_URL, data={"tags": "frieren"}, headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#post"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert response.text.lstrip().startswith('<article id="post" class="post">')
    assert "<li>frieren</li>" in response.text
    assert '<section id="post-log" class="post-log" hx-swap-oob="true">' in response.text
    mod_log_service.post_log.assert_awaited_once_with(post, holder)


def test_grant_edit_htmx_with_title_redirects(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.return_value = make_post()

    response = client.post(GRANT_EDIT_URL, data={"title": "New", "tags": "a"}, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/~anime/abc123/ngnl_season_2_announced"


def test_grant_edit_absent_fields_are_none(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.return_value = make_post()

    client.post(GRANT_EDIT_URL)

    assert post_service.edit_post_by_grant.await_args is not None
    kwargs = post_service.edit_post_by_grant.await_args.kwargs
    assert (kwargs["title"], kwargs["tags"], kwargs["reason"]) == (None, None, "")


def test_grant_edit_invalid_htmx(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.side_effect = PostEditInvalid(
        make_post(), {"tags": "typed", "reason": "my reason"}, {"tags": "Bad tags."}
    )

    response = client.post(GRANT_EDIT_URL, data={"tags": "typed"}, headers=HTMX)

    assert response.status_code == 422
    assert response.text.lstrip().startswith('<form id="grant-edit-form-post"')
    assert 'hx-post="/~anime/abc123/mod-edit"' in response.text
    assert ">typed</textarea>" in response.text
    assert "Bad tags." in response.text
    assert 'value="my reason"' in response.text
    # only the submitted fields
    assert 'name="title"' not in response.text
    assert "<html" not in response.text


def test_grant_edit_invalid_no_js(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.side_effect = PostEditInvalid(
        make_post(), {"title": "", "reason": ""}, {"title": "Bad title."}
    )

    response = client.post(GRANT_EDIT_URL, data={"title": ""})

    assert response.status_code == 422
    assert "<html" in response.text
    section = _grant_section(response.text)
    assert section.startswith('<details class="grant-edit-control" name="actions-post" open>')
    assert "Bad title." in section
    assert 'name="tags"' not in section


@pytest.mark.parametrize(
    ("error", "status_code"), [(PostNotFound("abc123"), 404), (NotAllowed(), 403)]
)
def test_grant_edit_refused(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    error: Exception,
    status_code: int,
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.side_effect = error

    assert client.post(GRANT_EDIT_URL, data={"title": "x"}).status_code == status_code


@pytest.mark.parametrize(
    ("grants", "user_id", "title", "tags"),
    [
        ((Grant.ALL,), 9, True, True),
        ((Grant.EDIT_TAGS,), 9, False, True),
        ((Grant.EDIT_TITLE,), 9, True, False),
    ],
)
def test_grant_edit_control_fields(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    grants: tuple[Grant, ...],
    user_id: int,
    title: bool,
    tags: bool,
) -> None:
    _log_in_holder(client, auth, *grants, user_id=user_id)
    post = make_post(tags=["a", "b"])
    post.user_id = 7
    post_service.post.return_value = post

    section = _grant_section(client.get(post.url_path).text)

    assert section.startswith('<details class="grant-edit-control" name="actions-post">')
    assert "<summary>Change tags or title</summary>" in section
    assert 'action="/~anime/abc123/mod-edit"' in section
    assert ('name="title"' in section) is title
    assert ('value="NGNL season 2 announced"' in section) is title
    assert ('name="tags"' in section) is tags
    assert (">a\nb</textarea>" in section) is tags
    assert 'name="reason"' in section
    assert "Shown in the moderation log, not the post log." in section


@pytest.mark.parametrize("grant", list(Grant))
def test_grant_edit_control_absent_on_own_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    grant: Grant,
) -> None:
    # on their own post a holder uses the author's form
    _log_in_holder(client, auth, grant, user_id=7)
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "grant-edit-control" not in text
    assert 'class="edit-control"' in text


@pytest.mark.parametrize(
    ("grants", "shown"),
    [((Grant.EDIT_TITLE,), True), ((Grant.ALL,), True), ((Grant.EDIT_TAGS,), False), ((), False)],
)
def test_author_form_title_after_grace_with_grant(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    grants: tuple[Grant, ...],
    shown: bool,
) -> None:
    _log_in_holder(client, auth, *grants, user_id=7)
    post = make_post()
    post.user_id = 7
    post.created_at = datetime.now(UTC) - timedelta(hours=1)
    post_service.post.return_value = post

    section = _edit_section(client.get(post.url_path).text)

    assert ('name="title"' in section) is shown


@pytest.mark.parametrize("logged_in_as", [None, "member"])
def test_grant_edit_control_absent_without_grants(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in_as: str | None,
) -> None:
    if logged_in_as is not None:
        _log_in_holder(client, auth)
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "grant-edit-control" not in text
    assert "/mod-edit" not in text


def test_grant_edit_control_absent_on_deleted_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None
    )
    post = make_post()
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread("<p>text</p>", [], 0)

    assert "grant-edit-control" not in client.get(post.url_path).text


@pytest.mark.parametrize(("pinned", "shown"), [(["spoilers", "news"], True), ([], False)])
def test_author_form_pinned_line(
    client: TestClient,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
    pinned: list[str],
    shown: bool,
) -> None:
    post = make_post(tags=["spoilers", "news"])
    post.user_id = 7
    post.pinned_tags = pinned
    post_service.post.return_value = post

    section = _edit_section(client.get(post.url_path).text)

    line = (
        '<p class="form-hint" id="edit-tags-pinned-post">'
        "Added by a moderator and can't be removed: spoilers, news.</p>"
    )
    assert (line in section) is shown
    assert ("edit-tags-hint-post edit-tags-pinned-post" in section) is shown


def _log_entry(**overrides: object) -> LogEntry:
    values: dict[str, object] = {
        "slug": "ent111",
        "created_at": datetime(2026, 11, 15, 12, 0, tzinfo=UTC),
        "action": "post_tags_edited",
        "actor": User(id=8, username="Helper"),
        "is_op": False,
        "description": "added tag 'spoilers'",
        "reason": None,
        "redact_slug": "ent111",
        "post": None,
        "target_user": None,
    }
    return LogEntry(**(values | overrides))  # type: ignore[arg-type]


def _sidebar(html: str) -> str:
    return html[html.index('<aside id="sidebar" popover>') :]


def test_post_page_shows_post_log(
    client: TestClient,
    post_service: MagicMock,
    mod_log_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post()
    post_service.post.return_value = post
    author_entry = _log_entry(
        slug="ent222",
        action="post_title_edited",
        actor=User(id=7, username="MyUser"),
        is_op=True,
        description='changed the title from "Old" to "New"',
    )
    mod_log_service.post_log.return_value = [author_entry, _log_entry()]

    text = client.get(post.url_path).text

    sidebar = _sidebar(text)
    assert '<section id="post-log" class="post-log">' in sidebar
    assert "<summary>Post log (2)</summary>" in sidebar
    assert "added tag &#39;spoilers&#39;" in sidebar
    assert "changed the title from &#34;Old&#34; to &#34;New&#34;" in sidebar
    assert '<a class="log-user" href="/user/MyUser">MyUser</a> (OP)' in sidebar
    assert '<a class="log-user" href="/user/Helper">Helper</a>\n' in sidebar
    assert "Reason:" not in sidebar
    # the log is in the sidebar only, not the article
    assert "Post log" not in text[: text.index('<aside id="sidebar" popover>')]
    mod_log_service.post_log.assert_awaited_once_with(post, logged_in)


def test_post_page_empty_post_log(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post()
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    # logged out, the sidebar holds only the empty section, which main.css hides
    sidebar = _sidebar(text)
    assert '<section id="post-log" class="post-log"></section>' in sidebar
    assert "Post log" not in text


def test_post_log_logged_out_unlinked(
    client: TestClient,
    post_service: MagicMock,
    mod_log_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    post = make_post()
    post_service.post.return_value = post
    mod_log_service.post_log.return_value = [_log_entry()]

    sidebar = _sidebar(client.get(post.url_path).text)

    assert '<span class="log-user">Helper</span>' in sidebar
    assert 'href="/user/Helper"' not in sidebar
    mod_log_service.post_log.assert_awaited_once_with(post, None)


def test_post_log_absent_on_hidden_post(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    post = make_post()
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    assert 'id="post-log"' not in client.get(post.url_path).text


def test_post_log_redact_control(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    mod_log_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post()
    post_service.post.return_value = post
    mod_log_service.post_log.return_value = [_log_entry()]
    # a grant-holder never gets it
    assert "redact-control" not in client.get(post.url_path).text

    auth.current_user.return_value = Viewer(
        id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None
    )
    sidebar = _sidebar(client.get(post.url_path).text)
    assert '<details class="redact-control">' in sidebar
    assert 'action="/mod/post-log/ent111/redact"' in sidebar
    assert 'name="back"' not in sidebar

    mod_log_service.post_log.return_value = [_log_entry(redact_slug=None)]
    assert "redact-control" not in client.get(post.url_path).text


def test_edit_post_htmx_swaps_post_log(
    client: TestClient,
    post_service: MagicMock,
    mod_log_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post(tags=["spoilers"])
    post_service.edit_post.return_value = post
    mod_log_service.post_log.return_value = [_log_entry(actor=logged_in, is_op=True)]

    response = client.post(EDIT_URL, data={"text": "", "tags": "spoilers"}, headers=HTMX)

    assert response.status_code == 200
    article_at = response.text.index('<article id="post" class="post">')
    log_at = response.text.index('<section id="post-log" class="post-log" hx-swap-oob="true">')
    assert article_at < log_at
    assert "<summary>Post log (1)</summary>" in response.text
    assert "(OP)" in response.text
    mod_log_service.post_log.assert_awaited_once_with(post, logged_in)


def test_edit_post_invalid_htmx_has_no_post_log(
    client: TestClient,
    post_service: MagicMock,
    mod_log_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post_service.edit_post.side_effect = PostEditInvalid(
        make_post(), {"text": "", "tags": "a"}, {"tags": "Bad tag."}
    )

    response = client.post(EDIT_URL, data={"text": "", "tags": "a"}, headers=HTMX)

    assert response.status_code == 422
    assert "post-log" not in response.text
    mod_log_service.post_log.assert_not_awaited()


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


# moderation: removal

MOD_ORIGIN = Origin("testclient", "testclient")


@pytest.mark.parametrize(("action", "removed"), [("remove", True), ("restore", False)])
def test_moderate_post(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    action: str,
    removed: bool,
) -> None:
    holder = _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    moderation_service.set_post_removed.return_value = post

    response = client.post(f"/~manga/ABC123/mod/{action}", data={"reason": "spam"})

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    moderation_service.set_post_removed.assert_awaited_once_with(
        actor=holder, slug="ABC123", removed=removed, reason="spam", origin=MOD_ORIGIN
    )


def test_moderate_post_htmx(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    moderation_service.set_post_removed.return_value = post

    response = client.post("/~anime/abc123/mod/remove", headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == post.url_path


@pytest.mark.parametrize("headers", [{}, HTMX])
@pytest.mark.parametrize(
    ("action", "origin"),
    [("lock", "/mod/reports?after=abc123"), ("restore", "/mod/mail/cv2abc34")],
)
def test_moderate_post_origin_mod_page(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    headers: dict[str, str],
    action: str,
    origin: str,
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE, Grant.POST_LOCK)
    moderation_service.set_post_locked.return_value = make_post()
    moderation_service.set_post_removed.return_value = make_post()

    response = client.post(
        f"/~anime/abc123/mod/{action}", data={"reason": ""}, headers={**headers, **_from(origin)}
    )

    # see_other: a 303, or an htmx redirect; never the post
    if headers:
        assert response.status_code == 204
        assert response.headers["hx-redirect"] == origin
    else:
        assert response.status_code == 303
        assert response.headers["location"] == origin


@pytest.mark.parametrize(
    ("back", "referer"),
    [
        ("", "http://testserver/~anime/abc123"),
        ("", "http://testserver//evil.example"),
        ("", "https://evil.example/"),
        ("", "http://testserver/\\evil"),
        ("", "http://user@testserver/"),
        ("", "http://testserver.evil.example/~anime"),
        ("", "http://testserver/~anime?sort=junk"),
        # a non-empty back that fails gives no origin, never the Referer's
        ("//evil.example", "http://testserver/~anime?sort=new"),
        ("item", "http://testserver/~anime?sort=new"),
        ("mail-cv2abc34", None),
    ],
)
def test_moderate_post_origin_ignored(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    back: str,
    referer: str | None,
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    moderation_service.set_post_removed.return_value = post

    response = client.post(
        "/~anime/abc123/mod/remove",
        data={"back": back},
        headers={"referer": referer} if referer else {},
    )

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path


def test_moderate_post_unknown_action(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)

    assert client.post("/~anime/abc123/mod/explode").status_code == 404
    moderation_service.set_post_removed.assert_not_awaited()


def test_moderate_post_logged_out(client: TestClient, moderation_service: MagicMock) -> None:
    response = client.post("/~anime/abc123/mod/remove")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    moderation_service.set_post_removed.assert_not_awaited()


def test_moderate_post_not_allowed(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock
) -> None:
    moderation_service.set_post_removed.side_effect = NotAllowed

    assert client.post("/~anime/abc123/mod/remove").status_code == 403


def test_moderate_post_not_found(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock
) -> None:
    moderation_service.set_post_removed.side_effect = PostNotFound("abc123")

    assert client.post("/~anime/abc123/mod/remove").status_code == 404


def test_moderate_post_invalid_reason(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock
) -> None:
    moderation_service.set_post_removed.side_effect = ValueError("Reasons may be at most 500.")

    response = client.post("/~anime/abc123/mod/remove", data={"reason": "a" * 501})

    assert response.status_code == 422


POST_NOTE_CONTROL = (
    '<details id="mod-note-control-post-abc123" class="mod-note-control" name="mod-post-abc123">'
)


def _mod_tools(html: str) -> str:
    """Return the post's Mod menu, the last control in its actions row."""
    start = html.index('<details class="post-mod-menu" name="actions-post">')
    return html[start : html.index("</article>", start)]


@pytest.mark.parametrize("grants", [(), (Grant.COMMENT_REMOVE, Grant.COMMENT_LOCK)])
def test_mod_tools_absent_for_member(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    grants: tuple[Grant, ...],
) -> None:
    _log_in_holder(client, auth, *grants)
    post = make_post()
    post_service.post.return_value = post

    assert 'class="post-mod-menu"' not in client.get(post.url_path).text


def test_mod_tools_absent_logged_out(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post()
    post_service.post.return_value = post

    assert 'class="post-mod-menu"' not in client.get(post.url_path).text


def test_mod_tools_absent_on_deleted_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    assert 'class="post-mod-menu"' not in client.get(post.url_path).text


def test_mod_tools_remove(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    post_service.post.return_value = post

    tools = _mod_tools(client.get(post.url_path).text)

    assert "<summary>Remove</summary>" in tools
    path = "/~anime/abc123/mod/remove"
    form = f'<form id="remove-form-post-abc123" method="post" action="{path}"'
    assert f"{form} {_hx_form(path)}>" in tools
    assert 'name="reason" type="text" maxlength="500"' in tools
    assert '<button class="btn btn-primary" type="submit">Remove</button>' in tools


def test_mod_tools_restore_on_hidden_removed_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post_service.post.return_value = _removed_post(make_post)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    tools = _mod_tools(client.get("/~anime/abc123").text)

    assert "<summary>Restore</summary>" in tools
    assert 'action="/~anime/abc123/mod/restore"' in tools


def test_post_log_shown_on_hidden_removed_post(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    mod_log_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    post_service.post.return_value = _removed_post(make_post)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)
    mod_log_service.post_log.return_value = [
        _log_entry(action="post_removed", actor=None, description="removed the post")
    ]

    sidebar = _sidebar(client.get("/~anime/abc123").text)

    assert '<span class="log-user">a moderator</span>' in sidebar
    assert "removed the post" in sidebar


# moderation: locking


@pytest.mark.parametrize(("action", "locked"), [("lock", True), ("unlock", False)])
def test_moderate_post_lock(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    action: str,
    locked: bool,
) -> None:
    holder = _log_in_holder(client, auth, Grant.POST_LOCK)
    post = make_post()
    moderation_service.set_post_locked.return_value = post

    response = client.post(f"/~manga/ABC123/mod/{action}", data={"reason": "heated"})

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    moderation_service.set_post_locked.assert_awaited_once_with(
        actor=holder, slug="ABC123", locked=locked, reason="heated", origin=MOD_ORIGIN
    )
    moderation_service.set_post_removed.assert_not_awaited()


def test_moderate_post_lock_not_allowed(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock
) -> None:
    moderation_service.set_post_locked.side_effect = NotAllowed

    assert client.post("/~anime/abc123/mod/lock").status_code == 403


def test_moderate_post_lock_invalid_reason(
    client: TestClient, logged_in: Viewer, moderation_service: MagicMock
) -> None:
    moderation_service.set_post_locked.side_effect = ValueError("Reasons may be at most 500.")

    assert client.post("/~anime/abc123/mod/lock").status_code == 422


def test_mod_tools_lock(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.POST_LOCK)
    post = make_post()
    post_service.post.return_value = post

    tools = _mod_tools(client.get(post.url_path).text)

    assert "<summary>Lock comments</summary>" in tools
    path = "/~anime/abc123/mod/lock"
    form = f'<form id="lock-form-post-abc123" method="post" action="{path}"'
    assert f"{form} {_hx_form(path)}>" in tools
    assert '<button class="btn btn-primary" type="submit">Lock comments</button>' in tools
    assert "Remove" not in tools


def test_mod_tools_unlock(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.POST_LOCK)
    post = make_post()
    post.locked_at = DELETED_AT
    post_service.post.return_value = post

    tools = _mod_tools(client.get(post.url_path).text)

    assert "<summary>Unlock comments</summary>" in tools
    assert 'action="/~anime/abc123/mod/unlock"' in tools


def test_mod_tools_remove_and_lock(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE, Grant.POST_LOCK)
    post = make_post()
    post_service.post.return_value = post

    tools = _mod_tools(client.get(post.url_path).text)

    assert 'action="/~anime/abc123/mod/remove"' in tools
    assert 'action="/~anime/abc123/mod/lock"' in tools
    # labels and fields keep distinct ids
    assert 'id="remove-reason-post-abc123"' in tools
    assert 'id="lock-reason-post-abc123"' in tools


def test_mod_tools_lock_on_hidden_removed_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    # a lock-holder can't see the removed post, and can still lock it
    _log_in_holder(client, auth, Grant.POST_LOCK)
    post_service.post.return_value = _removed_post(make_post)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get("/~anime/abc123").text
    tools = _mod_tools(text)

    assert "Secret title" not in text
    assert 'action="/~anime/abc123/mod/lock"' in tools
    assert "restore" not in tools


def test_mod_tools_lock_absent_on_deleted_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_LOCK)
    post = make_post()
    post.deleted_at = DELETED_AT
    post.locked_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get(post.url_path).text

    assert 'class="post-mod-menu"' not in text
    # a deleted post's comments are closed, locked or not
    assert "Comments are locked." not in text


# moderation: admin deletion


def _log_in_admin(client: TestClient, auth: MagicMock) -> Viewer:
    admin = Viewer(id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = admin
    return admin


def test_moderate_post_delete(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    admin = _log_in_admin(client, auth)
    post = make_post()
    post.deleted_at = DELETED_AT
    moderation_service.admin_delete_post.return_value = post

    response = client.post("/~manga/ABC123/mod/delete", data={"reason": "illegal"})

    assert response.status_code == 303
    # slugless now that it's deleted
    assert response.headers["location"] == "/~anime/abc123"
    moderation_service.admin_delete_post.assert_awaited_once_with(
        actor=admin, slug="ABC123", reason="illegal", origin=MOD_ORIGIN
    )
    moderation_service.set_post_removed.assert_not_awaited()
    moderation_service.set_post_locked.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "code"),
    [(NotAllowed(), 403), (PostNotFound("abc123"), 404), (ValueError("too long"), 422)],
)
def test_moderate_post_delete_refused(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    error: Exception,
    code: int,
) -> None:
    moderation_service.admin_delete_post.side_effect = error

    assert client.post("/~anime/abc123/mod/delete").status_code == code


def test_mod_tools_delete_for_admin(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_admin(client, auth)
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    tools = _mod_tools(client.get(post.url_path).text)

    assert '<details class="delete-control admin-delete" name="mod-post-abc123">' in tools
    assert "<p>This can't be undone.</p>" in tools
    path = "/~anime/abc123/mod/delete"
    form = f'<form id="delete-form-post-abc123" method="post" action="{path}"'
    assert f"{form} {_hx_form(path)}>" in tools
    assert 'id="delete-reason-post-abc123" name="reason" type="text" maxlength="500"' in tools
    assert '<button class="btn btn-danger" type="submit">Delete this post</button>' in tools


def test_mod_tools_delete_absent_for_all_grant(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    tools = _mod_tools(client.get(post.url_path).text)

    assert "mod/remove" in tools
    assert "mod/delete" not in tools


def test_mod_tools_delete_absent_on_own_post(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    admin = _log_in_admin(client, auth)
    post = make_post()
    post.user_id = admin.id
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "mod/delete" not in text
    # the author's own control
    assert 'action="/~anime/abc123/delete"' in text


def test_mod_tools_admin_on_deleted_post_note_only(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_admin(client, auth)
    post = make_post()
    post.user_id = 7
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post

    tools = _mod_tools(client.get(post.url_path).text)

    assert POST_NOTE_CONTROL in tools
    for action in ("mod/delete", "mod/remove", "mod/lock"):
        assert action not in tools


def test_mod_menu_after_report(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(
        client, auth, Grant.POST_REMOVE, Grant.POST_LOCK, Grant.USER_BAN, Grant.USER_MOD_NOTES
    )
    post = _authored(make_post(), 8, "B")
    post_service.post.return_value = post

    text = client.get(post.url_path).text
    actions = _actions(text)
    tools = _mod_tools(text)

    assert actions.index('<details class="report-control"') < actions.index(
        '<details class="post-mod-menu" name="actions-post">'
    )
    assert '<summary>Mod</summary>\n<div class="post-mod-actions">' in tools
    order = [
        '<details class="mod-control" name="mod-post-abc123">\n  <summary>Remove</summary>',
        '<details class="mod-control" name="mod-post-abc123">\n  <summary>Lock comments</summary>',
        POST_NOTE_CONTROL,
        BAN_LINK,
    ]
    positions = [tools.index(item) for item in order]
    assert positions == sorted(positions)
    assert "post-mod-tools" not in text
    # the sidebar's Moderation section is the only one
    assert text.count("<h2>Moderation</h2>") == 1


def test_mod_menu_admin_on_others_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_admin(client, auth)
    post = _distinguished_post(make_post)
    post_service.post.return_value = post
    edits = [PostEdit(created_at=datetime(2026, 10, 19, tzinfo=UTC), text="old", tags=[])]
    comment_service.thread.return_value = Thread(None, [], 0, post_edits=edits)

    tools = _mod_tools(client.get(post.url_path).text)

    order = [
        _distinguish_form("undistinguish", None, "Undistinguish"),
        '<details class="edit-versions" name="mod-post-abc123">',
        '<details class="delete-control admin-delete" name="mod-post-abc123">',
    ]
    positions = [tools.index(item) for item in order]
    assert positions == sorted(positions)


def test_mod_menu_own_post_distinguish(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.DISTINGUISH, user_id=7)
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    tools = _mod_tools(client.get(post.url_path).text)

    assert _distinguish_form("distinguish", "moderator", "Distinguish") in tools


def test_post_actions_link_first(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE, user_id=7)
    post = make_post(text="words")
    post.user_id = 7
    post_service.post.return_value = post

    actions = _actions(client.get(post.url_path).text)

    assert actions.startswith(
        f'<div class="actions">\n\n<a class="permalink" href="{post.url_path}">Link</a>'
    )
    order = [
        '<a class="permalink"',
        '<details class="edit-control" name="actions-post">',
        '<details class="delete-control" name="actions-post">',
        '<details class="source-control" name="actions-post"',
        '<details class="post-mod-menu" name="actions-post">',
    ]
    positions = [actions.index(item) for item in order]
    assert positions == sorted(positions)


def test_post_actions_on_hidden_removed_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_LOCK)
    post = _removed_post(make_post)
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get(post.url_path).text
    article = text[text.index('<article class="post">') : text.index("</article>")]

    assert '<h1 class="heading-main">[removed]</h1>' in text
    assert "Secret title" not in text
    assert '<details class="post-mod-menu" name="actions-post">' in article
    assert "<summary>Lock comments</summary>" in article
    assert 'class="permalink"' not in article
    assert "source-control" not in article
    assert "report-control" not in article
    assert "grant-edit-control" not in article


def test_post_actions_no_mod_menu_for_member(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth)
    post = make_post()
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert '<details class="report-control" name="actions-post">' in _actions(text)
    assert "post-mod-menu" not in text
    assert "<summary>Mod</summary>" not in text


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


def test_no_note_badge_for_member(
    client: TestClient,
    logged_in: Viewer,
    post_service: MagicMock,
    mod_note_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    post = _authored(make_post(), 8, "B")
    post_service.front_page.return_value = PostPage([post], None)
    post_service.post.return_value = post

    for path in ("/", post.url_path):
        text = client.get(path).text
        for marker in ("mod-note-badge", "/mod/notes", "Add mod note"):
            assert marker not in text


def test_no_note_badge_for_deleted_author(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    mod_note_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    post = make_post()
    post.user_id = 8
    post.user = User(id=8, username=None, deleted_at=DELETED_AT)
    post_service.post.return_value = post
    mod_note_service.summaries.return_value = {8: ModNoteSummary(1, "ban", "Ban", None, NOTE_AT)}

    text = client.get(post.url_path).text

    assert "mod-note-badge" not in text
    assert "Add mod note" not in text


def test_no_note_badge_on_hidden_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    # removed, and the holder lacks the remove grant: only group and time show
    _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    post = _authored(_removed_post(make_post), 8, "B")
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)
    mod_note_service.summaries.return_value = {8: ModNoteSummary(1, "ban", "Ban", None, NOTE_AT)}

    text = client.get(post.url_path).text

    assert "mod-note-badge" not in text
    assert "Add mod note" not in text
    assert 'class="post-mod-menu"' not in text


def test_post_note_control_for_holder(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    mod_note_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    holder = _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    post = _authored(make_post(), 8, "B")
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    mod_note_service.summaries.assert_awaited_once_with(holder, {8})
    assert '<span id="mod-note-badge-post-abc123" class="mod-note-badge-slot"></span>' in text
    tools = _mod_tools(text)
    assert POST_NOTE_CONTROL in tools
    assert 'hx-post="/mod/notes/B"' in tools
    assert 'hx-target="closest details"' in tools
    assert '<input type="hidden" name="post" value="abc123">' in tools
    assert 'name="comment"' not in tools
    # the holder has no other moderation grant
    assert "mod/remove" not in tools


def test_post_note_control_on_removed_post_holder_sees(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.USER_MOD_NOTES, Grant.POST_REMOVE)
    post = _authored(_removed_post(make_post), 8, "B")
    post_service.post.return_value = post

    tools = _mod_tools(client.get(post.url_path).text)

    assert POST_NOTE_CONTROL in tools
    assert '<input type="hidden" name="post" value="abc123">' in tools


def test_edit_post_htmx_article_has_badge(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    mod_note_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    holder = _log_in_holder(client, auth, Grant.USER_MOD_NOTES)
    post = _authored(make_post(text="new words"), holder.id, "Helper")
    post.text_html = "<p>new words</p>"
    post_service.edit_post.return_value = post
    mod_note_service.summaries.return_value = {
        holder.id: ModNoteSummary(1, "helpful_user", "Helpful user", None, NOTE_AT)
    }

    response = client.post(EDIT_URL, data={"text": "new words"}, headers=HTMX)

    mod_note_service.summaries.assert_awaited_once_with(holder, {holder.id})
    assert '<span id="mod-note-badge-post-abc123" class="mod-note-badge-slot">' in response.text
    assert 'class="mod-note-badge mod-note-helpful_user"' in response.text


# bans

BAN_LINK = '<a class="ban-link" href="/mod/bans/B?post=abc123">Ban</a>'


def test_post_ban_link(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.USER_BAN)
    post = _authored(make_post(), 8, "B")
    post_service.post.return_value = post

    tools = _mod_tools(client.get(post.url_path).text)

    assert BAN_LINK in tools
    # the holder has no other moderation grant
    assert "Add mod note" not in tools
    assert "mod/remove" not in tools


@pytest.mark.parametrize("grants", [(), (Grant.USER_MOD_NOTES, Grant.POST_REMOVE)])
def test_no_ban_link_without_grant(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    grants: tuple[Grant, ...],
) -> None:
    _log_in_holder(client, auth, *grants)
    post = _authored(make_post(), 8, "B")
    post_service.post.return_value = post

    assert "/mod/bans" not in client.get(post.url_path).text


def test_no_ban_link_for_deleted_author(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.USER_BAN)
    post = make_post()
    post.user_id = 8
    post.user = User(id=8, username=None, deleted_at=DELETED_AT)
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "/mod/bans" not in text
    assert 'class="post-mod-menu"' not in text


def test_no_ban_link_on_hidden_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    # removed, and the holder lacks the remove grant
    _log_in_holder(client, auth, Grant.USER_BAN)
    post = _authored(_removed_post(make_post), 8, "B")
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get(post.url_path).text

    assert "/mod/bans" not in text
    assert 'class="post-mod-menu"' not in text


# distinguishing


@pytest.mark.parametrize(
    ("data", "distinguished_as"),
    [
        ({}, DistinguishedAs.MODERATOR),
        ({"as": "moderator"}, DistinguishedAs.MODERATOR),
        ({"as": "admin", "reason": "ignored"}, DistinguishedAs.ADMIN),
    ],
)
def test_distinguish_post(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    data: dict[str, str],
    distinguished_as: DistinguishedAs,
) -> None:
    holder = _log_in_holder(client, auth, Grant.DISTINGUISH)
    post = make_post()
    moderation_service.set_post_distinguished.return_value = post

    response = client.post("/~manga/ABC123/mod/distinguish", data=data)

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    moderation_service.set_post_distinguished.assert_awaited_once_with(
        actor=holder, slug="ABC123", distinguished_as=distinguished_as, origin=MOD_ORIGIN
    )


def test_undistinguish_post(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    admin = _log_in_admin(client, auth)
    post = make_post()
    moderation_service.set_post_distinguished.return_value = post

    response = client.post("/~anime/abc123/mod/undistinguish", data={"as": "admin"})

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    moderation_service.set_post_distinguished.assert_awaited_once_with(
        actor=admin, slug="abc123", distinguished_as=None, origin=MOD_ORIGIN
    )
    moderation_service.set_post_removed.assert_not_awaited()


def test_distinguish_post_bad_value(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock
) -> None:
    _log_in_holder(client, auth, Grant.DISTINGUISH)

    response = client.post("/~anime/abc123/mod/distinguish", data={"as": "owner"})

    assert response.status_code == 422
    moderation_service.set_post_distinguished.assert_not_awaited()


@pytest.mark.parametrize(("error", "code"), [(NotAllowed(), 403), (PostNotFound("abc123"), 404)])
def test_distinguish_post_refused(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    error: Exception,
    code: int,
) -> None:
    moderation_service.set_post_distinguished.side_effect = error

    assert client.post("/~anime/abc123/mod/distinguish").status_code == code


def _distinguished_post(
    make_post: Callable[..., Post], value: str = "moderator", **overrides: object
) -> Post:
    post = make_post(**overrides)
    post.user_id = 7
    post.distinguished_as = value
    return post


def _article(html: str) -> str:
    start = html.index('<article id="post"')
    return html[start : html.index("</article>", start)]


@pytest.mark.parametrize(("value", "label"), [("moderator", "Moderator"), ("admin", "Admin")])
def test_post_distinguished_mark(
    client: TestClient,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    value: str,
    label: str,
) -> None:
    post = _distinguished_post(make_post, value)
    post_service.post.return_value = post

    article = _article(client.get(post.url_path).text)

    assert f'<article id="post" class="post official official-{value}">' in article
    author = '<span class="post-author">MyUser</span>'
    mark = f'<span class="official-label official-{value}">{label}</span>'
    assert article.index(author) < article.index(mark)


def test_post_undistinguished_no_mark(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post()
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert '<article id="post" class="post">' in text
    assert "official" not in _article(text)


def test_listing_label_only(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.front_page.return_value = PostPage([_distinguished_post(make_post, "admin")], None)

    text = client.get("/").text

    assert '<span class="official-label official-admin">Admin</span>' in text
    assert '<article id="post-item-abc123" class="post-listing-item">' in text
    assert "official official-" not in text


def test_no_mark_on_placeholder_removed_post(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    post = _removed_post(make_post)
    post.user_id = 7
    post.distinguished_as = "moderator"
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get("/~anime/abc123").text

    assert "[removed]" in text
    assert "official" not in text[: text.index('<aside id="sidebar" popover>')]


def test_no_mark_on_placeholder_deleted_post(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = _distinguished_post(make_post)
    post.user_id = 8
    post.deleted_at = DELETED_AT
    post.admin_deleted = True
    post_service.post.return_value = post
    post_service.front_page.return_value = PostPage([post], None)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    page = client.get("/~anime/abc123").text
    listing = client.get("/").text

    assert "[deleted]" in page
    assert "official" not in page[: page.index('<aside id="sidebar" popover>')]
    assert "[deleted]" in listing
    assert "official" not in listing


def test_post_label_beside_deleted_author(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = _distinguished_post(make_post)
    post.user.deleted_at = DELETED_AT
    post_service.post.return_value = post

    article = _article(client.get(post.url_path).text)

    assert re.search(
        r'<span class="post-author">\[deleted\]</span></span>\s*'
        r'<span class="official-label official-moderator">Moderator</span>',
        article,
    )


def _actions(html: str) -> str:
    article = _article(html)
    start = article.find('<div class="actions">')
    return "" if start == -1 else article[start:]


def _hx_form(action: str) -> str:
    """Return the form_attrs macro's attributes for a form posting to `action`."""
    return (
        f'hx-post="{action}" hx-target="this" hx-swap="outerHTML" hx-status:4xx="swap:none"'
        ' hx-status:5xx="swap:none" hx-status:422="swap:outerHTML"'
        ' hx-status:429="swap:outerHTML" hx-disable="find [type=submit]"'
    )


def _distinguish_form(action: str, value: str | None, word: str) -> str:
    hidden = f'\n  <input type="hidden" name="as" value="{value}">' if value else ""
    path = f"/~anime/abc123/mod/{action}"
    return (
        f'<form class="distinguish-control" method="post" action="{path}" {_hx_form(path)}>'
        f'{hidden}\n  <button type="submit">{word}</button>\n</form>'
    )


def test_post_distinguish_control_holder(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.DISTINGUISH, user_id=7)
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    tools = _mod_tools(client.get(post.url_path).text)

    assert _distinguish_form("distinguish", "moderator", "Distinguish") in tools
    assert "as admin" not in tools
    assert "undistinguish" not in tools


def test_post_distinguish_control_admin(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    admin = _log_in_admin(client, auth)
    post = make_post()
    post.user_id = admin.id
    post_service.post.return_value = post

    tools = _mod_tools(client.get(post.url_path).text)

    assert _distinguish_form("distinguish", "moderator", "Distinguish as moderator") in tools
    assert _distinguish_form("distinguish", "admin", "Distinguish as admin") in tools


@pytest.mark.parametrize(("grants", "user_id"), [((Grant.DISTINGUISH,), 9), ((), 7)])
def test_post_distinguish_control_absent(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    grants: tuple[Grant, ...],
    user_id: int,
) -> None:
    # a holder on someone else's post; the author without the grant
    _log_in_holder(client, auth, *grants, user_id=user_id)
    post = make_post()
    post.user_id = 7
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "distinguish" not in text


def test_post_undistinguish_control_author(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.DISTINGUISH, user_id=7)
    post = _distinguished_post(make_post)
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert _distinguish_form("undistinguish", None, "Undistinguish") in _mod_tools(text)
    assert "mod/distinguish" not in text


def test_post_undistinguish_control_admin_in_mod_menu(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_admin(client, auth)
    post = _distinguished_post(make_post)
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert _distinguish_form("undistinguish", None, "Undistinguish") in _mod_tools(text)
    assert "mod/distinguish" not in text


def test_post_undistinguish_control_absent_for_former_holder(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, user_id=7)
    post = _distinguished_post(make_post)
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "distinguish-control" not in text
    # the mark stays
    assert '<span class="official-label official-moderator">Moderator</span>' in text


def test_post_distinguish_controls_absent_on_deleted(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    admin = _log_in_admin(client, auth)
    marked = _distinguished_post(make_post)
    marked.deleted_at = DELETED_AT
    own = make_post()
    own.user_id = admin.id
    own.deleted_at = DELETED_AT

    for post in (marked, own):
        post_service.post.return_value = post
        assert "distinguish-control" not in client.get(post.url_path).text


def test_post_log_comment_link(
    client: TestClient,
    post_service: MagicMock,
    mod_log_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    post = make_post()
    post_service.post.return_value = post
    mod_log_service.post_log.return_value = [
        _log_entry(
            action="comment_distinguished",
            description="marked a comment as official (Moderator)",
            comment=Comment(slug="k3x9qa"),
            redact_slug=None,
        )
    ]

    sidebar = _sidebar(client.get(post.url_path).text)

    assert (
        '<span class="log-description">marked <a href="#comment-k3x9qa">a comment</a>'
        " as official (Moderator)</span>"
    ) in sidebar


def _other_viewer(client: TestClient, auth: MagicMock, *, is_admin: bool = False) -> Viewer:
    viewer = Viewer(id=9, username="Someone", is_admin=is_admin, grants=frozenset(), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = viewer
    return viewer


def _one_comment_thread(tags: list[str] | None = None) -> Thread:
    comment = Comment(
        id=1,
        slug="k3x9qa",
        parent_id=None,
        text="x",
        text_html="<p>a comment</p>",
        tags=tags or [],
        created_at=datetime(2026, 10, 18, 13, 0, tzinfo=UTC),
        user=User(id=8, username="Commenter"),
        user_id=8,
    )
    roots = build_tree([comment], {comment.id: "<p>a comment</p>"})
    return Thread("<p>secret text</p>", flatten_tree(roots), 1)


HIDDEN_COMMENTS_LINE = (
    '<p class="comments-concealed">Comments are hidden with the post.'
    " Show the post to read them.</p>"
)


def test_post_page_tagged_post_gated(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _other_viewer(client, auth)
    post = make_post(text="x", tags=["spoiler.frieren"])
    post_service.post.return_value = post
    comment_service.thread.return_value = _one_comment_thread()

    text = client.get(post.url_path).text

    article = _article(text)
    label_at = article.index('<li class="tag-spoiler">spoiler.frieren</li>')
    gate_at = article.index('<details class="concealed">')
    text_at = article.index("<p>secret text</p>")
    gate_end = article.index("</details>", text_at)
    assert label_at < gate_at < text_at < gate_end < article.index('<div class="actions">')
    assert '<span class="concealed-label">Spoiler: frieren</span>' in article
    assert HIDDEN_COMMENTS_LINE in text


def test_post_page_tagged_no_comments_no_hidden_line(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _other_viewer(client, auth)
    post = make_post(text="x", tags=["spoiler.frieren"])
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0)

    text = client.get(post.url_path).text

    assert '<details class="concealed">' in text
    assert "comments-concealed" not in text


def test_post_page_untagged_not_gated_hidden_line_rendered(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _other_viewer(client, auth)
    post = make_post(text="x")
    post_service.post.return_value = post
    comment_service.thread.return_value = _one_comment_thread()

    text = client.get(post.url_path).text

    assert "<p>a comment</p>" in text
    # CSS shows it only while a post gate is closed; an htmx tag edit can add one
    assert HIDDEN_COMMENTS_LINE in text
    assert 'class="concealed' not in text


def test_post_page_author_not_gated(
    client: TestClient,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post(text="x", tags=["spoiler.frieren"])
    post.user_id = logged_in.id
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert '<li class="tag-spoiler">spoiler.frieren</li>' in text
    assert 'class="concealed' not in text


def test_post_page_deleted_tagged_post_gated_for_admin(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _other_viewer(client, auth, is_admin=True)
    post = make_post(text="x", tags=["nsfw"])
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0)

    text = client.get(post.url_path).text

    article = _article(text)
    assert article.startswith('<article id="post" class="post deleted-visible">')
    deleted_at = article.index("Deleted · purges")
    label_at = article.index('<li class="tag-nsfw">nsfw</li>')
    gate_at = article.index('<details class="concealed concealed-nsfw">')
    assert deleted_at < gate_at
    assert label_at < gate_at < article.index("<p>secret text</p>")


def _comment_html(html: str) -> str:
    start = html.index('<article id="comment-k3x9qa"')
    return html[start : html.index('<div class="actions">', start)]


def test_comment_uncovered_gated(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _other_viewer(client, auth)
    post = make_post(text="x")
    post_service.post.return_value = post
    comment_service.thread.return_value = _one_comment_thread(["spoiler.frieren"])

    comment = _comment_html(client.get(post.url_path).text)

    gate_at = comment.index('<details class="concealed">')
    label_at = comment.index('<span class="concealed-label">Spoiler: frieren</span>')
    text_at = comment.index('<div class="comment-text" hx-ignore><p>a comment</p></div>')
    assert gate_at < label_at < text_at < comment.index("</details>", text_at)
    assert comment.index('<li class="tag-spoiler">spoiler.frieren</li>') < gate_at


def test_comment_covered_not_gated(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _other_viewer(client, auth)
    post = make_post(text="x", tags=["spoiler.frieren"])
    post_service.post.return_value = post
    comment_service.thread.return_value = _one_comment_thread(["spoiler.frieren"])

    text = client.get(post.url_path).text

    assert text.count('<details class="concealed') == 1
    assert '<details class="concealed' not in _comment_html(text)


def test_comment_bare_spoiler_gated_in_bare_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _other_viewer(client, auth)
    post = make_post(text="x", tags=["spoiler"])
    post_service.post.return_value = post
    comment_service.thread.return_value = _one_comment_thread(["spoiler"])

    text = client.get(post.url_path).text

    assert text.count('<details class="concealed">') == 2
    assert '<details class="concealed">' in _comment_html(text)


def test_comment_author_not_gated(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    # the comment's author is user 8
    client.cookies.set("session", "token")
    auth.current_user.return_value = Viewer(
        id=8, username="Commenter", is_admin=False, grants=frozenset(), ban=None
    )
    post = make_post(text="x")
    post_service.post.return_value = post
    comment_service.thread.return_value = _one_comment_thread(["nsfw"])

    comment = _comment_html(client.get(post.url_path).text)

    assert '<li class="tag-nsfw">nsfw</li>' in comment
    assert 'class="concealed' not in comment


def _header(html: str) -> str:
    start = html.index('<header id="site-header">')
    return html[start : html.index("</header>", start)]


def test_group_page_header_context(client: TestClient, post_service: MagicMock) -> None:
    header = _header(client.get("/~anime").text)

    assert '<div class="site-header-context"><a href="/~anime">~anime</a></div>' in header


def test_nested_group_header_context(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post()
    post.group.path = "anime.episodes"
    post_service.post.return_value = post

    header = _header(client.get(post.url_path).text)

    assert '<a href="/~anime">~anime</a>.<a href="/~anime.episodes">episodes</a>' in header


def test_nested_group_page_header_context(client: TestClient, post_service: MagicMock) -> None:
    post_service.group_page.return_value = GroupListing(
        Group(id=2, path="anime.episodes"), PostPage([], None), has_subgroups=False
    )

    header = _header(client.get("/~anime.episodes").text)

    assert (
        '<div class="site-header-context"><a href="/~anime">~anime</a>.'
        '<a href="/~anime.episodes">episodes</a></div>'
    ) in header


def test_front_page_header_context_empty(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.front_page.return_value = PostPage([make_post()], None)

    text = client.get("/").text

    assert '<div class="site-header-context"></div>' in _header(text)
    # listings keep the group in post meta
    assert '<a href="/~anime">~anime</a>' in text.split("</header>", 1)[1]


def test_post_page_byline(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post()
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    article = _article(text)
    assert re.search(
        r"Posted\s*<time[^>]*>[^<]*</time>\s*by\s*"
        r'<a class="post-author" href="/user/MyUser">MyUser</a>',
        article,
    )
    assert 'href="/~anime"' not in article
    assert '<a href="/~anime">~anime</a>' in _header(text)


def test_hidden_post_byline(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    post = make_post()
    post.deleted_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get("/~anime/abc123").text

    start = text.index('<article class="post">')
    article = text[start : text.index("</article>", start)]
    assert re.search(r"Posted\s*<time", article)
    assert " by " not in article
    assert 'href="/~anime"' not in article
    assert '<a href="/~anime">~anime</a>' in _header(text)


def test_submit_header_context_group(client: TestClient, logged_in: Viewer) -> None:
    header = _header(client.get("/~anime/submit").text)

    assert '<div class="site-header-context"><a href="/~anime">~anime</a></div>' in header


LISTING_BACK = "/~anime?sort=new&period=7d"


def _from(path: str) -> dict[str, str]:
    """Return the Referer header of a request sent from `path` on this site."""
    return {"referer": f"http://testserver{path}"}


LISTING_HTMX = {**HTMX, **_from(LISTING_BACK)}


def _form(html: str, form_id: str) -> str:
    """Return the form with id `form_id` in `html`, through its closing tag."""
    form = html[html.index(f'<form id="{form_id}"') :]
    return form[: form.index("</form>")]


def _listing_row(client: TestClient, post_service: MagicMock, post: Post) -> str:
    """Return the item's actions row on the ~anime listing at LISTING_BACK, or "" if none."""
    post_service.group_page.return_value = GroupListing(
        post.group, PostPage([post], None), has_subgroups=False
    )
    text = client.get(LISTING_BACK).text
    item = text[text.index('class="post-listing-item">') :]
    item = item[: item.index("</article>")]
    return item[item.index('<div class="actions">') :] if '<div class="actions">' in item else ""


def test_listing_actions_logged_out(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post(text="body")

    row = _listing_row(client, post_service, post)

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

    row = _listing_row(client, post_service, post)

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

    row = _listing_row(client, post_service, post)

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


def test_listing_approve_no_back(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    report_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.REPORTS)
    post = make_post()
    view = ReportView(
        slug="rep12345",
        created_at=DELETED_AT,
        reasons=["Spam"],
        text=None,
        reporter_name="a user",
        reporter_linked=False,
        outcome=None,
        closed_at=None,
        reply_slugs=[],
    )
    report_service.listing_reports.return_value = {post.id: ItemReports(open=[view], closed=[])}

    row = _listing_row(client, post_service, post)

    assert '<span class="report-count-open">(1, 1 open)</span>' in row
    approve = row[row.index('<form id="item-approve-post-abc123"') :]
    # its route reads the listing out of Referer
    assert 'name="back"' not in approve[: approve.index("</form>")]


def test_listing_actions_hidden_deleted_for_holder(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    # listed to a post.remove holder, who can't see it and has nothing left to do on it
    _log_in_holder(client, auth, Grant.POST_REMOVE, Grant.POST_LOCK)
    post = _admin_deleted_post(make_post)

    assert _listing_row(client, post_service, post) == ""


def test_listing_origin_drops_unknown_query(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in_holder(client, auth)

    response = client.post(
        "/~anime/abc123/report", data={"text": "bad"}, headers=_from("/?sort=new&utm=x")
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/?sort=new"


@pytest.mark.parametrize(
    ("origin", "location"),
    [
        ("/~anime?sort=new", "/~anime?sort=new"),
        (
            "/user/SomeOne?type=post&after=1734567890123456",
            "/user/SomeOne?type=post&after=1734567890123456",
        ),
        ("/mod/reports?after=abc123", "/mod/reports?after=abc123"),
        ("/mod/mail/cv2abc34", "/mod/mail/cv2abc34"),
        ("/~anime/abc123", None),
        ("/~anime/abc123/some_title", None),
        ("/\\evil", None),
        ("/~anime?sort=junk", None),
    ],
)
def test_moderate_post_origin(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    origin: str,
    location: str | None,
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    moderation_service.set_post_removed.return_value = post

    response = client.post("/~anime/abc123/mod/remove", headers=_from(origin))

    assert response.status_code == 303
    assert response.headers["location"] == (location or post.url_path)


@pytest.mark.parametrize(
    ("origin", "location"),
    [
        ("/~anime?sort=new", "/~anime?sort=new"),
        (
            "/user/SomeOne?type=post&after=1734567890123456",
            "/user/SomeOne?type=post&after=1734567890123456",
        ),
        ("/mod/reports?after=abc123", "/mod/reports?after=abc123"),
        ("/mod/mail/cv2abc34", "/mod/mail/cv2abc34"),
        ("/~anime/abc123", None),
        ("/~anime/abc123/some_title", None),
        ("/\\evil", None),
        ("/~anime?sort=junk", None),
    ],
)
def test_delete_post_origin(
    client: TestClient,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
    origin: str,
    location: str | None,
) -> None:
    post = make_post()
    post.deleted_at = DELETED_AT
    post_service.delete_post.return_value = post

    response = client.post("/~anime/abc123/delete", headers=_from(origin))

    assert response.status_code == 303
    assert response.headers["location"] == (location or post.url_path)


@pytest.mark.parametrize(
    ("origin", "location"),
    [
        ("/~anime?sort=new", "/~anime?sort=new"),
        (
            "/user/SomeOne?type=post&after=1734567890123456",
            "/user/SomeOne?type=post&after=1734567890123456",
        ),
        ("/mod/reports?after=abc123", "/mod/reports?after=abc123"),
        ("/mod/mail/cv2abc34", "/mod/mail/cv2abc34"),
        ("/~anime/abc123", None),
        ("/~anime/abc123/some_title", None),
        ("/\\evil", None),
        ("/~anime?sort=junk", None),
    ],
)
def test_grant_edit_origin(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    origin: str,
    location: str | None,
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post = make_post(title="New")
    post_service.edit_post_by_grant.return_value = post

    response = client.post("/~anime/abc123/mod-edit", data={"tags": "a"}, headers=_from(origin))

    assert response.status_code == 303
    assert response.headers["location"] == (location or post.url_path)


@pytest.mark.parametrize(
    ("origin", "location"),
    [
        ("/~anime?sort=new", "/~anime?sort=new"),
        (
            "/user/SomeOne?type=post&after=1734567890123456",
            "/user/SomeOne?type=post&after=1734567890123456",
        ),
        ("/mod/reports?after=abc123", "/mod/reports?after=abc123"),
        ("/mod/mail/cv2abc34", "/mod/mail/cv2abc34"),
        ("/~anime/abc123", None),
        ("/~anime/abc123/some_title", None),
        ("/\\evil", None),
        ("/~anime?sort=junk", None),
    ],
)
def test_edit_post_tags_origin(
    client: TestClient,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
    origin: str,
    location: str | None,
) -> None:
    post = make_post()
    post_service.edit_post_tags.return_value = post

    response = client.post("/~anime/abc123/tags", data={"tags": "a"}, headers=_from(origin))

    assert response.status_code == 303
    assert response.headers["location"] == (location or post.url_path)


ITEM_START = '<article id="post-item-abc123" class="post-listing-item">'


def _item(response: Response) -> str:
    """Return an htmx listing-item response's text, checking it replaces the item."""
    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#post-item-abc123"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert response.text.lstrip().startswith(ITEM_START)
    assert "<html" not in response.text
    return response.text


def test_moderate_post_htmx_user_page_item(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    moderation_service.set_post_removed.return_value = post

    text = _item(
        client.post(
            "/~anime/abc123/mod/remove",
            headers={**HTMX, **_from("/user/SomeOne?type=post&after=1734567890123456")},
        )
    )

    assert 'name="back"' not in _form(text, "remove-form-post-abc123")


def test_listing_item_has_id(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.group_page.return_value = GroupListing(
        make_post().group, PostPage([make_post()], None), has_subgroups=False
    )

    assert ITEM_START in client.get(LISTING_BACK).text


@pytest.mark.parametrize(("action", "removed"), [("remove", True), ("restore", False)])
def test_moderate_post_htmx_listing_removal(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    report_service: MagicMock,
    mod_note_service: MagicMock,
    make_post: Callable[..., Post],
    action: str,
    removed: bool,
) -> None:
    holder = _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    post.user_id = 7
    post.removed_at = DELETED_AT if removed else None
    moderation_service.set_post_removed.return_value = post

    text = _item(client.post(f"/~anime/abc123/mod/{action}", headers=LISTING_HTMX))

    assert ('<span class="removed-label">Removed</span>' in text) is removed
    assert ("<summary>Restore</summary>" in text) is removed
    assert ("<summary>Remove</summary>" in text) is not removed
    # the next action reads the listing out of Referer again
    assert 'name="back"' not in _form(
        text, f"{'restore' if removed else 'remove'}-form-post-abc123"
    )
    report_service.listing_reports.assert_awaited_once_with(holder, [post])
    mod_note_service.summaries.assert_awaited_once_with(holder, {7})


def test_moderate_post_htmx_listing_admin_delete(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_admin(client, auth)
    post = _admin_deleted_post(make_post)
    moderation_service.admin_delete_post.return_value = post

    text = _item(client.post("/~anime/abc123/mod/delete", headers=LISTING_HTMX))

    assert '<span class="deleted-label">Deleted by an admin</span>' in text


def test_delete_post_htmx_listing(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post(text="body")
    post.user_id = logged_in.id
    post.deleted_at = DELETED_AT
    post_service.delete_post.return_value = post

    text = _item(client.post("/~anime/abc123/delete", headers=LISTING_HTMX))

    assert f'<a href="{post.url_path}">[deleted]</a>' in text
    assert '<span class="deleted-label">Deleted</span>' in text
    assert "NGNL" not in text
    assert 'class="actions"' not in text


def test_moderate_post_htmx_listing_lock(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_LOCK)
    post = make_post()
    post.locked_at = DELETED_AT
    moderation_service.set_post_locked.return_value = post

    text = _item(client.post("/~anime/abc123/mod/lock", headers=LISTING_HTMX))

    assert "<summary>Unlock comments</summary>" in text


def test_moderate_post_htmx_listing_distinguish(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    viewer = _log_in_holder(client, auth, Grant.DISTINGUISH, user_id=7)
    post = make_post()
    post.user_id = viewer.id
    post.distinguished_as = DistinguishedAs.MODERATOR
    moderation_service.set_post_distinguished.return_value = post

    text = _item(client.post("/~anime/abc123/mod/distinguish", headers=LISTING_HTMX))

    assert '<span class="official-label official-moderator">' in text
    assert "Undistinguish" in text
    # the author's delete, tags and undistinguish forms
    assert 'name="back"' not in text


def test_moderate_post_htmx_listing_without_referer(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.DISTINGUISH)
    post = make_post()
    post.distinguished_as = DistinguishedAs.MODERATOR
    moderation_service.set_post_distinguished.return_value = post
    # a stripped Referer: htmx's own page URL picks the listing item swap
    headers = {"hx-request": "true", "hx-current-url": "http://testserver/~anime?sort=new"}

    text = _item(client.post("/~anime/abc123/mod/distinguish", headers=headers))

    assert '<span class="official-label official-moderator">' in text


BOOKMARKS_BACK = "/bookmarks?type=post&after=1734567890123456"


def test_moderate_post_htmx_from_bookmarks(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    bookmark_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    holder = _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    post.removed_at = DELETED_AT
    moderation_service.set_post_removed.return_value = post
    bookmark_service.state.return_value = BookmarkState(post_ids=frozenset({post.id}))

    text = _item(
        client.post("/~anime/abc123/mod/remove", headers={**HTMX, **_from(BOOKMARKS_BACK)})
    )

    assert '<span class="removed-label">Removed</span>' in text
    assert ">Unbookmark</button>" in text
    bookmark_service.state.assert_awaited_once_with(holder, posts=[post])


def test_moderate_post_no_js_from_bookmarks(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    moderation_service.set_post_removed.return_value = make_post()

    response = client.post("/~anime/abc123/mod/remove", headers=_from(BOOKMARKS_BACK))

    assert response.status_code == 303
    assert response.headers["location"] == BOOKMARKS_BACK


def test_delete_post_htmx_from_bookmarks(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post()
    post.user_id = logged_in.id
    post.deleted_at = DELETED_AT
    post_service.delete_post.return_value = post

    text = _item(client.post("/~anime/abc123/delete", headers={**HTMX, **_from(BOOKMARKS_BACK)}))

    assert f'<a href="{post.url_path}">[deleted]</a>' in text


def test_edit_post_tags_invalid_htmx_from_bookmarks(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post_service.edit_post_tags.side_effect = PostEditInvalid(
        make_post(), {"tags": "typed"}, {"tags": "Bad tags."}
    )

    response = client.post(
        TAGS_URL, data={"tags": "typed"}, headers={**HTMX, **_from(BOOKMARKS_BACK)}
    )

    assert response.status_code == 422
    # the listing item's form ids
    assert 'id="change-tags-post-abc123"' in response.text


def test_moderate_post_htmx_from_ignored(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    ignore_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    holder = _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    post.removed_at = DELETED_AT
    moderation_service.set_post_removed.return_value = post
    ignore_service.ignored.return_value = frozenset({post.id})

    text = _item(
        client.post(
            "/~anime/abc123/mod/remove",
            headers={**HTMX, **_from("/ignored?after=1734567890123456")},
        )
    )

    assert '<span class="removed-label">Removed</span>' in text
    assert ">Unignore</button>" in text
    ignore_service.ignored.assert_awaited_once_with(holder, [post])


def test_report_post_htmx_from_bookmarks_invalid(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in_holder(client, auth)
    report_service.submit.side_effect = ReportInvalid(
        {"text": "", "reasons": []}, {"form": "Choose a reason or describe the problem."}
    )

    response = client.post(
        "/~anime/abc123/report", data={}, headers={**HTMX, **_from(BOOKMARKS_BACK)}
    )

    assert response.status_code == 422
    assert response.text.lstrip().startswith('<form id="report-form-post-abc123"')


def test_grant_edit_htmx_listing_title(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.return_value = make_post(title="Fixed title")

    text = _item(client.post(GRANT_EDIT_URL, data={"title": "Fixed title"}, headers=LISTING_HTMX))

    assert ">Fixed title</a>" in text


def test_grant_edit_htmx_listing_tags_gate(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.EDIT_TAGS)
    post = make_post(text="Who dies", tags=["spoiler.frieren"])
    post.excerpt = "Who dies"
    post_service.edit_post_by_grant.return_value = post

    text = _item(
        client.post(GRANT_EDIT_URL, data={"tags": "spoiler.frieren"}, headers=LISTING_HTMX)
    )

    assert '<li class="tag-spoiler">spoiler.frieren</li>' in text
    assert '<details class="post-preview concealed"' in text
    assert "Who dies" not in text


def test_edit_post_tags_htmx_listing(
    client: TestClient,
    post_service: MagicMock,
    mod_log_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post(tags=["frieren"])
    post.user_id = logged_in.id
    post_service.edit_post_tags.return_value = post

    text = _item(client.post(TAGS_URL, data={"tags": "frieren"}, headers=LISTING_HTMX))

    assert "<li>frieren</li>" in text
    assert 'id="tags-form-post-abc123"' in text
    mod_log_service.post_log.assert_not_awaited()


def test_report_post_htmx_listing_sent(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in_holder(client, auth)

    response = client.post("/~anime/ABC123/report", data={"text": "bad"}, headers=LISTING_HTMX)

    assert response.status_code == 200
    assert "hx-retarget" not in response.headers
    assert response.text.strip() == (
        '<p id="report-form-post-abc123" class="report-sent" role="status">Report sent.</p>'
    )


def test_report_post_htmx_listing_invalid(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in_holder(client, auth)
    report_service.submit.side_effect = ReportInvalid(
        {"text": "", "reasons": []}, {"form": "Choose a reason or describe the problem."}
    )

    response = client.post("/~anime/abc123/report", data={}, headers=LISTING_HTMX)

    assert response.status_code == 422
    assert response.text.lstrip().startswith('<form id="report-form-post-abc123"')
    # swapped into the listing, whose URL stays the Referer
    assert 'name="back"' not in response.text


@pytest.mark.parametrize("action", ["distinguish", "undistinguish"])
def test_moderate_post_htmx_distinguish_swaps_article(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    mod_log_service: MagicMock,
    make_post: Callable[..., Post],
    action: str,
) -> None:
    viewer = _log_in_holder(client, auth, Grant.DISTINGUISH, user_id=7)
    post = make_post()
    post.user_id = viewer.id
    post.distinguished_as = DistinguishedAs.MODERATOR if action == "distinguish" else None
    moderation_service.set_post_distinguished.return_value = post
    mod_log_service.post_log.return_value = [_log_entry(actor=User(id=7, username="MyUser"))]

    response = client.post(f"/~anime/abc123/mod/{action}", headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#post"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert response.text.lstrip().startswith('<article id="post" class="post')
    assert '<section id="post-log" class="post-log" hx-swap-oob="true">' in response.text
    assert "<summary>Post log (1)</summary>" in response.text
    mod_log_service.post_log.assert_awaited_once_with(post, viewer)


@pytest.mark.parametrize(
    ("action", "method"),
    [
        ("restore", "set_post_removed"),
        ("lock", "set_post_locked"),
        ("unlock", "set_post_locked"),
        ("delete", "admin_delete_post"),
    ],
)
@pytest.mark.parametrize(
    "headers", [{}, _from("/~anime/abc123"), {"referer": "http://evil.example/~anime"}]
)
def test_moderate_post_htmx_reloads(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    action: str,
    method: str,
    headers: dict[str, str],
) -> None:
    _log_in_admin(client, auth)
    post = make_post()
    getattr(moderation_service, method).return_value = post

    response = client.post(f"/~anime/abc123/mod/{action}", headers={**HTMX, **headers})

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == post.url_path


def test_delete_post_htmx_reloads(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post()
    post.deleted_at = DELETED_AT
    post_service.delete_post.return_value = post

    response = client.post("/~anime/abc123/delete", headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == post.url_path


def test_grant_edit_invalid_htmx_listing(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.side_effect = PostEditInvalid(
        make_post(), {"tags": "typed", "reason": ""}, {"tags": "Bad tags."}
    )

    response = client.post(GRANT_EDIT_URL, data={"tags": "typed"}, headers=LISTING_HTMX)

    assert response.status_code == 422
    assert response.text.lstrip().startswith('<form id="grant-edit-form-post-abc123"')
    assert 'id="grant-tags-post-abc123"' in response.text
    # the swapped form stays on the listing, whose URL a resubmit sends as Referer
    assert 'name="back"' not in response.text


def test_edit_post_tags_invalid_htmx_listing(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post_service.edit_post_tags.side_effect = PostEditInvalid(
        make_post(), {"tags": "typed"}, {"tags": "Bad tags."}
    )

    response = client.post(TAGS_URL, data={"tags": "typed"}, headers=LISTING_HTMX)

    assert response.status_code == 422
    assert response.text.lstrip().startswith('<form id="tags-form-post-abc123"')
    assert 'id="change-tags-post-abc123"' in response.text
    assert 'name="back"' not in response.text


@pytest.mark.parametrize(
    ("headers", "back"),
    [({}, None), (_from(LISTING_BACK), LISTING_BACK), (_from("/~anime/abc123"), "/~anime/abc123")],
)
def test_edit_post_tags_invalid_no_js_back(
    client: TestClient,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
    headers: dict[str, str],
    back: str | None,
) -> None:
    post = make_post()
    post.user_id = logged_in.id
    post_service.edit_post_tags.side_effect = PostEditInvalid(
        post, {"tags": "typed"}, {"tags": "Bad tags."}
    )

    response = client.post(TAGS_URL, data={"tags": "typed"}, headers=headers)

    assert response.status_code == 422
    # a resubmit's Referer is the route's URL, so the form carries the page it came from
    form = _form(response.text, "tags-form-post")
    if back is None:
        assert 'name="back"' not in form
    else:
        assert f'<input type="hidden" name="back" value="{escape(back)}">' in form


@pytest.mark.parametrize(
    ("headers", "back"),
    [({}, None), (_from("/mod/reports?after=abc123"), "/mod/reports?after=abc123")],
)
def test_grant_edit_invalid_no_js_back(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    headers: dict[str, str],
    back: str | None,
) -> None:
    _log_in_holder(client, auth, Grant.ALL)
    post_service.edit_post_by_grant.side_effect = PostEditInvalid(
        make_post(), {"title": "", "reason": ""}, {"title": "Bad title."}
    )

    response = client.post(GRANT_EDIT_URL, data={"title": ""}, headers=headers)

    assert response.status_code == 422
    form = _form(response.text, "grant-edit-form-post")
    if back is None:
        assert 'name="back"' not in form
    else:
        assert f'<input type="hidden" name="back" value="{escape(back)}">' in form


def test_edit_post_tags_resubmit_back(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post_service.edit_post_tags.return_value = make_post()

    # the 422 page's form, sent from that page: its back wins over the Referer
    response = client.post(
        TAGS_URL, data={"tags": "a", "back": LISTING_BACK}, headers=_from(TAGS_URL)
    )

    assert response.status_code == 303
    assert response.headers["location"] == LISTING_BACK


def test_moderate_post_htmx_post_page_origin(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    viewer = _log_in_holder(client, auth, Grant.DISTINGUISH, Grant.POST_REMOVE, user_id=7)
    post = make_post()
    post.user_id = viewer.id
    post.distinguished_as = DistinguishedAs.MODERATOR
    moderation_service.set_post_distinguished.return_value = post
    moderation_service.set_post_removed.return_value = post
    headers = {**HTMX, **_from("/~anime/abc123/some_title")}

    # never the listing item: the post page swaps its article or reloads
    distinguished = client.post("/~anime/abc123/mod/distinguish", headers=headers)
    assert distinguished.status_code == 200
    assert distinguished.headers["hx-retarget"] == "#post"
    removed = client.post("/~anime/abc123/mod/remove", headers=headers)
    assert removed.status_code == 204
    assert removed.headers["hx-redirect"] == post.url_path


@pytest.mark.parametrize("admin", [False, True])
def test_post_page_ids_unique(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    admin: bool,
) -> None:
    # the author's Change tags form beside the top-level comment form, and every Mod menu item
    viewer = Viewer(id=7, username="MyUser", is_admin=admin, grants=frozenset(), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = viewer
    post = make_post(text="body", tags=["a"])
    post.user_id = viewer.id
    post_service.post.return_value = post

    ids = re.findall(r'\sid="([^"]+)"', client.get(post.url_path).text)

    assert "change-tags-post" in ids
    assert "tags-post" in ids
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("action", ["remove", "restore", "lock", "unlock", "delete"])
@pytest.mark.parametrize("headers", [{}, _from(LISTING_BACK), _from("/~anime/abc123")])
def test_moderate_post_htmx_invalid_reason(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    action: str,
    headers: dict[str, str],
) -> None:
    _log_in_admin(client, auth)
    error = ValueError("Reasons can't contain line breaks or control characters.")
    for method in ("set_post_removed", "set_post_locked", "admin_delete_post"):
        getattr(moderation_service, method).side_effect = error

    response = client.post(
        f"/~anime/ABC123/mod/{action}", data={"reason": "a\tb"}, headers={**HTMX, **headers}
    )

    assert response.status_code == 422
    text = response.text
    path = f"/~anime/ABC123/mod/{action}"
    assert text.lstrip().startswith(
        f'<form id="{action}-form-post-abc123" method="post" action="{path}" {_hx_form(path)}>'
    )
    assert (
        f'<input class="form-input" id="{action}-reason-post-abc123" name="reason" type="text"'
        f' maxlength="500" value="a\tb" aria-invalid="true"'
        f' aria-describedby="{action}-reason-error-post-abc123">'
    ) in text
    assert (
        f'<p class="form-error" id="{action}-reason-error-post-abc123">'
        "Reasons can&#39;t contain line breaks or control characters.</p>"
    ) in text
    assert 'name="back"' not in text
    assert "<html" not in text


def test_moderate_post_invalid_reason_no_js(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE)
    moderation_service.set_post_removed.side_effect = ValueError("Bad reason.")

    response = client.post("/~anime/abc123/mod/remove", data={"reason": "a\tb"})

    # the error page, as before
    assert response.status_code == 422
    assert "<html" in response.text


# moderation: moving

MOVE_URL = "/~anime/abc123/mod/move"


def _moved_post(make_post: Callable[..., Post]) -> Post:
    post = make_post()
    post.group = Group(id=2, path="manga")
    return post


# the post page's URL before the move is an origin too: the redirect goes to the new one
@pytest.mark.parametrize("headers", [{}, _from("/~anime/abc123/ngnl_season_2_announced")])
@pytest.mark.parametrize("htmx", [False, True])
def test_move_post(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
    headers: dict[str, str],
    htmx: bool,
) -> None:
    holder = _log_in_holder(client, auth, Grant.POST_MOVE)
    moderation_service.move_post.return_value = _moved_post(make_post)

    response = client.post(
        MOVE_URL,
        data={"group": "manga", "reason": "x"},
        headers={**headers, **(HTMX if htmx else {})},
    )

    location = "/~manga/abc123/ngnl_season_2_announced"
    if htmx:
        assert response.status_code == 204
        assert response.headers["hx-redirect"] == location
    else:
        assert response.status_code == 303
        assert response.headers["location"] == location
    moderation_service.move_post.assert_awaited_once_with(
        actor=holder, slug="abc123", group_path="manga", reason="x", origin=MOD_ORIGIN
    )
    moderation_service.admin_delete_post.assert_not_awaited()


def test_move_post_htmx_listing(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_MOVE)
    moderation_service.move_post.return_value = _moved_post(make_post)

    text = _item(
        client.post(MOVE_URL, data={"group": "manga"}, headers={**HTMX, **_from("/~anime")})
    )

    assert '<a href="/~manga">~manga</a>' in text
    # the next move is from the new group
    form = _form(text, "move-form-post-abc123")
    assert 'action="/~manga/abc123/mod/move"' in form
    assert re.findall(r'<option value="([^"]+)"', form) == ["anime"]


def test_move_post_from_queue(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    _log_in_holder(client, auth, Grant.POST_MOVE, Grant.REPORTS)
    moderation_service.move_post.return_value = _moved_post(make_post)

    response = client.post(MOVE_URL, data={"group": "manga"}, headers=_from("/mod/reports"))

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports"


@pytest.mark.parametrize(
    ("error", "status"),
    [(GroupNotFound(""), 404), (PostNotFound("abc123"), 404), (PostingRestricted("manga"), 403)],
)
def test_move_post_refused(
    client: TestClient,
    logged_in: Viewer,
    moderation_service: MagicMock,
    error: Exception,
    status: int,
) -> None:
    moderation_service.move_post.side_effect = error

    # a missing group reaches the service as ""
    assert client.post(MOVE_URL).status_code == status
    moderation_service.move_post.assert_awaited_once_with(
        actor=logged_in, slug="abc123", group_path="", reason="", origin=MOD_ORIGIN
    )


def test_move_post_logged_out(client: TestClient, moderation_service: MagicMock) -> None:
    response = client.post(MOVE_URL, data={"group": "manga"})

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    moderation_service.move_post.assert_not_awaited()


def test_move_post_htmx_invalid_reason(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock
) -> None:
    _log_in_holder(client, auth, Grant.POST_MOVE)
    moderation_service.move_post.side_effect = ValueError("Bad reason.")
    reason = "a" * 501

    response = client.post(
        "/~Anime/ABC123/mod/move", data={"group": "manga", "reason": reason}, headers=HTMX
    )

    assert response.status_code == 422
    text = response.text
    path = "/~Anime/ABC123/mod/move"
    assert text.lstrip().startswith(
        f'<form id="move-form-post-abc123" method="post" action="{path}" {_hx_form(path)}>'
    )
    assert '<option value="manga" selected>~manga</option>' in text
    assert "~anime" not in text
    assert (
        f'value="{reason}" aria-invalid="true" aria-describedby="move-reason-error-post-abc123">'
    ) in text
    assert '<p class="form-error" id="move-reason-error-post-abc123">Bad reason.</p>' in text
    assert "<html" not in text


def test_move_post_invalid_reason_no_js(
    client: TestClient, auth: MagicMock, moderation_service: MagicMock
) -> None:
    _log_in_holder(client, auth, Grant.POST_MOVE)
    moderation_service.move_post.side_effect = ValueError("Bad reason.")

    response = client.post(MOVE_URL, data={"group": "manga", "reason": "a\tb"})

    assert response.status_code == 422
    assert "<html" in response.text


@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize("listing", [False, True])
def test_mod_menu_move(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    own: bool,
    listing: bool,
) -> None:
    # the holder's only grant, so it alone brings the Mod menu
    _log_in_holder(client, auth, Grant.POST_MOVE)
    post = make_post()
    post.user_id = 9 if own else 7
    post_service.post.return_value = post

    if listing:
        row = _listing_row(client, post_service, post)
        tools = row[row.index('<details class="post-mod-menu" name="actions-post-abc123">') :]
    else:
        tools = _mod_tools(client.get(post.url_path).text)

    assert (
        '<details class="mod-control" name="mod-post-abc123">\n  <summary>Move</summary>' in tools
    )
    form = _form(tools, "move-form-post-abc123")
    assert form.startswith(
        f'<form id="move-form-post-abc123" method="post" action="{MOVE_URL}" {_hx_form(MOVE_URL)}>'
    )
    assert 'name="group" required>' in form
    # an empty first choice, then every target but the post's own group
    assert re.findall(r"<option.*</option>", form) == [
        '<option value=""></option>',
        '<option value="manga">~manga</option>',
    ]
    assert 'name="reason" type="text" maxlength="500"' in form
    assert '<button class="btn btn-primary" type="submit">Move</button>' in form


def test_mod_menu_move_after_lock(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_admin(client, auth)
    post = _authored(make_post(), 8, "B")
    post_service.post.return_value = post

    tools = _mod_tools(client.get(post.url_path).text)

    positions = [
        tools.index(f"<summary>{word}</summary>")
        for word in ("Remove", "Lock comments", "Move", "Delete")
    ]
    assert positions == sorted(positions)


@pytest.mark.parametrize("grants", [None, (), (Grant.POST_LOCK,)])
def test_mod_menu_move_needs_grant(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    grants: tuple[Grant, ...] | None,
) -> None:
    if grants is not None:
        _log_in_holder(client, auth, *grants)
    post = make_post()
    post_service.post.return_value = post

    assert "/mod/move" not in client.get(post.url_path).text
    assert "/mod/move" not in _listing_row(client, post_service, post)


@pytest.mark.parametrize("deleted", [False, True])
def test_mod_menu_move_absent_on_hidden_post(
    client: TestClient,
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    make_post: Callable[..., Post],
    deleted: bool,
) -> None:
    _log_in_holder(client, auth, Grant.POST_MOVE)
    post = make_post() if deleted else _removed_post(make_post)
    if deleted:
        post.deleted_at = DELETED_AT
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    assert "/mod/move" not in client.get(post.url_path).text
    assert "/mod/move" not in _listing_row(client, post_service, post)


def test_mod_menu_move_absent_on_deleted_post_for_admin(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    # an admin still sees the deleted post's content
    _log_in_admin(client, auth)
    post = _admin_deleted_post(make_post)
    post_service.post.return_value = post

    assert "/mod/move" not in client.get(post.url_path).text


BOOKMARKED = BookmarkState(post_ids=frozenset({1}))
UNBOOKMARK_ACTION = 'action="/~anime/abc123/unbookmark"'
BOOKMARK_ACTION = 'action="/~anime/abc123/bookmark"'


@pytest.mark.parametrize(
    ("route", "method", "word", "action"),
    [
        ("bookmark", "bookmark_post", "Unbookmark", "/~anime/abc123/unbookmark"),
        ("unbookmark", "unbookmark_post", "Bookmark", "/~anime/abc123/bookmark"),
    ],
)
def test_bookmark_post_htmx(
    client: TestClient,
    bookmark_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
    route: str,
    method: str,
    word: str,
    action: str,
) -> None:
    getattr(bookmark_service, method).return_value = make_post()

    # the group in the URL is ignored: the post is found by slug
    response = client.post(f"/~manga/abc123/{route}", headers=HTMX)

    assert response.status_code == 200
    assert response.text.strip() == (
        f'<form class="bookmark-control" method="post" action="{action}" {_hx_form(action)}>\n'
        f'  <button type="submit">{word}</button>\n</form>'
    )
    getattr(bookmark_service, method).assert_awaited_once_with(logged_in, "abc123")


def test_unbookmark_hidden_post_htmx(
    client: TestClient,
    bookmark_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post()
    post.user_id = 9
    post.removed_at = datetime(2026, 10, 19, tzinfo=UTC)
    bookmark_service.unbookmark_post.return_value = post

    response = client.post("/~anime/abc123/unbookmark", headers=HTMX)

    # a Bookmark button would be refused: the control goes away
    assert response.status_code == 200
    assert response.text == ""


@pytest.mark.parametrize(
    ("route", "method"), [("bookmark", "bookmark_post"), ("unbookmark", "unbookmark_post")]
)
@pytest.mark.parametrize(
    ("headers", "location"),
    [
        (_from("/~anime?sort=new"), "/~anime?sort=new"),
        (_from("/~anime/abc123/ngnl_season_2_announced"), "/~anime/abc123"),
        ({}, "/~anime/abc123/ngnl_season_2_announced"),
    ],
)
def test_bookmark_post_no_js(
    client: TestClient,
    bookmark_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
    route: str,
    method: str,
    headers: dict[str, str],
    location: str,
) -> None:
    getattr(bookmark_service, method).return_value = make_post()

    response = client.post(f"/~anime/abc123/{route}", headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == location


@pytest.mark.parametrize(
    ("route", "method"), [("bookmark", "bookmark_post"), ("unbookmark", "unbookmark_post")]
)
def test_bookmark_post_logged_out(
    client: TestClient, bookmark_service: MagicMock, route: str, method: str
) -> None:
    response = client.post(f"/~anime/abc123/{route}")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    getattr(bookmark_service, method).assert_not_awaited()


@pytest.mark.parametrize(
    ("route", "method"), [("bookmark", "bookmark_post"), ("unbookmark", "unbookmark_post")]
)
def test_bookmark_post_not_found(
    client: TestClient, bookmark_service: MagicMock, logged_in: Viewer, route: str, method: str
) -> None:
    getattr(bookmark_service, method).side_effect = PostNotFound("abc123")

    assert client.post(f"/~anime/abc123/{route}", headers=HTMX).status_code == 404


@pytest.mark.parametrize("path", ["/", "/~anime"])
def test_listing_bookmark_state(
    client: TestClient,
    post_service: MagicMock,
    bookmark_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
    path: str,
) -> None:
    post = make_post()
    post_service.front_page.return_value = PostPage([post], None)
    post_service.group_page.return_value = GroupListing(
        post.group, PostPage([post], None), has_subgroups=False
    )
    bookmark_service.state.return_value = BOOKMARKED

    text = client.get(path).text

    assert UNBOOKMARK_ACTION in text
    assert '<button type="submit">Unbookmark</button>' in text
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[post])


def test_listing_bookmark_offered(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    row = _listing_row(client, post_service, make_post())

    assert BOOKMARK_ACTION in row
    # after Link
    assert row.index('class="permalink"') < row.index('class="bookmark-control"')


def test_listing_bookmark_logged_out(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post_service.front_page.return_value = PostPage([make_post()], None)

    assert "bookmark-control" not in client.get("/").text


@pytest.mark.parametrize("bookmarked", [True, False])
def test_listing_hidden_post_bookmark(
    client: TestClient,
    post_service: MagicMock,
    bookmark_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
    bookmarked: bool,
) -> None:
    # admin-deleted: listed to its author with its content hidden
    post = _admin_deleted_post(make_post)
    bookmark_service.state.return_value = BOOKMARKED if bookmarked else BookmarkState()

    row = _listing_row(client, post_service, post)

    assert (UNBOOKMARK_ACTION in row) is bookmarked
    assert BOOKMARK_ACTION not in row
    assert 'class="permalink"' not in row


def test_post_page_bookmark_state(
    client: TestClient,
    post_service: MagicMock,
    bookmark_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post()
    post_service.post.return_value = post
    bookmark_service.state.return_value = BOOKMARKED

    actions = _actions(client.get(post.url_path).text)

    assert UNBOOKMARK_ACTION in actions
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[post], comments=[])


@pytest.mark.parametrize("bookmarked", [True, False])
def test_post_page_hidden_post_bookmark(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
    bookmarked: bool,
) -> None:
    post_service.post.return_value = _removed_post(make_post)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)
    bookmark_service.state.return_value = BOOKMARKED if bookmarked else BookmarkState()

    text = client.get("/~anime/abc123").text

    assert (UNBOOKMARK_ACTION in text) is bookmarked
    assert BOOKMARK_ACTION not in text


def test_post_page_bookmark_logged_out(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post()
    post_service.post.return_value = post

    assert "bookmark-control" not in client.get(post.url_path).text


def test_article_swap_bookmark_state(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    bookmark_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    viewer = _log_in_holder(client, auth, Grant.DISTINGUISH, user_id=7)
    post = _distinguished_post(make_post)
    moderation_service.set_post_distinguished.return_value = post
    bookmark_service.state.return_value = BOOKMARKED

    response = client.post(
        "/~anime/abc123/mod/distinguish", headers={**HTMX, **_from("/~anime/abc123")}
    )

    assert response.headers["hx-retarget"] == "#post"
    assert UNBOOKMARK_ACTION in response.text
    bookmark_service.state.assert_awaited_once_with(viewer, posts=[post])


def test_listing_item_response_bookmark_state(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    bookmark_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    viewer = _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    post.removed_at = DELETED_AT
    moderation_service.set_post_removed.return_value = post
    bookmark_service.state.return_value = BOOKMARKED

    text = _item(client.post("/~anime/abc123/mod/remove", headers=LISTING_HTMX))

    assert UNBOOKMARK_ACTION in text
    bookmark_service.state.assert_awaited_once_with(viewer, posts=[post])


def test_refused_edit_page_bookmark_state(
    client: TestClient,
    post_service: MagicMock,
    bookmark_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post()
    post.user_id = 7
    post_service.edit_post.side_effect = PostEditInvalid(
        post, {"title": "NGNL", "text": "typed", "tags": "x"}, {"tags": "Bad tags."}
    )
    bookmark_service.state.return_value = BOOKMARKED

    response = client.post(EDIT_URL, data={"text": "typed", "tags": "x"})

    assert response.status_code == 422
    assert UNBOOKMARK_ACTION in _actions(response.text)


IGNORED = frozenset({1})
IGNORED_CURSOR = "1734567890123456"
UNIGNORE_ACTION = 'action="/~anime/abc123/unignore"'
IGNORE_ACTION = 'action="/~anime/abc123/ignore"'


@pytest.mark.parametrize(
    ("route", "method", "word", "action"),
    [
        ("ignore", "ignore_post", "Unignore", "/~anime/abc123/unignore"),
        ("unignore", "unignore_post", "Ignore", "/~anime/abc123/ignore"),
    ],
)
def test_ignore_post_htmx(
    client: TestClient,
    ignore_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
    route: str,
    method: str,
    word: str,
    action: str,
) -> None:
    getattr(ignore_service, method).return_value = make_post()

    # the group in the URL is ignored: the post is found by slug
    response = client.post(f"/~manga/abc123/{route}", headers=HTMX)

    assert response.status_code == 200
    assert response.text.strip() == (
        f'<form class="ignore-control" method="post" action="{action}" {_hx_form(action)}>\n'
        f'  <button type="submit">{word}</button>\n</form>'
    )
    getattr(ignore_service, method).assert_awaited_once_with(logged_in, "abc123")


def test_unignore_hidden_post_htmx(
    client: TestClient,
    ignore_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post()
    post.user_id = 9
    post.removed_at = datetime(2026, 10, 19, tzinfo=UTC)
    ignore_service.unignore_post.return_value = post

    response = client.post("/~anime/abc123/unignore", headers=HTMX)

    # an Ignore button would be refused: the control goes away
    assert response.status_code == 200
    assert response.text == ""


@pytest.mark.parametrize(
    ("route", "method"), [("ignore", "ignore_post"), ("unignore", "unignore_post")]
)
@pytest.mark.parametrize(
    ("headers", "location"),
    [
        (_from("/~anime?sort=new"), "/~anime?sort=new"),
        (_from(f"/ignored?after={IGNORED_CURSOR}"), f"/ignored?after={IGNORED_CURSOR}"),
        ({}, "/~anime/abc123/ngnl_season_2_announced"),
    ],
)
def test_ignore_post_no_js(
    client: TestClient,
    ignore_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
    route: str,
    method: str,
    headers: dict[str, str],
    location: str,
) -> None:
    getattr(ignore_service, method).return_value = make_post()

    response = client.post(f"/~anime/abc123/{route}", headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == location


@pytest.mark.parametrize(
    ("route", "method"), [("ignore", "ignore_post"), ("unignore", "unignore_post")]
)
def test_ignore_post_logged_out(
    client: TestClient, ignore_service: MagicMock, route: str, method: str
) -> None:
    response = client.post(f"/~anime/abc123/{route}")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    getattr(ignore_service, method).assert_not_awaited()


def test_ignore_post_not_found(
    client: TestClient, ignore_service: MagicMock, logged_in: Viewer
) -> None:
    ignore_service.ignore_post.side_effect = PostNotFound("abc123")

    assert client.post("/~anime/abc123/ignore", headers=HTMX).status_code == 404


@pytest.mark.parametrize("path", ["/", "/~anime"])
def test_listing_ignore_state(
    client: TestClient,
    post_service: MagicMock,
    ignore_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
    path: str,
) -> None:
    post = make_post()
    post_service.front_page.return_value = PostPage([post], None)
    post_service.group_page.return_value = GroupListing(
        post.group, PostPage([post], None), has_subgroups=False
    )
    ignore_service.ignored.return_value = IGNORED

    text = client.get(path).text

    assert UNIGNORE_ACTION in text
    assert '<button type="submit">Unignore</button>' in text
    ignore_service.ignored.assert_awaited_once_with(logged_in, [post])


def test_listing_ignore_offered(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    row = _listing_row(client, post_service, make_post())

    assert IGNORE_ACTION in row
    # after Bookmark
    assert row.index('class="bookmark-control"') < row.index('class="ignore-control"')


def test_listing_ignore_logged_out(
    client: TestClient,
    post_service: MagicMock,
    ignore_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    post = make_post()
    post_service.front_page.return_value = PostPage([post], None)

    assert "ignore-control" not in client.get("/").text
    ignore_service.ignored.assert_awaited_once_with(None, [post])


@pytest.mark.parametrize("ignored", [True, False])
def test_listing_hidden_post_ignore(
    client: TestClient,
    post_service: MagicMock,
    ignore_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
    ignored: bool,
) -> None:
    # admin-deleted: listed to its author with its content hidden
    post = _admin_deleted_post(make_post)
    ignore_service.ignored.return_value = IGNORED if ignored else frozenset()

    row = _listing_row(client, post_service, post)

    assert (UNIGNORE_ACTION in row) is ignored
    assert ("ignore-control" in row) is ignored
    assert 'class="permalink"' not in row


def test_listing_hidden_post_ignored_only(
    client: TestClient,
    post_service: MagicMock,
    ignore_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    # removed by a mod, listed to a viewer who isn't its author: the row has Unignore alone
    post = _removed_post(make_post)
    ignore_service.ignored.return_value = IGNORED

    row = _listing_row(client, post_service, post)

    assert UNIGNORE_ACTION in row
    assert row.count("<form") == 1


def test_post_page_ignore_state(
    client: TestClient,
    post_service: MagicMock,
    ignore_service: MagicMock,
    make_post: Callable[..., Post],
    logged_in: Viewer,
) -> None:
    post = make_post()
    post_service.post.return_value = post
    ignore_service.ignored.return_value = IGNORED

    actions = _actions(client.get(post.url_path).text)

    assert UNIGNORE_ACTION in actions
    ignore_service.ignored.assert_awaited_once_with(logged_in, [post])


def test_post_page_ignore_offered(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post()
    post_service.post.return_value = post

    assert IGNORE_ACTION in _actions(client.get(post.url_path).text)


def test_article_swap_ignore_state(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    ignore_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    viewer = _log_in_holder(client, auth, Grant.DISTINGUISH, user_id=7)
    post = _distinguished_post(make_post)
    moderation_service.set_post_distinguished.return_value = post
    ignore_service.ignored.return_value = IGNORED

    response = client.post(
        "/~anime/abc123/mod/distinguish", headers={**HTMX, **_from("/~anime/abc123")}
    )

    assert response.headers["hx-retarget"] == "#post"
    assert UNIGNORE_ACTION in response.text
    ignore_service.ignored.assert_awaited_once_with(viewer, [post])


def test_listing_item_response_ignore_state(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    ignore_service: MagicMock,
    make_post: Callable[..., Post],
) -> None:
    viewer = _log_in_holder(client, auth, Grant.POST_REMOVE)
    post = make_post()
    post.removed_at = DELETED_AT
    moderation_service.set_post_removed.return_value = post
    ignore_service.ignored.return_value = IGNORED

    text = _item(client.post("/~anime/abc123/mod/remove", headers=LISTING_HTMX))

    assert UNIGNORE_ACTION in text
    ignore_service.ignored.assert_awaited_once_with(viewer, [post])
