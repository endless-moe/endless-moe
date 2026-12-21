from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.lib.cursors import TimeCursor
from endless_moe.models import Group, Post, User
from endless_moe.models.viewer import Viewer
from endless_moe.services.bookmarks import BookmarkState
from endless_moe.services.ignores import IgnorePage

CREATED = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
CURSOR = TimeCursor.parse("1734567890123456")
PREV = TimeCursor.parse("1734571490123456")


def _post(**values: object) -> Post:
    fields: dict[str, object] = {
        "id": 1,
        "slug": "abc123",
        "title": "NGNL season 2 announced",
        "user_id": 9,
        "tags": [],
        "comment_count": 0,
        "created_at": CREATED,
        "group": Group(id=1, path="anime"),
        "user": User(id=9, username="Poster"),
    }
    return Post(**(fields | values))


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
    item = text[text.index(f'<article id="post-item-{slug}"') :]
    return item[: item.index("</article>")]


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
    mod_note_service: MagicMock,
    report_service: MagicMock,
) -> None:
    first = _post()
    second = _post(id=2, slug="def456", title="Frieren finale", user_id=8)
    _page(ignore_service, [first, second], new_comments={1: 2})

    response = client.get("/ignored")

    assert response.status_code == 200
    text = response.text
    assert "<title>Ignored posts" in text
    assert ">Ignored posts</h1>" in text
    first_item = _item(text, "abc123")
    assert ">NGNL season 2 announced</a>" in first_item
    assert '<a href="/~anime">~anime</a>' in first_item
    assert '<span class="post-new-comments">(2 new)</span>' in first_item
    assert 'action="/~anime/abc123/unignore"' in first_item
    assert 'action="/~anime/abc123/bookmark"' in first_item
    assert '<details class="report-control"' in first_item
    second_item = _item(text, "def456")
    assert ">Frieren finale</a>" in second_item
    assert 'action="/~anime/def456/unignore"' in second_item
    assert text.index('id="post-item-abc123"') < text.index('id="post-item-def456"')
    assert 'class="pagination"' not in text
    ignore_service.page.assert_awaited_once_with(logged_in, None, None)
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[first, second])
    mod_note_service.summaries.assert_awaited_once_with(logged_in, {9, 8})
    report_service.listing_reports.assert_awaited_once_with(logged_in, [first, second])
    report_service.form_reasons.assert_awaited_once()
    ignore_service.ignored.assert_not_awaited()


def test_ignored_bookmarked_entry(
    client: TestClient, logged_in: Viewer, ignore_service: MagicMock, bookmark_service: MagicMock
) -> None:
    _page(ignore_service, [_post()])
    bookmark_service.state.return_value = BookmarkState(post_ids=frozenset({1}))

    assert 'action="/~anime/abc123/unbookmark"' in client.get("/ignored").text


def test_ignored_banned_viewer(
    client: TestClient, banned: Viewer, ignore_service: MagicMock, report_service: MagicMock
) -> None:
    _page(ignore_service, [_post()])

    response = client.get("/ignored")

    assert response.status_code == 200
    assert 'action="/~anime/abc123/unignore"' in response.text
    assert "report-control" not in response.text
    report_service.form_reasons.assert_not_awaited()


@pytest.mark.parametrize(
    ("values", "placeholder"),
    [({"removed_at": CREATED}, "[removed]"), ({"deleted_at": CREATED}, "[deleted]")],
)
def test_ignored_hidden_post(
    client: TestClient,
    logged_in: Viewer,
    ignore_service: MagicMock,
    values: dict[str, object],
    placeholder: str,
) -> None:
    _page(ignore_service, [_post(text="Body", excerpt="Secret excerpt", **values)])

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
    client: TestClient, logged_in: Viewer, ignore_service: MagicMock
) -> None:
    _page(ignore_service, [_post()], next_after=CURSOR, prev_before=PREV)

    text = client.get(f"/ignored?after={CURSOR}").text

    assert (
        f'<nav class="pagination"><a href="/ignored?before={PREV}" rel="prev">'
        f'Prev</a><a href="/ignored?after={CURSOR}" rel="next">Next</a></nav>'
    ) in text


def test_ignored_empty(client: TestClient, logged_in: Viewer, ignore_service: MagicMock) -> None:
    _page(ignore_service, [])

    assert "<p>No ignored posts</p>" in client.get("/ignored").text
