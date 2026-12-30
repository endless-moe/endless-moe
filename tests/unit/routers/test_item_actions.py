"""The bookmark and ignore routes in routers/item_actions.py, and the controls posting to them."""

from collections.abc import Callable
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.comments import CommentNotFound
from endless_moe.data.posts import PostNotFound, PostPage
from endless_moe.models import Post
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.bookmarks import BookmarkState
from endless_moe.services.comments import Thread
from endless_moe.services.posts import GroupListing, PostEditInvalid
from tests.unit.builders import make_comment, make_post, make_thread, make_user, make_viewer
from tests.unit.routers.pages import (
    HTMX,
    LISTING_HTMX,
    comment_actions,
    hx_form,
    listing_item,
    listing_row,
    post_actions,
    referer,
)

DELETED_AT = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
COMMENTS_URL = "/~anime/abc123/comments"
CMT_URL = f"{COMMENTS_URL}/cmt123"

BOOKMARKED = BookmarkState(post_ids=frozenset({1}))
BOOKMARKED_COMMENT = BookmarkState(comment_ids=frozenset({1}))
BOOKMARK_ACTION = 'action="/~anime/abc123/bookmark"'
UNBOOKMARK_ACTION = 'action="/~anime/abc123/unbookmark"'
IGNORED = frozenset({1})
IGNORE_ACTION = 'action="/~anime/abc123/ignore"'
UNIGNORE_ACTION = 'action="/~anime/abc123/unignore"'

# `service` names the fixture of the service the route calls
TOGGLE_ROUTES = pytest.mark.parametrize(
    ("route", "service", "method"),
    [
        ("bookmark", "bookmark_service", "bookmark_post"),
        ("unbookmark", "bookmark_service", "unbookmark_post"),
        ("ignore", "ignore_service", "ignore_post"),
        ("unignore", "ignore_service", "unignore_post"),
    ],
)
COMMENT_BOOKMARK_ROUTES = pytest.mark.parametrize(
    ("route", "method"), [("bookmark", "bookmark_comment"), ("unbookmark", "unbookmark_comment")]
)


# the post routes


@pytest.mark.parametrize(
    ("route", "service", "method", "control", "label", "action"),
    [
        (
            "bookmark",
            "bookmark_service",
            "bookmark_post",
            "bookmark-control",
            "Unbookmark",
            "/~anime/abc123/unbookmark",
        ),
        (
            "unbookmark",
            "bookmark_service",
            "unbookmark_post",
            "bookmark-control",
            "Bookmark",
            "/~anime/abc123/bookmark",
        ),
        (
            "ignore",
            "ignore_service",
            "ignore_post",
            "ignore-control",
            "Unignore",
            "/~anime/abc123/unignore",
        ),
        (
            "unignore",
            "ignore_service",
            "unignore_post",
            "ignore-control",
            "Ignore",
            "/~anime/abc123/ignore",
        ),
    ],
)
def test_toggle_post_htmx(
    request: pytest.FixtureRequest,
    client: TestClient,
    logged_in: Viewer,
    route: str,
    service: str,
    method: str,
    control: str,
    label: str,
    action: str,
) -> None:
    toggle = getattr(request.getfixturevalue(service), method)
    toggle.return_value = make_post(slug="abc123")

    # the group in the URL isn't checked
    response = client.post(f"/~manga/abc123/{route}", headers=HTMX)

    assert response.status_code == 200
    assert response.text.strip() == (
        f'<form class="{control}" method="post" action="{action}" {hx_form(action)}>\n'
        f'  <button type="submit">{label}</button>\n</form>'
    )
    toggle.assert_awaited_once_with(logged_in, "abc123")


@pytest.mark.parametrize(
    ("route", "service", "method"),
    [
        ("unbookmark", "bookmark_service", "unbookmark_post"),
        ("unignore", "ignore_service", "unignore_post"),
    ],
)
def test_undo_toggle_hidden_post_htmx(
    request: pytest.FixtureRequest,
    client: TestClient,
    logged_in: Viewer,
    route: str,
    service: str,
    method: str,
) -> None:
    toggle = getattr(request.getfixturevalue(service), method)
    toggle.return_value = make_post(removed_at=DELETED_AT)

    response = client.post(f"/~anime/abc123/{route}", headers=HTMX)

    # no opposite button because it would be refused
    assert response.status_code == 200
    assert response.text == ""


@TOGGLE_ROUTES
@pytest.mark.parametrize(
    ("headers", "location"),
    [
        (referer("/~anime?sort=new"), "/~anime?sort=new"),
        (referer("/~anime/abc123/ngnl_season_2_announced"), "/~anime/abc123"),
        (referer("/ignored?after=1734567890123456"), "/ignored?after=1734567890123456"),
        ({}, "/~anime/abc123/ngnl_season_2_announced"),
    ],
)
def test_toggle_post_no_js(
    request: pytest.FixtureRequest,
    client: TestClient,
    logged_in: Viewer,
    route: str,
    service: str,
    method: str,
    headers: dict[str, str],
    location: str,
) -> None:
    toggle = getattr(request.getfixturevalue(service), method)
    toggle.return_value = make_post(slug="abc123", title="NGNL season 2 announced")

    response = client.post(f"/~anime/abc123/{route}", headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == location


@TOGGLE_ROUTES
def test_toggle_post_logged_out(
    request: pytest.FixtureRequest, client: TestClient, route: str, service: str, method: str
) -> None:
    response = client.post(f"/~anime/abc123/{route}")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    getattr(request.getfixturevalue(service), method).assert_not_awaited()


@TOGGLE_ROUTES
def test_toggle_post_not_found(
    request: pytest.FixtureRequest,
    client: TestClient,
    logged_in: Viewer,
    route: str,
    service: str,
    method: str,
) -> None:
    getattr(request.getfixturevalue(service), method).side_effect = PostNotFound("abc123")

    assert client.post(f"/~anime/abc123/{route}", headers=HTMX).status_code == 404


# the post controls


@pytest.mark.parametrize("path", ["/", "/~anime"])
def test_listing_toggles(
    client: TestClient,
    post_service: MagicMock,
    bookmark_service: MagicMock,
    ignore_service: MagicMock,
    logged_in: Viewer,
    path: str,
) -> None:
    post = make_post(id=1)
    post_service.front_page.return_value = PostPage([post], None)
    post_service.group_page.return_value = GroupListing(
        post.group, PostPage([post], None), has_subgroups=False
    )
    bookmark_service.state.return_value = BOOKMARKED
    ignore_service.ignored.return_value = IGNORED

    text = client.get(path).text

    assert UNBOOKMARK_ACTION in text
    assert '<button type="submit">Unbookmark</button>' in text
    assert UNIGNORE_ACTION in text
    assert '<button type="submit">Unignore</button>' in text
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[post])
    ignore_service.ignored.assert_awaited_once_with(logged_in, [post])


def test_listing_toggles_offered(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    row = listing_row(client, post_service, make_post())

    assert BOOKMARK_ACTION in row
    assert IGNORE_ACTION in row
    assert row.index('class="permalink"') < row.index('class="bookmark-control"')
    assert row.index('class="bookmark-control"') < row.index('class="ignore-control"')


def test_listing_toggles_logged_out(
    client: TestClient, post_service: MagicMock, ignore_service: MagicMock
) -> None:
    post = make_post()
    post_service.front_page.return_value = PostPage([post], None)

    text = client.get("/").text

    assert "bookmark-control" not in text
    assert "ignore-control" not in text
    ignore_service.ignored.assert_awaited_once_with(None, [post])


@pytest.mark.parametrize("bookmarked", [frozenset({1}), frozenset()])
@pytest.mark.parametrize("ignored", [frozenset({1}), frozenset()])
def test_listing_toggles_hidden_post(
    client: TestClient,
    post_service: MagicMock,
    bookmark_service: MagicMock,
    ignore_service: MagicMock,
    logged_in: Viewer,
    bookmarked: frozenset[int],
    ignored: frozenset[int],
) -> None:
    # an author's listings still have their admin-deleted post but hide its content
    post = make_post(
        id=1, user=make_user(id=logged_in.id), deleted_at=DELETED_AT, admin_deleted=True
    )
    bookmark_service.state.return_value = BookmarkState(post_ids=bookmarked)
    ignore_service.ignored.return_value = ignored

    row = listing_row(client, post_service, post)

    assert (UNBOOKMARK_ACTION in row) is bool(bookmarked)
    assert BOOKMARK_ACTION not in row
    assert (UNIGNORE_ACTION in row) is bool(ignored)
    assert ("ignore-control" in row) is bool(ignored)
    assert 'class="permalink"' not in row


def test_listing_hidden_post_ignored_only(
    client: TestClient, post_service: MagicMock, ignore_service: MagicMock, logged_in: Viewer
) -> None:
    # someone else's removed post, so Unignore is the only control
    post = make_post(id=1, text="x", removed_at=DELETED_AT, removed_by=make_user(id=5))
    ignore_service.ignored.return_value = IGNORED

    row = listing_row(client, post_service, post)

    assert UNIGNORE_ACTION in row
    assert row.count("<form") == 1


def test_post_page_toggles(
    client: TestClient,
    bookmark_service: MagicMock,
    ignore_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    bookmark_service.state.return_value = BOOKMARKED
    ignore_service.ignored.return_value = IGNORED

    actions = post_actions(client.get(post.url_path).text)

    assert UNBOOKMARK_ACTION in actions
    assert UNIGNORE_ACTION in actions
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[post], comments=[])
    ignore_service.ignored.assert_awaited_once_with(logged_in, [post])


def test_post_page_ignore_offered(client: TestClient, post: Post, logged_in: Viewer) -> None:
    assert IGNORE_ACTION in post_actions(client.get(post.url_path).text)


def test_post_page_bookmark_logged_out(client: TestClient, post: Post) -> None:
    assert "bookmark-control" not in client.get(post.url_path).text


@pytest.mark.parametrize("bookmarked", [frozenset({1}), frozenset()])
def test_post_page_hidden_post_bookmark(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    logged_in: Viewer,
    bookmarked: frozenset[int],
) -> None:
    post_service.post.return_value = make_post(
        id=1, removed_at=DELETED_AT, removed_by=make_user(id=5), removal_reason="spam"
    )
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)
    bookmark_service.state.return_value = BookmarkState(post_ids=bookmarked)

    text = client.get("/~anime/abc123").text

    assert (UNBOOKMARK_ACTION in text) is bool(bookmarked)
    assert BOOKMARK_ACTION not in text


def test_article_swap_toggles(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    bookmark_service: MagicMock,
    ignore_service: MagicMock,
) -> None:
    viewer = log_in(make_viewer(Grant.DISTINGUISH))
    post = make_post(id=1, user=make_user(id=viewer.id), distinguished_as="moderator")
    moderation_service.set_post_distinguished.return_value = post
    bookmark_service.state.return_value = BOOKMARKED
    ignore_service.ignored.return_value = IGNORED

    response = client.post(
        "/~anime/abc123/mod/distinguish", headers=HTMX | referer("/~anime/abc123")
    )

    assert response.headers["hx-retarget"] == "#post"
    assert UNBOOKMARK_ACTION in response.text
    assert UNIGNORE_ACTION in response.text
    bookmark_service.state.assert_awaited_once_with(viewer, posts=[post])
    ignore_service.ignored.assert_awaited_once_with(viewer, [post])


def test_listing_item_response_toggles(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    bookmark_service: MagicMock,
    ignore_service: MagicMock,
) -> None:
    viewer = log_in(make_viewer(Grant.POST_REMOVE))
    post = make_post(id=1, removed_at=DELETED_AT)
    moderation_service.set_post_removed.return_value = post
    bookmark_service.state.return_value = BOOKMARKED
    ignore_service.ignored.return_value = IGNORED

    text = listing_item(client.post("/~anime/abc123/mod/remove", headers=LISTING_HTMX))

    assert UNBOOKMARK_ACTION in text
    assert UNIGNORE_ACTION in text
    bookmark_service.state.assert_awaited_once_with(viewer, posts=[post])
    ignore_service.ignored.assert_awaited_once_with(viewer, [post])


@pytest.mark.parametrize(
    ("origin", "listing"),
    [
        ("/~anime?sort=new&tag=news&after=xyz789", "/~anime?sort=new&amp;"),
        ("/?domain=a.com&all_groups=1", "/?all_groups=1&amp;"),
        ("/bookmarks", "/~anime?"),
    ],
)
def test_listing_item_response_filter_links(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    origin: str,
    listing: str,
) -> None:
    log_in(make_viewer(Grant.POST_REMOVE))
    moderation_service.set_post_removed.return_value = make_post(
        link="https://example.com/a", tags=["news"], removed_at=DELETED_AT
    )

    text = listing_item(client.post("/~anime/abc123/mod/remove", headers=HTMX | referer(origin)))

    assert f'<li><a href="{listing}tag=news">news</a></li>' in text
    assert f'(<a href="{listing}domain=example.com">example.com</a>)' in text


def test_refused_edit_page_bookmark_state(
    client: TestClient, post_service: MagicMock, bookmark_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(id=1, user=make_user(id=logged_in.id))
    post_service.edit_post.side_effect = PostEditInvalid(
        post, {"title": "NGNL", "text": "typed", "tags": "x"}, {"tags": "Bad tags."}
    )
    bookmark_service.state.return_value = BOOKMARKED

    response = client.post("/~anime/abc123/edit", data={"text": "typed", "tags": "x"})

    assert response.status_code == 422
    assert UNBOOKMARK_ACTION in post_actions(response.text)


# the comment routes


@pytest.mark.parametrize(
    ("route", "method", "label", "action"),
    [
        ("bookmark", "bookmark_comment", "Unbookmark", f"{CMT_URL}/unbookmark"),
        ("unbookmark", "unbookmark_comment", "Bookmark", f"{CMT_URL}/bookmark"),
    ],
)
def test_bookmark_comment_htmx(
    client: TestClient,
    post_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    route: str,
    method: str,
    label: str,
    action: str,
) -> None:
    getattr(bookmark_service, method).return_value = make_comment(slug="cmt123")

    # the group in the URL isn't checked
    response = client.post(f"/~manga/abc123/comments/cmt123/{route}", headers=HTMX)

    assert response.status_code == 200
    assert f'<form class="bookmark-control" method="post" action="{action}"' in response.text
    assert f'<button type="submit">{label}</button>' in response.text
    assert "<html" not in response.text
    post_service.post.assert_awaited_once_with("abc123")
    getattr(bookmark_service, method).assert_awaited_once_with(logged_in, post, "cmt123")


def test_unbookmark_hidden_comment_htmx(
    client: TestClient, bookmark_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    bookmark_service.unbookmark_comment.return_value = make_comment(removed_at=DELETED_AT)

    response = client.post(f"{CMT_URL}/unbookmark", headers=HTMX)

    # no Bookmark button because it would be refused
    assert response.status_code == 200
    assert response.text == ""


@COMMENT_BOOKMARK_ROUTES
@pytest.mark.parametrize(
    ("headers", "location"),
    [
        (referer("/~anime/abc123/ngnl_season_2_announced"), "/~anime/abc123#comment-cmt123"),
        (referer("/notifications?after=abc123"), "/notifications?after=abc123"),
        ({}, "/~anime/abc123/ngnl_season_2_announced#comment-cmt123"),
    ],
)
def test_bookmark_comment_no_js(
    client: TestClient,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    route: str,
    method: str,
    headers: dict[str, str],
    location: str,
) -> None:
    getattr(bookmark_service, method).return_value = make_comment(slug="cmt123")

    response = client.post(f"{CMT_URL}/{route}", headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == location


@COMMENT_BOOKMARK_ROUTES
def test_bookmark_comment_logged_out(
    client: TestClient, bookmark_service: MagicMock, post: Post, route: str, method: str
) -> None:
    response = client.post(f"{CMT_URL}/{route}")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    getattr(bookmark_service, method).assert_not_awaited()


@COMMENT_BOOKMARK_ROUTES
def test_bookmark_comment_unknown_post(
    client: TestClient,
    post_service: MagicMock,
    bookmark_service: MagicMock,
    logged_in: Viewer,
    route: str,
    method: str,
) -> None:
    post_service.post.return_value = None

    assert client.post(f"{CMT_URL}/{route}", headers=HTMX).status_code == 404
    getattr(bookmark_service, method).assert_not_awaited()


@COMMENT_BOOKMARK_ROUTES
def test_bookmark_comment_not_found(
    client: TestClient,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    route: str,
    method: str,
) -> None:
    getattr(bookmark_service, method).side_effect = CommentNotFound("cmt123")

    assert client.post(f"{CMT_URL}/{route}", headers=HTMX).status_code == 404


# the comment controls


def test_post_page_comment_bookmark_state(
    client: TestClient,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comments = [make_comment(id=1, slug="c1"), make_comment(id=2, slug="c2")]
    comment_service.thread.return_value = make_thread(*comments)
    bookmark_service.state.return_value = BOOKMARKED_COMMENT

    text = client.get(post.url_path).text

    first = comment_actions(text, "c1")
    assert f'action="{COMMENTS_URL}/c1/unbookmark"' in first
    assert first.index('class="permalink"') < first.index('class="bookmark-control"')
    assert f'action="{COMMENTS_URL}/c2/bookmark"' in comment_actions(text, "c2")
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[post], comments=comments)


@pytest.mark.parametrize("bookmarked", [frozenset({1}), frozenset()])
def test_post_page_hidden_comment_bookmark(
    client: TestClient,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    bookmarked: frozenset[int],
) -> None:
    comment = make_comment(
        id=1,
        slug="c1",
        removed_at=DELETED_AT,
        removed_by=make_user(id=5),
        removal_reason="off topic",
    )
    comment_service.thread.return_value = make_thread(comment, hidden={1})
    bookmark_service.state.return_value = BookmarkState(comment_ids=bookmarked)

    article = comment_actions(client.get(post.url_path).text, "c1")

    assert (f'action="{COMMENTS_URL}/c1/unbookmark"' in article) is bool(bookmarked)
    assert f'action="{COMMENTS_URL}/c1/bookmark"' not in article
    assert 'class="permalink"' not in article


def test_post_page_comment_bookmark_logged_out(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = make_thread(make_comment())

    assert "bookmark-control" not in client.get(post.url_path).text


def test_comment_created_bookmark_state(
    client: TestClient,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comment = make_comment(id=1, slug="c1")
    comment_service.submit.return_value = comment
    bookmark_service.state.return_value = BOOKMARKED_COMMENT

    response = client.post(COMMENTS_URL, data={"text": "Hi"}, headers=HTMX)

    assert response.status_code == 201
    assert f'action="{COMMENTS_URL}/c1/unbookmark"' in response.text
    bookmark_service.state.assert_awaited_once_with(logged_in, comments=[comment])


def test_comment_edited_bookmark_state(
    client: TestClient,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comment = make_comment(id=1, slug="k3x9qa", user=make_user(id=logged_in.id))
    comment_service.edit_comment.return_value = comment
    bookmark_service.state.return_value = BOOKMARKED_COMMENT

    response = client.post(f"{COMMENTS_URL}/k3x9qa/edit", data={"text": "x"}, headers=HTMX)

    assert response.status_code == 200
    assert f'action="{COMMENTS_URL}/k3x9qa/unbookmark"' in response.text
    bookmark_service.state.assert_awaited_once_with(logged_in, comments=[comment])


def test_comment_moderated_bookmark_state(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    moderation_service: MagicMock,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
) -> None:
    holder = log_in(make_viewer(Grant.COMMENT_REMOVE))
    comment = make_comment(
        id=1, slug="k3x9qa", removed_at=DELETED_AT, removed_by=make_user(id=5), removal_reason=None
    )
    moderation_service.set_comment_removed.return_value = comment
    comment_service.comment_html.return_value = "<p>words</p>"
    bookmark_service.state.return_value = BOOKMARKED_COMMENT

    response = client.post(
        f"{COMMENTS_URL}/k3x9qa/mod/remove", headers=HTMX | referer(post.url_path)
    )

    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    assert f'action="{COMMENTS_URL}/k3x9qa/unbookmark"' in response.text
    bookmark_service.state.assert_awaited_once_with(holder, comments=[comment])
