"""The submit and post pages, and the author's edit, tags and delete routes."""

import re
from collections.abc import Callable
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
from endless_moe.models import Comment, Group, Post, PostEdit
from endless_moe.models.post import TITLE_MAX_LENGTH
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.comments import Thread
from endless_moe.services.mod_notes import ModNoteSummary
from endless_moe.services.posts import (
    NotPostAuthor,
    PostEditInvalid,
    PostingRestricted,
    SubmissionInvalid,
)
from tests.unit.builders import (
    make_comment,
    make_log_entry,
    make_post,
    make_thread,
    make_user,
    make_viewer,
)
from tests.unit.routers.pages import (
    BOOKMARKS_BACK,
    HTMX,
    LISTING_BACK,
    LISTING_HTMX,
    form_part,
    listing_item,
    mod_tools,
    page_header,
    page_part,
    post_actions,
    post_article,
    preview_body,
    referer,
)

DELETED_AT = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)
NOTE_AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
TITLE_LOCKED = "Titles can only be changed in the first 5 minutes."
DELETE_URL = "/~anime/abc123/delete"
EDIT_URL = "/~anime/abc123/edit"
TAGS_URL = "/~anime/abc123/tags"
BODY_URL = "/~anime/abc123/_body"
SOURCE_URL = "/~anime/abc123/_source"
FIELDS = {
    "title": "NGNL season 2 announced",
    "link": "example.com",
    "text": "Body",
    "tags": "spoilers\r\nfrieren",
}
# pages a form returns to
ORIGINS = [
    "/~anime?sort=new",
    "/user/SomeOne?type=post&after=1734567890123456",
    "/mod/reports?after=abc123",
    "/mod/mail/cv2abc34",
]
# pages it doesn't return to. the first two are the post page itself
IGNORED_ORIGINS = [
    "/~anime/abc123",
    "/~anime/abc123/some_title",
    "/\\evil",
    "/~anime?sort=junk",
]
HIDDEN_COMMENTS_LINE = (
    '<p class="comments-concealed">Comments are hidden with the post.'
    " Show the post to read them.</p>"
)


def _edit_section(html: str) -> str:
    return page_part(html, '<details class="edit-control"', "</details>")


def _tags_section(html: str) -> str:
    return page_part(html, '<details class="tags-control"', "</details>")


def _sidebar(html: str) -> str:
    return html[html.index('<aside id="sidebar" popover>') :]


# the post page


def test_post_page_logged_out(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock
) -> None:
    post = make_post(title="NGNL season 2 announced", link="https://example.com/news", text="x")
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread("<p>rendered</p>", [], 0)

    response = client.get(post.url_path)

    assert response.status_code == 200
    assert '<h1 class="heading-main">NGNL season 2 announced</h1>' in response.text
    assert "<title>NGNL season 2 announced - endless.moe</title>" in response.text
    # url_for gives an absolute URL
    script = '<script src="http://testserver/static/js/spoilers.js" defer></script>'
    assert script in response.text
    assert '<a href="https://example.com/news" rel="nofollow ugc">' in response.text
    assert '<div class="post-text" hx-ignore><p>rendered</p></div>' in response.text
    assert (
        '<details class="source-control" name="actions-post" hx-get="/~anime/abc123/_source"'
        in response.text
    )
    assert 'hx-trigger="toggle once"' in response.text
    assert '<a href="/~anime/abc123/_source">View source</a>' in response.text
    # the sidebar holds only the empty section, which main.css hides
    assert '<section id="post-log" class="post-log"></section>' in _sidebar(response.text)
    post_service.post.assert_awaited_once_with("abc123")
    post_service.record_visit.assert_not_awaited()
    comment_service.thread.assert_awaited_once_with(post, None, None)


def test_post_page_member(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    mod_log_service: MagicMock,
    logged_in: Viewer,
) -> None:
    post = make_post(user=make_user(id=3, username="SomeOne"))
    post_service.post.return_value = post
    last_visit = datetime(2026, 12, 1, tzinfo=UTC)
    post_service.record_visit.return_value = last_visit

    text = client.get(post.url_path).text

    assert '<a href="/~anime">~anime</a>' in page_header(text)
    article = post_article(text)
    assert article.startswith('<article id="post" class="post">')
    assert re.search(
        r"Posted\s*<time[^>]*>[^<]*</time>\s*by\s*"
        r'<a class="post-author" href="/user/SomeOne">SomeOne</a>',
        article,
    )
    assert 'href="/~anime"' not in article
    assert "official" not in article
    assert "edit-versions" not in text
    for marker in ("mod-note-badge", "/mod/notes", "Add mod note"):
        assert marker not in text
    assert '<section id="post-log" class="post-log"></section>' in _sidebar(text)
    assert "Post log" not in text
    post_service.record_visit.assert_awaited_once_with(post, logged_in)
    comment_service.thread.assert_awaited_once_with(post, logged_in, last_visit)
    mod_log_service.post_log.assert_awaited_once_with(post, logged_in)


def test_post_page_author(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(
        text="**body**", tags=["a", "b"], pinned_tags=["a"], user=make_user(id=logged_in.id)
    )
    post_service.post.return_value = post
    # the edit preview can't use this because it would repeat the post's element ids
    comment_service.thread.return_value = Thread("<p><strong>body</strong></p>", [], 0)

    text = client.get(post.url_path).text

    edit = _edit_section(text)
    assert 'action="/~anime/abc123/edit"' in edit
    assert ">**body**</textarea>" in edit
    assert ">a\nb</textarea>" in edit
    tag_input = '<tag-input data-kind="post" data-saved="a\nb" data-pinned="a">'
    assert tag_input in edit
    assert 'name="link"' not in edit
    assert preview_body(edit, "edit-text-post") == ""
    assert "from:'closest details'" in edit
    delete = page_part(text, '<details class="delete-control" name="actions-post">', "</details>")
    assert 'action="/~anime/abc123/delete"' in delete
    assert "Delete this post" in delete
    tags = _tags_section(text)
    assert tags.startswith('<details class="tags-control" name="actions-post">')
    assert '<form id="tags-form-post"' in tags
    assert 'action="/~anime/abc123/tags"' in tags
    assert ">a\nb</textarea>" in tags
    assert tag_input in tags
    assert "Added by a moderator and can't be removed: a." in tags
    assert text.index(edit) < text.index(delete) < text.index(tags)
    assert "appeal-link" not in text


def test_post_page_author_controls_absent_logged_out(
    client: TestClient, post_service: MagicMock
) -> None:
    post = make_post(text="body", tags=["a", "b"], pinned_tags=["a"])
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert 'action="/~anime/abc123/edit"' not in text
    assert 'action="/~anime/abc123/tags"' not in text
    assert 'action="/~anime/abc123/delete"' not in text
    assert "Delete this post" not in text


def test_post_page_author_controls_absent_for_member(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(text="body", tags=["a", "b"], pinned_tags=["a"], user=make_user(id=3))
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert 'action="/~anime/abc123/edit"' not in text
    assert 'action="/~anime/abc123/tags"' not in text
    assert 'action="/~anime/abc123/delete"' not in text
    assert "Delete this post" not in text


def test_post_page_admin_on_others_post(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, admin: Viewer
) -> None:
    post = make_post(user=make_user(id=3))
    post_service.post.return_value = post
    edits = [
        PostEdit(
            created_at=datetime(2026, 10, 19, tzinfo=UTC), text="<b>old</b> words", tags=["x"]
        ),
        PostEdit(created_at=datetime(2026, 10, 18, tzinfo=UTC), text=None, tags=[]),
    ]
    comment_service.thread.return_value = Thread(None, [], 0, post_edits=edits)

    text = client.get(post.url_path).text

    versions = page_part(
        mod_tools(text), '<details class="edit-versions" name="mod-post-abc123">', "</details>"
    )
    assert "<summary>2 earlier versions</summary>" in versions
    assert '<pre class="markdown-source">&lt;b&gt;old&lt;/b&gt; words</pre>' in versions
    assert '<pre class="markdown-source"></pre>' in versions
    assert "<li>x</li>" in versions
    assert versions.index("purges Nov 18") < versions.index("purges Nov 17")
    article = post_article(text)
    assert 'class="edit-control"' not in article
    # admins delete other users' posts from the Mod menu instead
    assert '<details class="delete-control" name="actions-post">' not in article


def test_post_page_without_text(client: TestClient, post_service: MagicMock) -> None:
    post = make_post(link="https://example.com/")
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert "post-text" not in text
    assert "source-control" not in text
    # only Link is left when logged out
    actions = post_actions(text)
    assert actions.startswith('<div class="actions">\n\n<a class="permalink"')
    assert "<details" not in actions


def test_post_page_referred_by_itself_keeps_previous_visit(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(title="Kōhai news")
    post_service.post.return_value = post
    previous = datetime(2026, 12, 1, tzinfo=UTC)
    post_service.previous_visit.return_value = previous

    client.get(post.url_path, headers=referer(quote(post.url_path)))

    post_service.record_visit.assert_not_awaited()
    post_service.previous_visit.assert_awaited_once_with(post, logged_in)
    comment_service.thread.assert_awaited_once_with(post, logged_in, previous)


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
    client: TestClient, post_service: MagicMock, logged_in: Viewer, post: Post, path: str
) -> None:
    client.get(post.url_path, headers=referer(path))

    post_service.record_visit.assert_not_awaited()
    post_service.previous_visit.assert_awaited_once_with(post, logged_in)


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
    client: TestClient, post_service: MagicMock, logged_in: Viewer, post: Post, referrer: str
) -> None:
    client.get(post.url_path, headers={"Referer": referrer.format(path=post.url_path)})

    post_service.record_visit.assert_awaited_once_with(post, logged_in)
    post_service.previous_visit.assert_not_awaited()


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
    client: TestClient, post_service: MagicMock, path: str
) -> None:
    post_service.post.return_value = make_post(title="NGNL season 2 announced")

    response = client.get(path)

    assert response.status_code == 302
    assert response.headers["location"] == "/~anime/abc123/ngnl_season_2_announced"


def test_post_page_without_title_slug(client: TestClient, post_service: MagicMock) -> None:
    post_service.post.return_value = make_post(title="?!")

    assert client.get("/~anime/abc123").status_code == 200
    assert client.get("/~anime/abc123/x").headers["location"] == "/~anime/abc123"


def test_non_ascii_title_redirect_followable(client: TestClient, post_service: MagicMock) -> None:
    post_service.post.return_value = make_post(title="呪術廻戦")

    location = client.get("/~anime/abc123").headers["location"]

    assert location == "/~anime/abc123/" + quote("呪術廻戦")
    assert client.get(location).status_code == 200


def test_post_page_not_found(client: TestClient) -> None:
    assert client.get("/~anime/nope").status_code == 404


def test_nested_group_header_context(client: TestClient, post_service: MagicMock) -> None:
    post = make_post(group=Group(id=2, path="anime.episodes"))
    post_service.post.return_value = post

    header = page_header(client.get(post.url_path).text)

    assert '<a href="/~anime">~anime</a>.<a href="/~anime.episodes">episodes</a>' in header


def test_post_page_uses_settings_dependency(
    client: TestClient, post_service: MagicMock, admin: Viewer
) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        database_url="", redis_url="", edit_grace_seconds=10**9, purge_retention_seconds=86400
    )
    post = make_post(created_at=datetime(2026, 10, 18, tzinfo=UTC), user=make_user(id=admin.id))
    post_service.post.return_value = post

    # the post is still in the overridden grace period
    assert 'name="title"' in client.get(post.url_path).text

    deleted = make_post(slug="def456", deleted_at=DELETED_AT)
    post_service.post.return_value = deleted

    assert "Deleted · purges Oct 21" in client.get(deleted.url_path).text


@pytest.mark.parametrize("viewer", [make_viewer(), make_viewer(is_admin=True)])
def test_post_page_ids_unique(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    viewer: Viewer,
) -> None:
    # the Change tags form and the top-level comment form both have a tags field
    log_in(viewer)
    post = make_post(text="body", tags=["a"], user=make_user(id=viewer.id))
    post_service.post.return_value = post

    ids = re.findall(r'\sid="([^"]+)"', client.get(post.url_path).text)

    assert "change-tags-post" in ids
    assert "tags-post" in ids
    assert len(ids) == len(set(ids))


def test_post_actions_order(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock
) -> None:
    holder = log_in(make_viewer(Grant.POST_REMOVE))
    post = make_post(text="words", user=make_user(id=holder.id))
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


@pytest.mark.parametrize(
    ("viewer", "age", "shown"),
    [
        (make_viewer(), timedelta(minutes=1), True),
        (make_viewer(), timedelta(hours=1), False),
        (make_viewer(Grant.EDIT_TITLE), timedelta(hours=1), True),
        (make_viewer(Grant.ALL), timedelta(hours=1), True),
        (make_viewer(Grant.EDIT_TAGS), timedelta(hours=1), False),
    ],
)
def test_author_form_title_field(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    viewer: Viewer,
    age: timedelta,
    shown: bool,
) -> None:
    log_in(viewer)
    post = make_post(created_at=datetime.now(UTC) - age, user=make_user(id=viewer.id))
    post_service.post.return_value = post

    section = _edit_section(client.get(post.url_path).text)

    assert ('name="title"' in section) is shown


@pytest.mark.parametrize(("pinned", "shown"), [(["spoilers", "news"], True), ([], False)])
def test_author_form_pinned_line(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, pinned: list[str], shown: bool
) -> None:
    post = make_post(tags=["spoilers", "news"], pinned_tags=pinned, user=make_user(id=logged_in.id))
    post_service.post.return_value = post

    section = _edit_section(client.get(post.url_path).text)

    line = (
        '<p class="form-hint tag-hint-pinned" id="edit-tags-pinned-post">'
        "Added by a moderator and can't be removed: spoilers, news.</p>"
    )
    assert (line in section) is shown
    assert ("edit-tags-hint-post edit-tags-pinned-post" in section) is shown


def test_post_tags_control_title_grant_author(
    client: TestClient, log_in: Callable[[Viewer], Viewer], post_service: MagicMock
) -> None:
    holder = log_in(make_viewer(Grant.EDIT_TITLE, Grant.EDIT_TAGS))
    post = make_post(user=make_user(id=holder.id))
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert '<details class="tags-control"' in text
    assert "grant-edit-control" not in text


def test_post_edited_marker(client: TestClient, post_service: MagicMock) -> None:
    post = make_post(edited_at=datetime(2026, 10, 18, 13, 0, tzinfo=UTC))
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert '<span class="edited">(edited <time datetime="2026-10-18T13:00:00+00:00"' in text
    assert 'title="2026-10-18 13:00 UTC"' in text


def test_post_versions_one(client: TestClient, post: Post, comment_service: MagicMock) -> None:
    edits = [PostEdit(created_at=datetime(2026, 10, 19, tzinfo=UTC), text="old", tags=[])]
    comment_service.thread.return_value = Thread(None, [], 0, post_edits=edits)

    assert "<summary>1 earlier version</summary>" in client.get(post.url_path).text


# deleted posts


def test_deleted_post_page(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock
) -> None:
    post_service.post.return_value = make_post(
        title="Secret title",
        link="https://example.com/secret",
        text="x",
        tags=["secret-tag"],
        created_at=datetime(2026, 10, 18, 12, 0, tzinfo=UTC),
        edited_at=datetime(2026, 10, 18, 13, 0, tzinfo=UTC),
        deleted_at=DELETED_AT,
        user=make_user(username="SomeOne"),
    )
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    response = client.get("/~anime/abc123")

    assert response.status_code == 200
    assert "Secret title" not in response.text
    assert "secret" not in response.text
    assert "SomeOne" not in response.text
    assert "<title>[deleted] - endless.moe</title>" in response.text
    assert '<h1 class="heading-main">[deleted]</h1>' in response.text
    assert '<a href="/~anime">~anime</a>' in page_header(response.text)
    assert "deleted-visible" not in response.text
    assert "(edited" not in response.text
    assert 'id="post-log"' not in response.text
    article = page_part(response.text, '<article class="post">', "</article>")
    assert re.search(r'Posted\s*<time datetime="2026-10-18T12:00:00\+00:00"', article)
    assert " by " not in article
    assert 'href="/~anime"' not in article


def test_deleted_post_page_author(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.post.return_value = make_post(
        deleted_at=DELETED_AT, admin_deleted=False, user=make_user(id=logged_in.id)
    )
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get("/~anime/abc123").text

    assert "comment-form-post" not in text
    assert 'class="comment-form"' not in text
    assert 'class="edit-control"' not in text
    assert "deleted-label" not in text
    assert "appeal-link" not in text


def test_deleted_post_page_admin(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, admin: Viewer
) -> None:
    # the admin is the author too, but a deleted post has no edit or delete control
    post_service.post.return_value = make_post(
        title="Secret title",
        deleted_at=DELETED_AT,
        admin_deleted=False,
        user=make_user(id=admin.id),
    )
    edits = [PostEdit(created_at=datetime(2026, 10, 19, tzinfo=UTC), text="old", tags=[])]
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0, post_edits=edits)

    text = client.get("/~anime/abc123").text

    assert '<h1 class="heading-main">Secret title</h1>' in text
    assert '<article id="post" class="post deleted-visible">' in text
    assert '<p class="deleted-label">Deleted · purges Nov 19</p>' in text
    assert "<p>secret text</p>" in text
    assert '<details class="edit-versions" name="mod-post-abc123">' in text
    assert 'class="edit-control"' not in text
    assert "delete-control" not in text
    assert "/delete" not in text


@pytest.mark.parametrize("viewer", [make_viewer(), make_viewer(banned=True)])
def test_admin_deleted_notice_author(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    comment_service: MagicMock,
    viewer: Viewer,
) -> None:
    log_in(viewer)
    post_service.post.return_value = make_post(
        title="Secret title",
        text="x",
        tags=["secret-tag"],
        deleted_at=DELETED_AT,
        admin_deleted=True,
        user=make_user(id=viewer.id),
    )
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


def test_admin_deleted_notice_admin(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, admin: Viewer
) -> None:
    post_service.post.return_value = make_post(
        deleted_at=DELETED_AT, admin_deleted=True, user=make_user(id=3)
    )
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0)

    text = client.get("/~anime/abc123").text

    assert '<p class="deleted-label">Deleted by an admin · purges Nov 19</p>' in text
    assert "<p>secret text</p>" in text
    assert "appeal-link" not in text
    assert "/delete" not in text


@pytest.mark.parametrize(
    "viewer",
    # for an admin, hidden content means it was purged
    [make_viewer(is_admin=True), make_viewer(Grant.POST_REMOVE)],
    ids=["admin_purged", "remove_holder"],
)
def test_admin_deleted_notice_hidden_content(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    comment_service: MagicMock,
    viewer: Viewer,
) -> None:
    log_in(viewer)
    post_service.post.return_value = make_post(
        title="Secret title", deleted_at=DELETED_AT, admin_deleted=True, user=make_user(id=3)
    )
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get("/~anime/abc123").text

    assert '<p class="deleted-label">Deleted by an admin</p>' in text
    assert "appeal-link" not in text
    assert "Secret title" not in text


@pytest.mark.parametrize(
    "viewer",
    [
        make_viewer(),
        make_viewer(Grant.POST_LOCK),
        make_viewer(Grant.COMMENT_REMOVE, Grant.EDIT_TAGS),
        make_viewer(Grant.POST_REMOVE, banned=True),
    ],
    ids=["member", "lock", "other_remove", "banned_remove_holder"],
)
def test_admin_deleted_notice_absent(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    comment_service: MagicMock,
    viewer: Viewer,
) -> None:
    log_in(viewer)
    post_service.post.return_value = make_post(
        deleted_at=DELETED_AT, admin_deleted=True, user=make_user(id=3)
    )
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get("/~anime/abc123").text

    assert '<h1 class="heading-main">[deleted]</h1>' in text
    assert "deleted-label" not in text
    assert "appeal-link" not in text


def test_admin_deleted_notice_absent_logged_out(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock
) -> None:
    post_service.post.return_value = make_post(deleted_at=DELETED_AT, admin_deleted=True)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    assert "deleted-label" not in client.get("/~anime/abc123").text


# removed posts


def test_removed_post_page_hidden(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    mod_log_service: MagicMock,
    logged_in: Viewer,
) -> None:
    post_service.post.return_value = make_post(
        title="Secret title",
        link="https://example.com/secret",
        text="x",
        tags=["secret-tag"],
        distinguished_as="moderator",
        removed_at=DELETED_AT,
        removed_by=make_user(id=5, username="ModName"),
        removal_reason="spam",
        user=make_user(id=3, username="SomeOne"),
    )
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)
    mod_log_service.post_log.return_value = [
        make_log_entry(action="post_removed", actor=None, description="removed the post")
    ]

    response = client.get("/~anime/abc123")

    assert response.status_code == 200
    assert "<title>[removed] - endless.moe</title>" in response.text
    assert '<h1 class="heading-main">[removed]</h1>' in response.text
    assert "Secret title" not in response.text
    assert "secret" not in response.text
    assert "SomeOne" not in response.text
    assert "spam" not in response.text
    assert "ModName" not in response.text
    assert "official" not in response.text[: response.text.index('<aside id="sidebar" popover>')]
    # comments on a removed post stay open
    assert 'id="comment-form-post"' in response.text
    sidebar = _sidebar(response.text)
    assert '<span class="log-user">a moderator</span>' in sidebar
    assert "removed the post" in sidebar


def test_removed_post_titled_url_redirects(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock
) -> None:
    post_service.post.return_value = make_post(title="Secret title", removed_at=DELETED_AT)

    response = client.get("/~anime/abc123/secret_title")

    assert response.status_code == 302
    assert response.headers["location"] == "/~anime/abc123"
    comment_service.thread.assert_not_awaited()


def test_removed_post_page_author(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.post.return_value = make_post(
        title="Secret title",
        removed_at=DELETED_AT,
        removed_by=make_user(id=5, username="ModName"),
        removal_reason="spam",
        user=make_user(id=logged_in.id),
    )
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0)

    text = client.get("/~anime/abc123").text

    assert '<h1 class="heading-main">Secret title</h1>' in text
    assert (
        '<p class="removed-label">Removed by a moderator '
        '<a class="appeal-link" href="/messages/appeal/abc123">Appeal</a></p>'
    ) in text
    assert "ModName" not in text
    assert "spam" not in text


@pytest.mark.parametrize(
    ("reason", "label"), [("spam", "Removed by ModName: spam"), (None, "Removed by ModName")]
)
def test_removed_post_page_holder(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    comment_service: MagicMock,
    reason: str | None,
    label: str,
) -> None:
    log_in(make_viewer(Grant.POST_REMOVE))
    post_service.post.return_value = make_post(
        removed_at=DELETED_AT,
        removed_by=make_user(id=5, username="ModName"),
        removal_reason=reason,
        user=make_user(id=3),
    )
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0)

    text = client.get("/~anime/abc123").text

    assert f'<p class="removed-label">{label}</p>' in text
    assert "appeal-link" not in text


def test_removed_deleted_post_admin_author_no_appeal_link(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, admin: Viewer
) -> None:
    post_service.post.return_value = make_post(
        removed_at=DELETED_AT,
        removed_by=make_user(id=5, username="ModName"),
        deleted_at=DELETED_AT,
        user=make_user(id=admin.id),
    )
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0)

    text = client.get("/~anime/abc123").text

    assert "removed-label" in text
    assert "appeal-link" not in text


def test_post_actions_on_hidden_removed_post(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    comment_service: MagicMock,
) -> None:
    log_in(make_viewer(Grant.POST_LOCK))
    post = make_post(title="Secret title", text="x", removed_at=DELETED_AT)
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    text = client.get(post.url_path).text

    assert '<h1 class="heading-main">[removed]</h1>' in text
    assert "Secret title" not in text
    article = page_part(text, '<article class="post">', "</article>")
    assert '<details class="post-mod-menu" name="actions-post">' in article
    assert "<summary>Lock comments</summary>" in article
    assert 'class="permalink"' not in article
    assert "source-control" not in article
    assert "report-control" not in article
    assert "grant-edit-control" not in article


# the post log


def test_post_page_shows_post_log(
    client: TestClient,
    post: Post,
    mod_log_service: MagicMock,
    logged_in: Viewer,
) -> None:
    author_entry = make_log_entry(
        slug="ent222",
        action="post_title_edited",
        actor=make_user(id=3, username="SomeOne"),
        is_op=True,
        description='changed the title from "Old" to "New"',
    )
    helper_entry = make_log_entry(
        actor=make_user(id=8, username="Helper"),
        description="added tag 'spoilers'",
        redact_slug="ent111",
    )
    mod_log_service.post_log.return_value = [author_entry, helper_entry]

    text = client.get(post.url_path).text

    sidebar = _sidebar(text)
    assert '<section id="post-log" class="post-log">' in sidebar
    assert "<summary>Post log (2)</summary>" in sidebar
    assert "added tag &#39;spoilers&#39;" in sidebar
    assert "changed the title from &#34;Old&#34; to &#34;New&#34;" in sidebar
    assert '<a class="log-user" href="/user/SomeOne">SomeOne</a> (OP)' in sidebar
    assert '<a class="log-user" href="/user/Helper">Helper</a>\n' in sidebar
    assert "Reason:" not in sidebar
    assert "redact-control" not in text
    # the log is in the sidebar only, not the article
    assert "Post log" not in text[: text.index('<aside id="sidebar" popover>')]
    mod_log_service.post_log.assert_awaited_once_with(post, logged_in)


def test_post_log_logged_out(client: TestClient, post: Post, mod_log_service: MagicMock) -> None:
    mod_log_service.post_log.return_value = [
        make_log_entry(
            action="comment_distinguished",
            actor=make_user(id=8, username="Helper"),
            description="marked a comment as official (Moderator)",
            comment=Comment(slug="k3x9qa"),
            redact_slug=None,
        )
    ]

    sidebar = _sidebar(client.get(post.url_path).text)

    assert '<span class="log-user">Helper</span>' in sidebar
    assert 'href="/user/Helper"' not in sidebar
    assert (
        '<span class="log-description">marked <a href="#comment-k3x9qa">a comment</a>'
        " as official (Moderator)</span>"
    ) in sidebar
    mod_log_service.post_log.assert_awaited_once_with(post, None)


def test_post_log_redact_control(
    client: TestClient, post: Post, mod_log_service: MagicMock, admin: Viewer
) -> None:
    mod_log_service.post_log.return_value = [
        make_log_entry(slug="ent111", redact_slug="ent111"),
        make_log_entry(slug="ent222", redact_slug=None),
    ]

    sidebar = _sidebar(client.get(post.url_path).text)

    # on the entry with a redact_slug only
    assert sidebar.count('<details class="redact-control">') == 1
    assert 'action="/mod/post-log/ent111/redact"' in sidebar
    assert 'name="back"' not in sidebar


# mod note badges


def test_front_page_no_note_badge_for_member(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.front_page.return_value = PostPage([make_post(user=make_user(id=3))], None)

    text = client.get("/").text

    assert 'id="post-item-abc123"' in text
    for marker in ("mod-note-badge", "/mod/notes", "Add mod note"):
        assert marker not in text


def test_no_note_badge_for_deleted_author(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    mod_note_service: MagicMock,
) -> None:
    log_in(make_viewer(Grant.USER_MOD_NOTES))
    post = make_post(user=make_user(id=8, username=None, deleted_at=DELETED_AT))
    post_service.post.return_value = post
    mod_note_service.summaries.return_value = {8: ModNoteSummary(1, "ban", "Ban", None, NOTE_AT)}

    text = client.get(post.url_path).text

    assert "mod-note-badge" not in text
    assert "Add mod note" not in text


def test_no_note_badge_on_hidden_post(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    comment_service: MagicMock,
    mod_note_service: MagicMock,
) -> None:
    # without the remove grant the holder can't see who wrote a removed post
    log_in(make_viewer(Grant.USER_MOD_NOTES))
    post = make_post(removed_at=DELETED_AT, user=make_user(id=8, username="B"))
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)
    mod_note_service.summaries.return_value = {8: ModNoteSummary(1, "ban", "Ban", None, NOTE_AT)}

    text = client.get(post.url_path).text

    assert "mod-note-badge" not in text
    assert "Add mod note" not in text
    assert 'class="post-mod-menu"' not in text


# distinguished posts


@pytest.mark.parametrize(("value", "label"), [("moderator", "Moderator"), ("admin", "Admin")])
def test_post_distinguished_mark(
    client: TestClient, post_service: MagicMock, value: str, label: str
) -> None:
    post = make_post(distinguished_as=value, user=make_user(username="SomeOne"))
    post_service.post.return_value = post

    article = post_article(client.get(post.url_path).text)

    assert f'<article id="post" class="post official official-{value}">' in article
    author = '<span class="post-author">SomeOne</span>'
    mark = f'<span class="official-label official-{value}">{label}</span>'
    assert article.index(author) < article.index(mark)


def test_no_mark_on_placeholder_deleted_post(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(
        distinguished_as="moderator",
        deleted_at=DELETED_AT,
        admin_deleted=True,
        user=make_user(id=3),
    )
    post_service.post.return_value = post
    post_service.front_page.return_value = PostPage([post], None)
    comment_service.thread.return_value = Thread(None, [], 0, post_hidden=True)

    page = client.get("/~anime/abc123").text
    listing = client.get("/").text

    assert "[deleted]" in page
    assert "official" not in page[: page.index('<aside id="sidebar" popover>')]
    assert "[deleted]" in listing
    assert "official" not in listing


def test_post_label_beside_deleted_author(client: TestClient, post_service: MagicMock) -> None:
    post = make_post(distinguished_as="moderator", user=make_user(deleted_at=DELETED_AT))
    post_service.post.return_value = post

    article = post_article(client.get(post.url_path).text)

    assert re.search(
        r'<span class="post-author">\[deleted\]</span></span>\s*'
        r'<span class="official-label official-moderator">Moderator</span>',
        article,
    )


# spoiler and NSFW gates


def test_post_page_tagged_post_gated(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(text="x", tags=["spoiler.frieren"], user=make_user(id=3))
    post_service.post.return_value = post
    comment_service.thread.return_value = make_thread(
        make_comment(), text_html="<p>secret text</p>"
    )

    text = client.get(post.url_path).text

    article = post_article(text)
    label_at = article.index(
        '<li class="tag-spoiler"><a href="/~anime?tag=spoiler.frieren">spoiler.frieren</a></li>'
    )
    gate_at = article.index('<details class="concealed">')
    text_at = article.index("<p>secret text</p>")
    gate_end = article.index("</details>", text_at)
    assert label_at < gate_at < text_at < gate_end < article.index('<div class="actions">')
    assert '<span class="concealed-label">Spoiler: frieren</span>' in article
    assert HIDDEN_COMMENTS_LINE in text


def test_post_page_tagged_no_comments_no_hidden_line(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(text="x", tags=["spoiler.frieren"], user=make_user(id=3))
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0)

    text = client.get(post.url_path).text

    assert '<details class="concealed">' in text
    assert "comments-concealed" not in text


def test_post_page_untagged_not_gated_hidden_line_rendered(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(text="x", tags=[], user=make_user(id=3))
    post_service.post.return_value = post
    comment_service.thread.return_value = make_thread(
        make_comment(text_html="<p>a comment</p>"), text_html="<p>secret text</p>"
    )

    text = client.get(post.url_path).text

    assert "<p>a comment</p>" in text
    # CSS only shows it while the post's gate is closed. an htmx tag edit can add a gate
    assert HIDDEN_COMMENTS_LINE in text
    assert 'class="concealed' not in text


def test_post_page_author_not_gated(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(text="x", tags=["spoiler.frieren"], user=make_user(id=logged_in.id))
    post_service.post.return_value = post

    text = client.get(post.url_path).text

    assert (
        '<li class="tag-spoiler"><a href="/~anime?tag=spoiler.frieren">spoiler.frieren</a></li>'
    ) in text
    assert 'class="concealed' not in text


def test_post_page_deleted_tagged_post_gated_for_admin(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, admin: Viewer
) -> None:
    post = make_post(text="x", tags=["nsfw"], deleted_at=DELETED_AT, user=make_user(id=3))
    post_service.post.return_value = post
    comment_service.thread.return_value = Thread("<p>secret text</p>", [], 0)

    article = post_article(client.get(post.url_path).text)

    assert article.startswith('<article id="post" class="post deleted-visible">')
    deleted_at = article.index("Deleted · purges")
    label_at = article.index('<li class="tag-nsfw"><a href="/~anime?tag=nsfw">nsfw</a></li>')
    gate_at = article.index('<details class="concealed concealed-nsfw">')
    assert deleted_at < gate_at
    assert label_at < gate_at < article.index("<p>secret text</p>")


# other pages


def test_no_sidebar_logged_out(client: TestClient) -> None:
    assert "<aside" not in client.get("/login").text


def test_spoiler_script_served(client: TestClient) -> None:
    response = client.get("/static/js/spoilers.js")

    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]


# the post's body and source


def test_post_body_htmx(client: TestClient, post_service: MagicMock) -> None:
    post_service.post_body.return_value = (
        make_post(text="**hi**"),
        "<p><strong>hi</strong></p>",
    )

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


def test_post_body_without_htmx_redirects(client: TestClient, post_service: MagicMock) -> None:
    post = make_post(text="x")
    post_service.post_body.return_value = (post, "<p>x</p>")

    response = client.get(BODY_URL)

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    assert response.headers["vary"] == "HX-Request"


def test_post_body_not_found(client: TestClient, post_service: MagicMock) -> None:
    post_service.post_body.side_effect = PostNotFound("abc123")

    assert client.get(BODY_URL, headers=HTMX).status_code == 404


def test_post_body_passes_viewer(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.post_body.return_value = (make_post(text="x"), "<p>x</p>")

    client.get(BODY_URL, headers=HTMX)

    post_service.post_body.assert_awaited_once_with("abc123", logged_in)
    post_service.record_visit.assert_not_awaited()


def test_post_source_htmx(client: TestClient, post_service: MagicMock) -> None:
    source = "**hi** <b>x</b>"
    post_service.post_source.return_value = (make_post(text=source), source)

    response = client.get(SOURCE_URL, headers=HTMX)

    assert response.status_code == 200
    assert response.text.strip() == '<pre class="markdown-source">**hi** &lt;b&gt;x&lt;/b&gt;</pre>'
    assert response.headers["vary"] == "HX-Request"
    post_service.post_source.assert_awaited_once_with("abc123", None)


def test_post_source_page(client: TestClient, post_service: MagicMock) -> None:
    post_service.post_source.return_value = (make_post(text="**hi**"), "**hi**")

    response = client.get(SOURCE_URL)

    assert response.status_code == 200
    assert "<title>Source - endless.moe</title>" in response.text
    assert '<a href="/~anime/abc123/ngnl_season_2_announced">Back</a>' in response.text
    assert '<pre class="markdown-source">**hi**</pre>' in response.text
    assert response.headers["vary"] == "HX-Request"
    # the titled post page would have looked the post up instead
    post_service.post.assert_not_awaited()


def test_post_source_not_found(client: TestClient, post_service: MagicMock) -> None:
    post_service.post_source.side_effect = PostNotFound("abc123")

    assert client.get(SOURCE_URL).status_code == 404


def test_post_source_passes_viewer(
    client: TestClient, post_service: MagicMock, admin: Viewer
) -> None:
    post_service.post_source.return_value = (make_post(text="x"), "x")

    client.get(SOURCE_URL)

    post_service.post_source.assert_awaited_once_with("abc123", admin)


# submitting


def test_submit_form(client: TestClient, post_service: MagicMock, logged_in: Viewer) -> None:
    response = client.get("/~anime/submit")

    assert response.status_code == 200
    header = page_header(response.text)
    assert '<div class="site-header-context"><a href="/~anime">~anime</a></div>' in header
    form = form_part(response.text, "submit-form")
    for name in ("title", "link", "text", "tags"):
        assert f'name="{name}"' in form
    assert 'name="group"' not in response.text
    assert '<tag-input data-kind="post">' in form
    assert 'action="/~anime/submit"' in form
    assert 'hx-post="/~anime/submit"' in form
    assert f'maxlength="{TITLE_MAX_LENGTH}"' in form
    assert preview_body(form, "text") == ""
    assert 'hx-post="/preview/markdown"' in form
    post_service.submit_group.assert_awaited_once_with(logged_in, "anime")
    # the route wins over the post page's /~{group_path}/{slug}
    post_service.post.assert_not_awaited()


def test_submit_form_logged_out(client: TestClient, post_service: MagicMock) -> None:
    response = client.get("/~anime/submit")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    post_service.submit_group.assert_not_awaited()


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


@pytest.mark.parametrize("headers", [{}, HTMX])
def test_submit_banned(
    client: TestClient, post_service: MagicMock, banned: Viewer, headers: dict[str, str]
) -> None:
    post_service.submit.side_effect = Banned

    response = client.post("/~anime/submit", data=FIELDS, headers=headers)

    assert response.status_code == 403
    assert '<h1 class="heading-main">Account banned</h1>' in response.text


@pytest.mark.parametrize(
    ("title", "location"),
    [
        ("NGNL season 2 announced", "/~anime/abc123/ngnl_season_2_announced"),
        ("呪術廻戦", "/~anime/abc123/" + quote("呪術廻戦")),
    ],
)
def test_submit_redirects_to_post(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, title: str, location: str
) -> None:
    post_service.submit.return_value = make_post(title=title)

    response = client.post("/~anime/submit", data=FIELDS)

    assert response.status_code == 303
    assert response.headers["location"] == location
    # normalization is the service's job
    post_service.submit.assert_awaited_once_with(
        actor=logged_in,
        group_path="anime",
        title="NGNL season 2 announced",
        link="example.com",
        text="Body",
        tags="spoilers\r\nfrieren",
    )


def test_submit_htmx(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, post: Post
) -> None:
    post_service.submit.return_value = post

    response = client.post("/~anime/submit", data=FIELDS, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == post.url_path
    assert "location" not in response.headers


def test_submit_logged_out(client: TestClient, post_service: MagicMock) -> None:
    # the login session can end between loading the form and sending it
    response = client.post("/~anime/submit", data=FIELDS)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    post_service.submit.assert_not_awaited()


def test_submit_htmx_logged_out(client: TestClient, post_service: MagicMock) -> None:
    response = client.post("/~anime/submit", data=FIELDS, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/login"
    assert "location" not in response.headers
    post_service.submit.assert_not_awaited()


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


def test_submit_invalid(client: TestClient, post_service: MagicMock, logged_in: Viewer) -> None:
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


def test_submit_invalid_htmx(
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


@pytest.mark.parametrize("headers", [HTMX, {}])
def test_submit_invalid_keeps_title_and_preview(
    client: TestClient,
    post_service: MagicMock,
    preview_service: MagicMock,
    logged_in: Viewer,
    headers: dict[str, str],
) -> None:
    post_service.submit.side_effect = SubmissionInvalid(
        {"title": "Typed title", "link": "", "text": "**typed**", "tags": "a..b"},
        {"tags": "Bad tags."},
    )
    preview_service.form_preview.return_value = "<p><strong>typed</strong></p>"

    response = client.post("/~Anime/submit", data=FIELDS, headers=headers)

    assert response.status_code == 422
    assert 'action="/~anime/submit"' in response.text
    assert 'value="Typed title"' in response.text
    assert preview_body(response.text, "text") == "<p><strong>typed</strong></p>"
    preview_service.form_preview.assert_awaited_once_with("**typed**")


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


def test_submit_rate_limited_htmx(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.submit.side_effect = RateLimited(timedelta(minutes=20))

    response = client.post("/~anime/submit", data=FIELDS, headers=HTMX)

    assert response.status_code == 429
    assert response.headers["retry-after"] == "1200"
    assert response.text.startswith('<form id="submit-form"')
    assert '<p class="form-error" role="alert">Too many attempts.' in response.text


# the author's routes


@pytest.mark.parametrize("url", [DELETE_URL, EDIT_URL, TAGS_URL])
def test_author_routes_logged_out(client: TestClient, post_service: MagicMock, url: str) -> None:
    response = client.post(url, data={"text": "x", "tags": "x"})

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    post_service.delete_post.assert_not_awaited()
    post_service.edit_post.assert_not_awaited()
    post_service.edit_post_tags.assert_not_awaited()


@pytest.mark.parametrize(
    ("url", "method", "error", "status"),
    [
        (DELETE_URL, "delete_post", NotPostAuthor("abc123"), 403),
        (EDIT_URL, "edit_post", PostNotFound("abc123"), 404),
        (EDIT_URL, "edit_post", NotPostAuthor("abc123"), 403),
        (TAGS_URL, "edit_post_tags", PostNotFound("abc123"), 404),
        (TAGS_URL, "edit_post_tags", NotPostAuthor("abc123"), 403),
    ],
)
def test_author_routes_refused(
    client: TestClient,
    post_service: MagicMock,
    logged_in: Viewer,
    url: str,
    method: str,
    error: Exception,
    status: int,
) -> None:
    getattr(post_service, method).side_effect = error

    assert client.post(url, data={"text": "x", "tags": "x"}).status_code == status


# deleting


def test_delete_post(client: TestClient, post_service: MagicMock, logged_in: Viewer) -> None:
    post_service.delete_post.return_value = make_post(deleted_at=DELETED_AT)

    # the group in the URL isn't checked
    response = client.post("/~manga/ABC123/delete")

    assert response.status_code == 303
    assert response.headers["location"] == "/~anime/abc123"
    post_service.delete_post.assert_awaited_once_with(actor=logged_in, slug="ABC123")


@pytest.mark.parametrize("origin", ORIGINS)
def test_delete_post_origin(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, origin: str
) -> None:
    post_service.delete_post.return_value = make_post(deleted_at=DELETED_AT)

    response = client.post(DELETE_URL, headers=referer(origin))

    assert response.status_code == 303
    assert response.headers["location"] == origin


@pytest.mark.parametrize("origin", IGNORED_ORIGINS)
def test_delete_post_origin_ignored(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, origin: str
) -> None:
    post_service.delete_post.return_value = make_post(deleted_at=DELETED_AT)

    response = client.post(DELETE_URL, headers=referer(origin))

    assert response.status_code == 303
    assert response.headers["location"] == "/~anime/abc123"


def test_delete_post_htmx_reloads(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.delete_post.return_value = make_post(deleted_at=DELETED_AT)

    response = client.post(DELETE_URL, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/~anime/abc123"


@pytest.mark.parametrize("back", [LISTING_BACK, BOOKMARKS_BACK])
def test_delete_post_htmx_listing(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, back: str
) -> None:
    post_service.delete_post.return_value = make_post(
        title="NGNL season 2 announced",
        text="body",
        deleted_at=DELETED_AT,
        user=make_user(id=logged_in.id),
    )

    text = listing_item(client.post(DELETE_URL, headers={**HTMX, **referer(back)}))

    assert '<a href="/~anime/abc123">[deleted]</a>' in text
    assert '<span class="deleted-label">Deleted</span>' in text
    assert "NGNL" not in text
    assert 'class="actions"' not in text


# editing


def test_edit_post(client: TestClient, post_service: MagicMock, logged_in: Viewer) -> None:
    post_service.edit_post.return_value = make_post(title="New")

    # the group in the URL isn't checked
    response = client.post(
        "/~manga/ABC123/edit", data={"title": "New", "text": "words", "tags": "a\nb"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/~anime/abc123/new"
    post_service.edit_post.assert_awaited_once_with(
        actor=logged_in, slug="ABC123", title="New", text="words", tags="a\nb"
    )


def test_edit_post_without_title_ignores_link(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, post: Post
) -> None:
    post_service.edit_post.return_value = post

    response = client.post(EDIT_URL, data={"text": "words", "link": "https://example.com/"})

    assert response.status_code == 303
    post_service.edit_post.assert_awaited_once_with(
        actor=logged_in, slug="abc123", title=None, text="words", tags=""
    )


def test_edit_post_htmx(
    client: TestClient, post_service: MagicMock, mod_log_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(
        text="new words",
        text_html="<p>new words</p>",
        tags=["spoilers"],
        edited_at=datetime(2026, 10, 18, 13, 0, tzinfo=UTC),
        user=make_user(id=logged_in.id),
    )
    post_service.edit_post.return_value = post
    mod_log_service.post_log.return_value = [make_log_entry(is_op=True)]

    response = client.post(EDIT_URL, data={"text": "new words", "tags": "spoilers"}, headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#post"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert response.text.lstrip().startswith('<article id="post" class="post">')
    assert "<html" not in response.text
    article = post_article(response.text)
    assert "<p>new words</p>" in article
    assert "(edited <time" in article
    log = response.text[response.text.index("</article>") :]
    assert '<section id="post-log" class="post-log" hx-swap-oob="true">' in log
    assert "<summary>Post log (1)</summary>" in log
    assert "(OP)" in log
    mod_log_service.post_log.assert_awaited_once_with(post, logged_in)


def test_edit_post_htmx_article_has_badge(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    mod_note_service: MagicMock,
) -> None:
    holder = log_in(make_viewer(Grant.USER_MOD_NOTES))
    post_service.edit_post.return_value = make_post(user=make_user(id=holder.id))
    mod_note_service.summaries.return_value = {
        holder.id: ModNoteSummary(1, "helpful_user", "Helpful user", None, NOTE_AT)
    }

    response = client.post(EDIT_URL, data={"text": "new words"}, headers=HTMX)

    mod_note_service.summaries.assert_awaited_once_with(holder, {holder.id})
    assert '<span id="mod-note-badge-post-abc123" class="mod-note-badge-slot">' in response.text
    assert 'class="mod-note-badge mod-note-helpful_user"' in response.text


def test_edit_post_htmx_with_title_redirects(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.edit_post.return_value = make_post(title="New")

    response = client.post(EDIT_URL, data={"title": "New", "text": ""}, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/~anime/abc123/new"


def test_edit_post_invalid_htmx(
    client: TestClient, post_service: MagicMock, mod_log_service: MagicMock, logged_in: Viewer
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
    assert "post-log" not in response.text
    mod_log_service.post_log.assert_not_awaited()


def test_edit_post_invalid_htmx_without_title_field(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.edit_post.side_effect = PostEditInvalid(
        make_post(), {"title": "NGNL", "text": "", "tags": "x"}, {"tags": "Bad tags."}
    )

    response = client.post(EDIT_URL, data={"text": "", "tags": "x"}, headers=HTMX)

    assert response.status_code == 422
    assert 'name="title"' not in response.text
    assert "Bad tags." in response.text


def test_edit_post_invalid_no_js(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.edit_post.side_effect = PostEditInvalid(
        make_post(user=make_user(id=logged_in.id)),
        {"title": "NGNL", "text": "typed", "tags": "x"},
        {"tags": "Bad tags."},
    )

    response = client.post(EDIT_URL, data={"text": "typed", "tags": "x"})

    assert response.status_code == 422
    assert "<html" in response.text
    section = _edit_section(response.text)
    assert section.startswith('<details class="edit-control" name="actions-post" open>')
    assert ">typed</textarea>" in section
    assert "Bad tags." in section
    assert 'action="/~anime/abc123/edit"' in section


@pytest.mark.parametrize("headers", [HTMX, {}])
def test_edit_post_invalid_preview(
    client: TestClient,
    post_service: MagicMock,
    preview_service: MagicMock,
    logged_in: Viewer,
    headers: dict[str, str],
) -> None:
    post_service.edit_post.side_effect = PostEditInvalid(
        make_post(user=make_user(id=logged_in.id)),
        {"title": "X", "text": "typed", "tags": ""},
        {"tags": "Bad."},
    )
    preview_service.form_preview.return_value = "<p>typed</p>"

    response = client.post(EDIT_URL, data={"text": "typed"}, headers=headers)

    assert response.status_code == 422
    assert preview_body(response.text, "edit-text-post") == "<p>typed</p>"
    preview_service.form_preview.assert_awaited_once_with("typed")


# changing tags


def test_edit_post_tags(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, post: Post
) -> None:
    post_service.edit_post_tags.return_value = post

    # the group in the URL isn't checked
    response = client.post("/~manga/ABC123/tags", data={"tags": "a\nb"})

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    post_service.edit_post_tags.assert_awaited_once_with(
        actor=logged_in, slug="ABC123", tags="a\nb"
    )


@pytest.mark.parametrize("origin", ORIGINS)
def test_edit_post_tags_origin(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, post: Post, origin: str
) -> None:
    post_service.edit_post_tags.return_value = post

    response = client.post(TAGS_URL, data={"tags": "a"}, headers=referer(origin))

    assert response.status_code == 303
    assert response.headers["location"] == origin


@pytest.mark.parametrize("origin", IGNORED_ORIGINS)
def test_edit_post_tags_origin_ignored(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, post: Post, origin: str
) -> None:
    post_service.edit_post_tags.return_value = post

    response = client.post(TAGS_URL, data={"tags": "a"}, headers=referer(origin))

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path


def test_edit_post_tags_resubmit_back(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, post: Post
) -> None:
    post_service.edit_post_tags.return_value = post

    # the refused form is on the tags route's URL, so its `back` has to win over Referer
    response = client.post(
        TAGS_URL, data={"tags": "a", "back": LISTING_BACK}, headers=referer(TAGS_URL)
    )

    assert response.status_code == 303
    assert response.headers["location"] == LISTING_BACK


def test_edit_post_tags_htmx(
    client: TestClient, post_service: MagicMock, mod_log_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(tags=["frieren"], user=make_user(id=logged_in.id))
    post_service.edit_post_tags.return_value = post
    mod_log_service.post_log.return_value = [make_log_entry(is_op=True)]

    response = client.post(TAGS_URL, data={"tags": "frieren"}, headers=HTMX)

    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#post"
    assert response.headers["hx-reswap"] == "outerHTML"
    assert "<html" not in response.text
    article_at = response.text.index('<article id="post" class="post">')
    log_at = response.text.index('<section id="post-log" class="post-log" hx-swap-oob="true">')
    assert article_at < log_at
    assert "frieren" in response.text[article_at:log_at]
    assert "<summary>Post log (1)</summary>" in response.text
    mod_log_service.post_log.assert_awaited_once_with(post, logged_in)


def test_edit_post_tags_htmx_listing(
    client: TestClient, post_service: MagicMock, mod_log_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.edit_post_tags.return_value = make_post(
        tags=["frieren"], user=make_user(id=logged_in.id)
    )

    text = listing_item(client.post(TAGS_URL, data={"tags": "frieren"}, headers=LISTING_HTMX))

    assert '<li><a href="/~anime?sort=new&amp;period=7d&amp;tag=frieren">frieren</a></li>' in text
    assert 'id="tags-form-post-abc123"' in text
    mod_log_service.post_log.assert_not_awaited()


def test_edit_post_tags_invalid_htmx(
    client: TestClient, post_service: MagicMock, mod_log_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.edit_post_tags.side_effect = PostEditInvalid(
        make_post(tags=["old"]), {"tags": "typed"}, {"tags": "Bad tags."}
    )

    response = client.post(TAGS_URL, data={"tags": "typed"}, headers=HTMX)

    assert response.status_code == 422
    assert response.text.lstrip().startswith('<form id="tags-form-post"')
    assert 'hx-post="/~anime/abc123/tags"' in response.text
    assert ">typed</textarea>" in response.text
    assert '<tag-input data-kind="post" data-saved="old">' in response.text
    assert "Bad tags." in response.text
    assert 'aria-invalid="true"' in response.text
    assert "<html" not in response.text
    mod_log_service.post_log.assert_not_awaited()


@pytest.mark.parametrize("back", [LISTING_BACK, BOOKMARKS_BACK])
def test_edit_post_tags_invalid_htmx_listing(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, back: str
) -> None:
    post_service.edit_post_tags.side_effect = PostEditInvalid(
        make_post(), {"tags": "typed"}, {"tags": "Bad tags."}
    )

    response = client.post(TAGS_URL, data={"tags": "typed"}, headers={**HTMX, **referer(back)})

    assert response.status_code == 422
    # the listing item's form ids
    assert response.text.lstrip().startswith('<form id="tags-form-post-abc123"')
    assert 'id="change-tags-post-abc123"' in response.text
    assert 'name="back"' not in response.text


def test_edit_post_tags_invalid_no_js(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.edit_post_tags.side_effect = PostEditInvalid(
        make_post(tags=["old"], user=make_user(id=logged_in.id)),
        {"tags": "typed"},
        {"tags": "Bad tags."},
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
    assert 'name="back"' not in section
    # the Edit form keeps the post's tags
    assert ">old</textarea>" in _edit_section(response.text)


@pytest.mark.parametrize("back", [LISTING_BACK, "/~anime/abc123"])
def test_edit_post_tags_invalid_no_js_keeps_origin(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, back: str
) -> None:
    post_service.edit_post_tags.side_effect = PostEditInvalid(
        make_post(user=make_user(id=logged_in.id)), {"tags": "typed"}, {"tags": "Bad tags."}
    )

    response = client.post(TAGS_URL, data={"tags": "typed"}, headers=referer(back))

    assert response.status_code == 422
    # a resubmit's Referer is the route's URL, so the form carries the page it came from
    form = form_part(response.text, "tags-form-post")
    assert f'<input type="hidden" name="back" value="{escape(back)}">' in form
