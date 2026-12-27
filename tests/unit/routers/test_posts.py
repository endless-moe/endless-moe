import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from html import escape
from unittest.mock import MagicMock
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from endless_moe.config import Settings, get_settings
from endless_moe.data.groups import GroupNotFound
from endless_moe.data.posts import PostNotFound, PostPage
from endless_moe.data.rate_limits import RateLimited
from endless_moe.errors import Banned
from endless_moe.main import app
from endless_moe.models import Comment, Post, PostEdit, User
from endless_moe.models.post import TITLE_MAX_LENGTH
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer, ViewerBan
from endless_moe.services.comment_tree import build_tree, flatten_tree
from endless_moe.services.comments import Thread
from endless_moe.services.mod_log import LogEntry
from endless_moe.services.mod_notes import ModNoteSummary
from endless_moe.services.posts import (
    NotPostAuthor,
    PostEditInvalid,
    PostingRestricted,
    SubmissionInvalid,
)
from tests.unit.routers.pages import (
    LISTING_BACK,
    form_part,
    listing_item,
    mod_tools,
    page_header,
    post_actions,
    post_article,
)

TITLE_LOCKED = "Titles can only be changed in the first 5 minutes."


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
    assert '<details class="edit-versions" name="mod-post-abc123">' in mod_tools(text)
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
    actions = post_actions(text)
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


def _log_in_holder(client: TestClient, auth: MagicMock, *grants: Grant, user_id: int = 9) -> Viewer:
    user = Viewer(id=user_id, username="Helper", is_admin=False, grants=frozenset(grants), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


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


def _log_in_admin(client: TestClient, auth: MagicMock) -> Viewer:
    admin = Viewer(id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = admin
    return admin


def test_post_actions_link_first(
    client: TestClient, auth: MagicMock, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    _log_in_holder(client, auth, Grant.POST_REMOVE, user_id=7)
    post = make_post(text="words")
    post.user_id = 7
    post_service.post.return_value = post

    actions = post_actions(client.get(post.url_path).text)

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


# notes about users

NOTE_AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


def _authored(post: Post, user_id: int, username: str) -> Post:
    post.user_id = user_id
    post.user = User(id=user_id, username=username)
    return post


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


def _distinguished_post(
    make_post: Callable[..., Post], value: str = "moderator", **overrides: object
) -> Post:
    post = make_post(**overrides)
    post.user_id = 7
    post.distinguished_as = value
    return post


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

    article = post_article(client.get(post.url_path).text)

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
    assert "official" not in post_article(text)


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

    article = post_article(client.get(post.url_path).text)

    assert re.search(
        r'<span class="post-author">\[deleted\]</span></span>\s*'
        r'<span class="official-label official-moderator">Moderator</span>',
        article,
    )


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

    article = post_article(text)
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

    article = post_article(text)
    assert article.startswith('<article id="post" class="post deleted-visible">')
    deleted_at = article.index("Deleted · purges")
    label_at = article.index('<li class="tag-nsfw">nsfw</li>')
    gate_at = article.index('<details class="concealed concealed-nsfw">')
    assert deleted_at < gate_at
    assert label_at < gate_at < article.index("<p>secret text</p>")


def test_nested_group_header_context(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post]
) -> None:
    post = make_post()
    post.group.path = "anime.episodes"
    post_service.post.return_value = post

    header = page_header(client.get(post.url_path).text)

    assert '<a href="/~anime">~anime</a>.<a href="/~anime.episodes">episodes</a>' in header


def test_post_page_byline(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post()
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    article = post_article(text)
    assert re.search(
        r"Posted\s*<time[^>]*>[^<]*</time>\s*by\s*"
        r'<a class="post-author" href="/user/MyUser">MyUser</a>',
        article,
    )
    assert 'href="/~anime"' not in article
    assert '<a href="/~anime">~anime</a>' in page_header(text)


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
    assert '<a href="/~anime">~anime</a>' in page_header(text)


def test_submit_header_context_group(client: TestClient, logged_in: Viewer) -> None:
    header = page_header(client.get("/~anime/submit").text)

    assert '<div class="site-header-context"><a href="/~anime">~anime</a></div>' in header


def _from(path: str) -> dict[str, str]:
    """Return the Referer header of a request sent from `path` on this site."""
    return {"referer": f"http://testserver{path}"}


LISTING_HTMX = {**HTMX, **_from(LISTING_BACK)}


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


def test_delete_post_htmx_listing(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post(text="body")
    post.user_id = logged_in.id
    post.deleted_at = DELETED_AT
    post_service.delete_post.return_value = post

    text = listing_item(client.post("/~anime/abc123/delete", headers=LISTING_HTMX))

    assert f'<a href="{post.url_path}">[deleted]</a>' in text
    assert '<span class="deleted-label">Deleted</span>' in text
    assert "NGNL" not in text
    assert 'class="actions"' not in text


BOOKMARKS_BACK = "/bookmarks?type=post&after=1734567890123456"


def test_delete_post_htmx_from_bookmarks(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post()
    post.user_id = logged_in.id
    post.deleted_at = DELETED_AT
    post_service.delete_post.return_value = post

    text = listing_item(
        client.post("/~anime/abc123/delete", headers={**HTMX, **_from(BOOKMARKS_BACK)})
    )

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

    text = listing_item(client.post(TAGS_URL, data={"tags": "frieren"}, headers=LISTING_HTMX))

    assert "<li>frieren</li>" in text
    assert 'id="tags-form-post-abc123"' in text
    mod_log_service.post_log.assert_not_awaited()


def test_delete_post_htmx_reloads(
    client: TestClient, post_service: MagicMock, make_post: Callable[..., Post], logged_in: Viewer
) -> None:
    post = make_post()
    post.deleted_at = DELETED_AT
    post_service.delete_post.return_value = post

    response = client.post("/~anime/abc123/delete", headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == post.url_path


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
    form = form_part(response.text, "tags-form-post")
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
