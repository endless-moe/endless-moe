from collections.abc import Callable
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.comments import CommentNotFound
from endless_moe.data.posts import PostNotFound, PostPage
from endless_moe.models import Comment, Post, User
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.bookmarks import BookmarkState
from endless_moe.services.comment_tree import build_tree, flatten_tree
from endless_moe.services.comments import (
    Thread,
)
from endless_moe.services.posts import (
    GroupListing,
    PostEditInvalid,
)
from endless_moe.services.reports import ReportInvalid
from tests.unit.routers.pages import (
    LISTING_BACK,
    comment_actions,
    hx_form,
    listing_item,
    listing_row,
    post_actions,
)

HTMX = {"HX-Request": "true"}
DELETED_AT = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)


def _admin_deleted_post(make_post: Callable[..., Post], *, admin: bool = True) -> Post:
    post = make_post(title="Secret title", text="x", tags=["secret-tag"])
    post.user_id = 7
    post.deleted_at = DELETED_AT
    post.admin_deleted = admin
    return post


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


EDIT_URL = "/~anime/abc123/edit"


def _log_in_holder(client: TestClient, auth: MagicMock, *grants: Grant, user_id: int = 9) -> Viewer:
    user = Viewer(id=user_id, username="Helper", is_admin=False, grants=frozenset(grants), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def _distinguished_post(
    make_post: Callable[..., Post], value: str = "moderator", **overrides: object
) -> Post:
    post = make_post(**overrides)
    post.user_id = 7
    post.distinguished_as = value
    return post


def _from(path: str) -> dict[str, str]:
    """Return the Referer header of a request sent from `path` on this site."""
    return {"referer": f"http://testserver{path}"}


LISTING_HTMX = {**HTMX, **_from(LISTING_BACK)}


def test_listing_origin_drops_unknown_query(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in_holder(client, auth)

    response = client.post(
        "/~anime/abc123/report", data={"text": "bad"}, headers=_from("/?sort=new&utm=x")
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/?sort=new"


BOOKMARKS_BACK = "/bookmarks?type=post&after=1734567890123456"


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
        f'<form class="bookmark-control" method="post" action="{action}" {hx_form(action)}>\n'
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
    row = listing_row(client, post_service, make_post())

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

    row = listing_row(client, post_service, post)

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

    actions = post_actions(client.get(post.url_path).text)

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

    text = listing_item(client.post("/~anime/abc123/mod/remove", headers=LISTING_HTMX))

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
    assert UNBOOKMARK_ACTION in post_actions(response.text)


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
        f'<form class="ignore-control" method="post" action="{action}" {hx_form(action)}>\n'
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
    row = listing_row(client, post_service, make_post())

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

    row = listing_row(client, post_service, post)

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

    row = listing_row(client, post_service, post)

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

    actions = post_actions(client.get(post.url_path).text)

    assert UNIGNORE_ACTION in actions
    ignore_service.ignored.assert_awaited_once_with(logged_in, [post])


def test_post_page_ignore_offered(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post()
    post_service.post.return_value = post

    assert IGNORE_ACTION in post_actions(client.get(post.url_path).text)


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

    text = listing_item(client.post("/~anime/abc123/mod/remove", headers=LISTING_HTMX))

    assert UNIGNORE_ACTION in text
    ignore_service.ignored.assert_awaited_once_with(viewer, [post])


AUTHOR = User(id=8, username="Commenter")
COMMENTS_URL = "/~anime/abc123/comments"


def _comment(
    id: int, slug: str, parent_id: int | None = None, *, text_html: str = "<p>x</p>"
) -> Comment:
    return Comment(
        id=id,
        slug=slug,
        parent_id=parent_id,
        text="x",
        text_html=text_html,
        tags=[],
        created_at=datetime(2026, 10, 18, 13, 0, tzinfo=UTC),
        user=AUTHOR,
    )


def _thread(comments: list[Comment]) -> Thread:
    roots = build_tree(comments, {c.id: c.text_html or "" for c in comments})
    return Thread(None, flatten_tree(roots), len(comments))


def _hidden_thread(comment: Comment) -> Thread:
    # the service keeps a hidden comment whose notice the viewer sees
    return Thread(None, flatten_tree(build_tree([comment], {comment.id: None})), 0)


def _removed(comment: Comment, *, reason: str | None = "off topic") -> Comment:
    comment.removed_at = DELETED_AT
    comment.removed_by_id = REMOVER.id
    comment.removed_by = REMOVER
    comment.removal_reason = reason
    return comment


COMMENT_EDIT_URL = f"{COMMENTS_URL}/k3x9qa/edit"


def _own(comment: Comment, viewer: Viewer) -> Comment:
    comment.user_id = viewer.id
    comment.user = User(id=viewer.id, username=viewer.username)
    return comment


# bookmarks

CMT_URL = f"{COMMENTS_URL}/cmt123"


@pytest.mark.parametrize(
    ("route", "method", "word", "action"),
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
    word: str,
    action: str,
) -> None:
    getattr(bookmark_service, method).return_value = _comment(1, "cmt123")

    # the group in the URL is ignored: the post is found by slug
    response = client.post(f"/~manga/abc123/comments/cmt123/{route}", headers=HTMX)

    assert response.status_code == 200
    assert f'<form class="bookmark-control" method="post" action="{action}"' in response.text
    assert f'<button type="submit">{word}</button>' in response.text
    assert "<html" not in response.text
    post_service.post.assert_awaited_once_with("abc123")
    getattr(bookmark_service, method).assert_awaited_once_with(logged_in, post, "cmt123")


def test_unbookmark_hidden_comment_htmx(
    client: TestClient, bookmark_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    comment = _comment(1, "cmt123")
    comment.removed_at = datetime(2026, 10, 19, tzinfo=UTC)
    bookmark_service.unbookmark_comment.return_value = comment

    response = client.post(f"{CMT_URL}/unbookmark", headers=HTMX)

    # a Bookmark button would be refused: the control goes away
    assert response.status_code == 200
    assert response.text == ""


BOOKMARK_ROUTES = pytest.mark.parametrize(
    ("route", "method"), [("bookmark", "bookmark_comment"), ("unbookmark", "unbookmark_comment")]
)


@BOOKMARK_ROUTES
@pytest.mark.parametrize(
    ("headers", "location"),
    [
        (
            {"referer": "http://testserver/~anime/abc123/ngnl_season_2_announced"},
            "/~anime/abc123#comment-cmt123",
        ),
        (
            {"referer": "http://testserver/notifications?after=abc123"},
            "/notifications?after=abc123",
        ),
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
    getattr(bookmark_service, method).return_value = _comment(1, "cmt123")

    response = client.post(f"{CMT_URL}/{route}", headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == location


@BOOKMARK_ROUTES
def test_bookmark_comment_logged_out(
    client: TestClient, bookmark_service: MagicMock, post: Post, route: str, method: str
) -> None:
    response = client.post(f"{CMT_URL}/{route}")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    getattr(bookmark_service, method).assert_not_awaited()


@BOOKMARK_ROUTES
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


@BOOKMARK_ROUTES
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


def test_post_page_comment_bookmark_state(
    client: TestClient,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comments = [_comment(1, "c1"), _comment(2, "c2")]
    comment_service.thread.return_value = _thread(comments)
    bookmark_service.state.return_value = BookmarkState(comment_ids=frozenset({1}))

    text = client.get(post.url_path).text

    first = comment_actions(text, "c1")
    assert f'action="{COMMENTS_URL}/c1/unbookmark"' in first
    # after Link
    assert first.index('class="permalink"') < first.index('class="bookmark-control"')
    assert f'action="{COMMENTS_URL}/c2/bookmark"' in comment_actions(text, "c2")
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[post], comments=comments)


@pytest.mark.parametrize("bookmarked", [True, False])
def test_post_page_hidden_comment_bookmark(
    client: TestClient,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    bookmarked: bool,
) -> None:
    comment = _removed(_comment(1, "c1"))
    comment_service.thread.return_value = _hidden_thread(comment)
    bookmark_service.state.return_value = BookmarkState(
        comment_ids=frozenset({1}) if bookmarked else frozenset()
    )

    article = comment_actions(client.get(post.url_path).text, "c1")

    assert (f'action="{COMMENTS_URL}/c1/unbookmark"' in article) is bookmarked
    assert f'action="{COMMENTS_URL}/c1/bookmark"' not in article
    assert 'class="permalink"' not in article


def test_post_page_comment_bookmark_logged_out(
    client: TestClient, comment_service: MagicMock, post: Post
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "c1")])

    assert "bookmark-control" not in client.get(post.url_path).text


BOOKMARKED_COMMENT = BookmarkState(comment_ids=frozenset({1}))


def test_comment_created_bookmark_state(
    client: TestClient,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
    logged_in: Viewer,
) -> None:
    comment = _comment(1, "c1")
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
    comment = _own(_comment(1, "k3x9qa"), logged_in)
    comment_service.edit_comment.return_value = comment
    bookmark_service.state.return_value = BOOKMARKED_COMMENT

    response = client.post(COMMENT_EDIT_URL, data={"text": "x"}, headers=HTMX)

    assert response.status_code == 200
    assert f'action="{COMMENTS_URL}/k3x9qa/unbookmark"' in response.text
    bookmark_service.state.assert_awaited_once_with(logged_in, comments=[comment])


def test_comment_moderated_bookmark_state(
    client: TestClient,
    auth: MagicMock,
    moderation_service: MagicMock,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    post: Post,
) -> None:
    holder = _log_in_holder(client, auth, Grant.COMMENT_REMOVE)
    comment = _removed(_comment(1, "k3x9qa"), reason=None)
    moderation_service.set_comment_removed.return_value = comment
    comment_service.comment_html.return_value = "<p>words</p>"
    bookmark_service.state.return_value = BOOKMARKED_COMMENT

    response = client.post(
        f"{COMMENTS_URL}/k3x9qa/mod/remove",
        headers={**HTMX, "referer": f"http://testserver{post.url_path}"},
    )

    assert response.headers["hx-retarget"] == "#comment-k3x9qa > .comment-itself"
    assert f'action="{COMMENTS_URL}/k3x9qa/unbookmark"' in response.text
    bookmark_service.state.assert_awaited_once_with(holder, comments=[comment])
