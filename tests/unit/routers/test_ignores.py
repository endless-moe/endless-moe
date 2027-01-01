from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.lib.cursors import TimeCursor
from endless_moe.models import Post
from endless_moe.models.listing import FilterKind, ListingFilter
from endless_moe.models.viewer import Viewer
from endless_moe.services.bookmarks import BookmarkState
from endless_moe.services.ignores import IgnorePage, ListingIgnoreLimitReached
from endless_moe.services.votes import VoteState
from tests.unit.builders import make_post, make_user
from tests.unit.routers.pages import (
    HTMX,
    filter_toggle,
    hx_form,
    page_part,
    post_vote_form,
    referer,
)

HIDDEN_AT = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
CURSOR = TimeCursor.parse("1734567890123456")
PREV = TimeCursor.parse("1734571490123456")
RE_ZERO = ListingFilter(FilterKind.TAG, "series.re:zero")
ASK = ListingFilter(FilterKind.TAG, "ask")
EXAMPLE = ListingFilter(FilterKind.DOMAIN, "example.com")


def _page(
    ignore_service: MagicMock,
    posts: list[Post],
    next_after: TimeCursor | None = None,
    new_comments: dict[int, int] | None = None,
    prev_before: TimeCursor | None = None,
) -> None:
    ignore_service.page.return_value = IgnorePage(
        posts, next_after, new_comments or {}, prev_before
    )


def _item(text: str, slug: str) -> str:
    return page_part(text, f'<article id="post-item-{slug}"', "</article>")


def _tabs(text: str) -> str:
    """Return the tabs on one line with single spaces."""
    return " ".join(page_part(text, '<nav class="tabs"', "</nav>").split())


def _entry(link: str, value: str, field: str) -> str:
    """Return an entry of the tags and domains page. `value` is escaped HTML."""
    action = "/ignored/tags/remove"
    form = hx_form(action).replace('hx-target="this"', 'hx-target="#filter-ignores"')
    return (
        f'<li> <a href="/?all_groups=1&amp;{link}">{value}</a>'
        f' <form class="filter-ignore-control" method="post" action="{action}" {form}>'
        f' <input type="hidden" name="{field}" value="{value}">'
        ' <button class="btn" type="submit">Unignore</button> </form> </li>'
    )


def _entries(text: str) -> str:
    """Return the content of the list of tags and domains on one line with single spaces."""
    start = '<div id="filter-ignores" data-focus-list>'
    return " ".join(page_part(text, start, "</div>").removeprefix(start).split())


def test_ignored_logged_out(client: TestClient, ignore_service: MagicMock) -> None:
    response = client.get("/ignored")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    ignore_service.page.assert_not_awaited()


def test_ignored_page(
    client: TestClient,
    logged_in: Viewer,
    ignore_service: MagicMock,
    bookmark_service: MagicMock,
    vote_service: MagicMock,
    mod_note_service: MagicMock,
    report_service: MagicMock,
) -> None:
    first = make_post(id=1, slug="abc123", title="NGNL season 2 announced", user=make_user(id=9))
    second = make_post(id=2, slug="def456", title="Frieren finale", user=make_user(id=8))
    _page(ignore_service, [first, second], new_comments={1: 2})
    bookmark_service.state.return_value = BookmarkState(post_ids=frozenset({2}))
    vote_service.state.return_value = VoteState(open_post_ids=frozenset({1}))

    response = client.get("/ignored")

    assert response.status_code == 200
    text = response.text
    assert "<title>Ignored - " in text
    assert ">Ignored</h1>" in text
    assert (
        '<li><a href="/ignored" aria-current="page">Posts</a></li>'
        ' <li><a href="/ignored/tags">Tags and domains</a></li>'
    ) in _tabs(text)
    first_item = _item(text, "abc123")
    assert ">NGNL season 2 announced</a>" in first_item
    assert '<a href="/~anime">~anime</a>' in first_item
    assert '<span class="post-new-comments">(2 new)</span>' in first_item
    assert 'action="/~anime/abc123/unignore"' in first_item
    assert 'action="/~anime/abc123/bookmark"' in first_item
    assert '<details class="report-control"' in first_item
    assert post_vote_form(0, voted=False) in first_item
    second_item = _item(text, "def456")
    assert ">Frieren finale</a>" in second_item
    assert 'action="/~anime/def456/unignore"' in second_item
    assert 'action="/~anime/def456/unbookmark"' in second_item
    assert text.index('id="post-item-abc123"') < text.index('id="post-item-def456"')
    assert 'class="pagination"' not in text
    ignore_service.page.assert_awaited_once_with(logged_in, None, None)
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[first, second])
    vote_service.state.assert_awaited_once_with(logged_in, posts=[first, second])
    mod_note_service.summaries.assert_awaited_once_with(logged_in, {9, 8})
    report_service.listing_reports.assert_awaited_once_with(logged_in, [first, second])
    report_service.form_reasons.assert_awaited_once()
    ignore_service.ignored.assert_not_awaited()


def test_ignored_banned_viewer(
    client: TestClient,
    banned: Viewer,
    ignore_service: MagicMock,
    report_service: MagicMock,
    post: Post,
) -> None:
    _page(ignore_service, [post])

    response = client.get("/ignored")

    assert response.status_code == 200
    assert 'action="/~anime/abc123/unignore"' in response.text
    assert "report-control" not in response.text
    report_service.form_reasons.assert_not_awaited()


@pytest.mark.parametrize(
    ("removed_at", "deleted_at", "placeholder"),
    [(HIDDEN_AT, None, "[removed]"), (None, HIDDEN_AT, "[deleted]")],
)
def test_ignored_hidden_post(
    client: TestClient,
    logged_in: Viewer,
    ignore_service: MagicMock,
    removed_at: datetime | None,
    deleted_at: datetime | None,
    placeholder: str,
) -> None:
    post = make_post(
        title="NGNL season 2 announced",
        text="Body",
        excerpt="Secret excerpt",
        user=make_user(username="Poster"),
        removed_at=removed_at,
        deleted_at=deleted_at,
    )
    _page(ignore_service, [post])

    item = _item(client.get("/ignored").text, "abc123")

    assert f'<a href="/~anime/abc123">{placeholder}</a>' in item
    assert "NGNL" not in item
    assert "Secret excerpt" not in item
    assert "Poster" not in item
    assert 'action="/~anime/abc123/unignore"' in item
    assert 'action="/~anime/abc123/bookmark"' not in item
    assert 'class="permalink"' not in item
    assert "report-control" not in item


@pytest.mark.parametrize(
    ("query", "args"), [(f"after={CURSOR}", (CURSOR, None)), (f"before={CURSOR}", (None, CURSOR))]
)
def test_ignored_cursor(
    client: TestClient,
    logged_in: Viewer,
    ignore_service: MagicMock,
    query: str,
    args: tuple[TimeCursor | None, TimeCursor | None],
) -> None:
    _page(ignore_service, [])

    response = client.get(f"/ignored?{query}")

    assert response.status_code == 200
    ignore_service.page.assert_awaited_once_with(logged_in, *args)


@pytest.mark.parametrize(
    "query",
    [
        "after=bad",
        "after=1734567890123456-abc12",
        "after=",
        "before=bad",
        "before=",
        f"after={CURSOR}&before={CURSOR}",
    ],
)
def test_ignored_bad_query(
    client: TestClient, logged_in: Viewer, ignore_service: MagicMock, query: str
) -> None:
    response = client.get(f"/ignored?{query}")

    assert response.status_code == 404
    ignore_service.page.assert_not_awaited()


def test_ignored_pagination(
    client: TestClient, logged_in: Viewer, ignore_service: MagicMock, post: Post
) -> None:
    _page(ignore_service, [post], next_after=CURSOR, prev_before=PREV)

    text = client.get(f"/ignored?after={CURSOR}").text

    assert (
        f'<nav class="pagination"><a href="/ignored?before={PREV}" rel="prev">'
        f'Prev</a><a href="/ignored?after={CURSOR}" rel="next">Next</a></nav>'
    ) in text


def test_ignored_empty(client: TestClient, logged_in: Viewer, ignore_service: MagicMock) -> None:
    _page(ignore_service, [])

    assert "<p>No ignored posts</p>" in client.get("/ignored").text


@pytest.mark.parametrize(
    ("ignored", "expected"),
    [
        (
            [RE_ZERO, EXAMPLE, ASK],
            '<h2>Tags</h2> <ul class="filter-ignores"> '
            + _entry("tag=series.re%3Azero", "series.re:zero", "tag")
            + " "
            + _entry("tag=ask", "ask", "tag")
            + ' </ul> <h2>Domains</h2> <ul class="filter-ignores"> '
            + _entry("domain=example.com", "example.com", "domain")
            + " </ul>",
        ),
        (
            [EXAMPLE],
            '<h2>Domains</h2> <ul class="filter-ignores"> '
            + _entry("domain=example.com", "example.com", "domain")
            + " </ul>",
        ),
        (
            [ListingFilter(FilterKind.TAG, '<b>&"x"')],
            '<h2>Tags</h2> <ul class="filter-ignores"> '
            + _entry("tag=%3Cb%3E%26%22x%22", "&lt;b&gt;&amp;&#34;x&#34;", "tag")
            + " </ul>",
        ),
        ([], "<p>No ignored tags or domains</p>"),
    ],
    ids=["both", "only-domains", "escaped", "empty"],
)
def test_ignored_tags_page(
    client: TestClient,
    logged_in: Viewer,
    ignore_service: MagicMock,
    ignored: list[ListingFilter],
    expected: str,
) -> None:
    ignore_service.ignored_filters.return_value = ignored

    response = client.get("/ignored/tags")

    assert response.status_code == 200
    text = response.text
    assert "<title>Ignored - " in text
    assert ">Ignored</h1>" in text
    assert (
        '<li><a href="/ignored">Posts</a></li>'
        ' <li><a href="/ignored/tags" aria-current="page">Tags and domains</a></li>'
    ) in _tabs(text)
    assert _entries(text) == expected
    ignore_service.ignored_filters.assert_awaited_once_with(logged_in)


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/ignored/tags"), ("POST", "/ignored/tags/add"), ("POST", "/ignored/tags/remove")],
)
def test_ignored_tags_logged_out(
    client: TestClient, ignore_service: MagicMock, method: str, path: str
) -> None:
    # without a form field, which is a 404 for someone logged in
    response = client.request(method, path)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    ignore_service.ignored_filters.assert_not_awaited()
    ignore_service.ignore_filter.assert_not_awaited()
    ignore_service.unignore_filter.assert_not_awaited()


@pytest.mark.parametrize(
    ("headers", "location"),
    [
        (referer("/~anime?sort=new&tag=ask.survey"), "/~anime?sort=new&tag=ask.survey"),
        ({}, "/ignored/tags"),
    ],
    ids=["referer", "no-referer"],
)
@pytest.mark.parametrize(
    ("data", "submitted"),
    [
        ({"tag": "Ask.Survey"}, ListingFilter(FilterKind.TAG, "ask.survey")),
        ({"domain": "Example.com"}, EXAMPLE),
        ({"domain": "www.example.com"}, EXAMPLE),
    ],
    ids=["tag", "domain", "www"],
)
@pytest.mark.parametrize(
    ("action", "called", "other"),
    [
        ("add", "ignore_filter", "unignore_filter"),
        ("remove", "unignore_filter", "ignore_filter"),
    ],
)
def test_ignored_tags_change(
    client: TestClient,
    logged_in: Viewer,
    ignore_service: MagicMock,
    action: str,
    called: str,
    other: str,
    data: dict[str, str],
    submitted: ListingFilter,
    headers: dict[str, str],
    location: str,
) -> None:
    response = client.post(f"/ignored/tags/{action}", data=data, headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == location
    getattr(ignore_service, called).assert_awaited_once_with(logged_in, submitted)
    getattr(ignore_service, other).assert_not_awaited()


# the page has the second path after an error without htmx
@pytest.mark.parametrize("path", ["/ignored/tags", "/ignored/tags/add"])
@pytest.mark.parametrize(
    ("left", "expected"),
    [
        (
            [EXAMPLE],
            '<h2>Domains</h2> <ul class="filter-ignores"> '
            + _entry("domain=example.com", "example.com", "domain")
            + " </ul>",
        ),
        ([], "<p>No ignored tags or domains</p>"),
    ],
    ids=["one-left", "none-left"],
)
def test_ignored_tags_remove_htmx(
    client: TestClient,
    logged_in: Viewer,
    ignore_service: MagicMock,
    path: str,
    left: list[ListingFilter],
    expected: str,
) -> None:
    ignore_service.ignored_filters.return_value = left

    response = client.post(
        "/ignored/tags/remove", data={"tag": "ask"}, headers={**HTMX, **referer(path)}
    )

    assert response.status_code == 200
    assert response.text.startswith('<div id="filter-ignores"')
    assert _entries(response.text) == expected
    ignore_service.unignore_filter.assert_awaited_once_with(logged_in, ASK)


@pytest.mark.parametrize(
    ("action", "called", "ignored"),
    [("add", "ignore_filter", True), ("remove", "unignore_filter", False)],
)
def test_ignored_tags_change_from_listing_htmx(
    client: TestClient,
    logged_in: Viewer,
    ignore_service: MagicMock,
    action: str,
    called: str,
    ignored: bool,
) -> None:
    response = client.post(
        f"/ignored/tags/{action}",
        data={"tag": "ask"},
        headers={**HTMX, **referer("/~anime?tag=ask")},
    )

    assert response.status_code == 200
    assert " ".join(response.text.split()) == filter_toggle("tag", "ask", ignored=ignored)
    getattr(ignore_service, called).assert_awaited_once_with(logged_in, ASK)


def test_ignored_tags_add_at_limit_htmx(
    client: TestClient, logged_in: Viewer, ignore_service: MagicMock
) -> None:
    ignore_service.ignore_filter.side_effect = ListingIgnoreLimitReached

    response = client.post(
        "/ignored/tags/add",
        data={"tag": "ask"},
        headers={**HTMX, **referer("/~anime?tag=ask")},
    )

    assert response.status_code == 422
    assert " ".join(response.text.split()) == filter_toggle(
        "tag",
        "ask",
        ignored=False,
        error=(
            ' <span class="form-error" role="alert">You can ignore up to 1,000 tags and domains.'
            ' <a href="/ignored/tags">Manage</a></span>'
        ),
    )
    ignore_service.ignored_filters.assert_not_awaited()


def test_ignored_tags_add_at_limit(
    client: TestClient, logged_in: Viewer, ignore_service: MagicMock
) -> None:
    ignore_service.ignore_filter.side_effect = ListingIgnoreLimitReached
    ignore_service.ignored_filters.return_value = [EXAMPLE]

    response = client.post("/ignored/tags/add", data={"tag": "ask"})

    assert response.status_code == 422
    assert _entries(response.text) == (
        '<p class="form-error" role="alert">You can ignore up to 1,000 tags and domains.</p>'
        ' <h2>Domains</h2> <ul class="filter-ignores"> '
        + _entry("domain=example.com", "example.com", "domain")
        + " </ul>"
    )
    assert '<a href="/ignored" aria-current="page">Ignored</a>' in response.text


@pytest.mark.parametrize(
    ("action", "data"),
    [
        *(
            (action, data)
            for action in ("add", "remove")
            for data in (
                {},
                {"tag": "a..b"},
                {"domain": "a/b"},
                {"tag": "ask", "domain": "example.com"},
            )
        ),
        ("add", {"domain": "a" * 250 + ".com"}),
    ],
)
def test_ignored_tags_bad_form(
    client: TestClient,
    logged_in: Viewer,
    ignore_service: MagicMock,
    action: str,
    data: dict[str, str],
) -> None:
    response = client.post(f"/ignored/tags/{action}", data=data)

    assert response.status_code == 404
    ignore_service.ignore_filter.assert_not_awaited()
    ignore_service.unignore_filter.assert_not_awaited()
