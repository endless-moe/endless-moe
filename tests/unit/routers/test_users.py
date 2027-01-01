import re
from collections.abc import Callable
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.users import UserNotFound
from endless_moe.errors import NotAllowed
from endless_moe.lib.cursors import ItemKind, TimeCursor
from endless_moe.models import Comment, Post
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.bookmarks import BookmarkState
from endless_moe.services.invites import InviteTree
from endless_moe.services.mod_notes import ModNoteSummary
from endless_moe.services.posts import UserPage
from endless_moe.services.votes import VoteState
from tests.unit.builders import make_comment, make_post, make_user, make_viewer
from tests.unit.routers.pages import (
    HTMX,
    ORIGIN,
    comment_vote_form,
    page_header,
    page_part,
    post_vote_form,
)

CURSOR = TimeCursor.parse("1734567890123456")
PREV_CURSOR = TimeCursor.parse("1734571490123456")

DELETED_AT = datetime(2026, 11, 1, tzinfo=UTC)

MEMBER = make_viewer()
MODMAIL_HOLDER = make_viewer(Grant.MODMAIL)
ALL_HOLDER = make_viewer(Grant.ALL)
# same id as `make_user`'s default, so the pages in these tests are their own
THEMSELF = make_viewer(id=3, username="SomeOne")

ITEM_BUILDERS: dict[ItemKind, Callable[[], Post | Comment]] = {
    ItemKind.POST: make_post,
    ItemKind.COMMENT: make_comment,
}


@pytest.fixture
def post_service(post_service: MagicMock) -> MagicMock:
    post_service.user_page.return_value = (make_user(), UserPage([], None, {}))
    return post_service


@pytest.fixture
def invite_service(invite_service: MagicMock) -> MagicMock:
    invite_service.set_invites_available.return_value = make_user()
    invite_service.invite_target.return_value = make_user()
    invite_service.invitee_count.return_value = 3
    invite_service.invite_tree.return_value = InviteTree(make_user(), None, [])
    return invite_service


@pytest.fixture
def grant_service(grant_service: MagicMock) -> MagicMock:
    grant_service.set_grants.return_value = make_user()
    grant_service.site_grants.return_value = frozenset()
    return grant_service


def _entry(html: str) -> str:
    """Return the first comment entry in `html`."""
    return page_part(html, '<section class="comment-entry">', "</section>")


def _checkbox(html: str, grant: Grant) -> str:
    """Return the attributes after `value` on `grant`'s checkbox in `html`."""
    marker = f'name="grants" type="checkbox" value="{grant}"'
    return page_part(html, marker, ">").removeprefix(marker)


def test_user_page_logged_out_not_found(client: TestClient, post_service: MagicMock) -> None:
    response = client.get("/user/SomeOne")

    assert response.status_code == 404
    post_service.user_page.assert_not_awaited()


def test_user_page_member(
    client: TestClient,
    post_service: MagicMock,
    grant_service: MagicMock,
    invite_service: MagicMock,
    mod_note_service: MagicMock,
    ban_service: MagicMock,
    logged_in: Viewer,
) -> None:
    text = client.get("/user/SomeOne").text

    header_link = '<div class="site-header-context"><a href="/user/SomeOne">SomeOne</a></div>'
    assert header_link in page_header(text)
    assert "No posts or comments yet." in text
    assert '<time datetime="2026-10-15T01:02:00+00:00">2026-10-15</time>' in text
    assert '<a class="user-send-message" href="/messages/to/SomeOne">Send a message</a>' in text
    assert "Message as moderators" not in text
    assert "user-role" not in text
    for marker in ("admin-tools", 'name="invites_available"', 'name="grants"'):
        assert marker not in text
    for marker in ("user-mod-notes", "mod-note-badge", "/mod/notes", "Add mod note"):
        assert marker not in text
    for marker in ("user-bans", "ban-marker", "/mod/bans"):
        assert marker not in text
    for marker in ("invite-count", "invite-tree"):
        assert marker not in text
    grant_service.site_grants.assert_awaited_once_with(post_service.user_page.return_value[0])
    mod_note_service.summaries.assert_awaited_once_with(logged_in, {3})
    ban_service.markers.assert_awaited_once_with(logged_in, {3})
    invite_service.invitee_count.assert_not_awaited()


@pytest.mark.parametrize("viewer", [MEMBER, MODMAIL_HOLDER], ids=["member", "modmail-holder"])
def test_user_page_own(
    client: TestClient,
    post_service: MagicMock,
    log_in: Callable[[Viewer], Viewer],
    viewer: Viewer,
) -> None:
    log_in(viewer)
    own = make_user(id=viewer.id, username=viewer.username)
    post_service.user_page.return_value = (own, UserPage([], None, {}))

    text = client.get(f"/user/{viewer.username}").text

    assert "user-send-message" not in text
    assert "Message as moderators" not in text


def test_user_page_banned(
    client: TestClient, post_service: MagicMock, report_service: MagicMock, banned: Viewer
) -> None:
    post_service.user_page.return_value = (make_user(), UserPage([make_post()], None, {}))

    text = client.get("/user/SomeOne").text

    assert "ban-notice" in text
    assert "user-send-message" not in text
    assert 'class="report-control"' not in text
    report_service.form_reasons.assert_not_awaited()


def test_user_page_lists_posts(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post()
    post_service.user_page.return_value = (make_user(), UserPage([post], None, {}))

    response = client.get("/user/SomeOne?type=post")

    assert response.status_code == 200
    assert '<h1 class="heading-main heading-main-in-header">SomeOne</h1>' in response.text
    assert "<title>SomeOne - endless.moe</title>" in response.text
    assert f'href="{post.url_path}"' in response.text
    post_service.user_page.assert_awaited_once_with("SomeOne", ItemKind.POST, None, None, logged_in)


@pytest.mark.parametrize(
    "url", ["/user/SomeOne", "/user/SomeOne?type=post", f"/user/SomeOne?type=post&after={CURSOR}"]
)
def test_user_page_listing_actions(
    client: TestClient,
    post_service: MagicMock,
    report_service: MagicMock,
    logged_in: Viewer,
    url: str,
) -> None:
    post = make_post()
    post_service.user_page.return_value = (make_user(), UserPage([post], None, {}))

    text = client.get(url).text

    assert f'<a class="permalink" href="{post.url_path}">Link</a>' in text
    assert 'class="report-control"' in text
    # the Report form's route reads the page out of Referer
    assert 'name="back"' not in text
    assert "View post" not in text
    report_service.listing_reports.assert_awaited_once_with(logged_in, [post])


def test_user_page_item_state(
    client: TestClient,
    post_service: MagicMock,
    bookmark_service: MagicMock,
    ignore_service: MagicMock,
    vote_service: MagicMock,
    logged_in: Viewer,
) -> None:
    post = make_post(id=1, slug="abc123", comment_count=5)
    post_service.user_page.return_value = (make_user(), UserPage([post], None, {1: 2}))
    bookmark_service.state.return_value = BookmarkState(post_ids=frozenset({1}))
    ignore_service.ignored.return_value = frozenset({1})
    vote_service.state.return_value = VoteState(open_post_ids=frozenset({1}))

    text = client.get("/user/SomeOne").text

    assert 'action="/~anime/abc123/unbookmark"' in text
    assert 'action="/~anime/abc123/unignore"' in text
    assert post_vote_form(0, voted=False) in text
    new_label = '<span class="post-new-comments">(2 new)</span>'
    assert f'<a href="{post.url_path}#comments">5 comments {new_label}</a>' in text
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[post], comments=[])
    ignore_service.ignored.assert_awaited_once_with(logged_in, [post])
    vote_service.state.assert_awaited_once_with(logged_in, posts=[post], comments=[])


def test_user_page_removed_marker(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post = make_post(slug="abc123", removed_at=datetime(2026, 10, 20, tzinfo=UTC))
    post_service.user_page.return_value = (make_user(), UserPage([post], None, {}))

    text = client.get("/user/SomeOne").text

    assert '<span class="removed-label">Removed</span>' in text
    # a removed post's path has no title slug
    assert 'href="/~anime/abc123"' in text


def test_user_page_admin_deleted_for_author(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    # not even the author sees the content of an admin-deleted post
    older = make_post(slug="def456", title="Older post")
    deleted = make_post(
        slug="abc123",
        title="Houseki no Kuni",
        link="https://example.com/x",
        # only the author and holders see that an admin deleted it
        user_id=logged_in.id,
        removed_at=datetime(2026, 10, 19, tzinfo=UTC),
        deleted_at=datetime(2026, 10, 20, tzinfo=UTC),
        admin_deleted=True,
    )
    post_service.user_page.return_value = (make_user(), UserPage([deleted, older], None, {}))

    text = client.get("/user/SomeOne").text

    assert '<a href="/~anime/abc123">[deleted]</a>' in text
    assert '<span class="deleted-label">Deleted by an admin</span>' in text
    assert "Houseki" not in text
    assert "example.com" not in text
    assert 'class="post-author"' not in text.split("Older post")[0]
    assert "removed-label" not in text
    assert text.index("[deleted]") < text.index("Older post")


def test_user_page_admin_deleted_for_admin(
    client: TestClient, post_service: MagicMock, admin: Viewer
) -> None:
    post = make_post(
        slug="abc123",
        title="Houseki no Kuni",
        deleted_at=datetime(2026, 10, 20, tzinfo=UTC),
        admin_deleted=True,
    )
    post_service.user_page.return_value = (make_user(), UserPage([post], None, {}))

    text = client.get("/user/SomeOne").text

    assert '<a href="/~anime/abc123">Houseki no Kuni</a>' in text
    assert '<span class="deleted-label">Deleted by an admin</span>' in text
    assert '<a class="post-author" href="/user/SomeOne">SomeOne</a>' in text


def test_user_page_posts_empty(client: TestClient, logged_in: Viewer) -> None:
    text = client.get("/user/SomeOne?type=post").text

    assert '<nav class="tabs" aria-label="Item type">' in text
    assert '<a href="/user/SomeOne">All</a>' in text
    assert '<a href="/user/SomeOne?type=post" aria-current="page">Posts</a>' in text
    assert '<a href="/user/SomeOne?type=comment">Comments</a>' in text
    assert "No posts yet." in text


def test_user_page_comments_empty(client: TestClient, logged_in: Viewer) -> None:
    text = client.get("/user/SomeOne?type=comment").text

    assert "<p>No comments yet.</p>" in text
    assert "No posts yet." not in text


def test_user_page_comments_tab(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    vote_service: MagicMock,
    mod_note_service: MagicMock,
    report_service: MagicMock,
    logged_in: Viewer,
) -> None:
    post = make_post(slug="abc123", title="Houseki no Kuni")
    comment = make_comment(slug="cmt123", post=post, vote_count=3)
    post_service.user_page.return_value = (make_user(), UserPage([comment], None, {}))
    comment_service.comment_html.return_value = "<p>Great news</p>"
    bookmark_service.state.return_value = BookmarkState(comment_ids=frozenset({comment.id}))
    vote_service.state.return_value = VoteState(
        open_comment_ids=frozenset({5}), comment_ids=frozenset({5})
    )

    response = client.get("/user/SomeOne?type=comment")

    assert response.status_code == 200
    text = response.text
    assert '<a href="/user/SomeOne?type=post">Posts</a>' in text
    assert '<a href="/user/SomeOne?type=comment" aria-current="page">Comments</a>' in text
    entry = _entry(text)
    assert (
        '<p class="comment-entry-on">Comment on '
        '<a href="/~anime/abc123/houseki_no_kuni">'
        "Houseki no Kuni</a>"
        ' in <a href="/~anime">~anime</a></p>'
    ) in entry
    assert '<article id="comment-cmt123" class="comment" data-comment-depth="0"' in entry
    assert "<p>Great news</p>" in entry
    assert 'action="/~anime/abc123/comments/cmt123/unbookmark"' in entry
    assert comment_vote_form("Voted (3)", voted=True) in entry
    assert '<details class="report-control"' in entry
    assert "No comments yet." not in text
    assert 'rel="next"' not in text
    post_service.user_page.assert_awaited_once_with(
        "SomeOne", ItemKind.COMMENT, None, None, logged_in
    )
    comment_service.comment_html.assert_awaited_once_with(comment, logged_in)
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[], comments=[comment])
    vote_service.state.assert_awaited_once_with(logged_in, posts=[], comments=[comment])
    mod_note_service.summaries.assert_awaited_once_with(logged_in, {3})
    report_service.item_reports.assert_awaited_once_with(logged_in, post, [comment])
    report_service.listing_reports.assert_awaited_once_with(logged_in, [])


def test_user_page_all_tab(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    report_service: MagicMock,
    logged_in: Viewer,
) -> None:
    post = make_post()
    comment = make_comment()
    post_service.user_page.return_value = (
        make_user(),
        UserPage([comment, post], None, {post.id: 2}),
    )
    comment_service.comment_html.return_value = "<p>Great news</p>"

    response = client.get("/user/SomeOne")

    assert response.status_code == 200
    text = response.text
    assert '<a href="/user/SomeOne" aria-current="page">All</a>' in text
    assert '<a href="/user/SomeOne?type=post">Posts</a>' in text
    assert '<a href="/user/SomeOne?type=comment">Comments</a>' in text
    listing = text[text.index('<ol class="post-listing">') :]
    # in the order the service returned them
    assert listing.index('<section class="comment-entry">') < listing.index(
        f'href="{post.url_path}"'
    )
    assert "<p>Great news</p>" in listing
    assert f'<a href="{post.url_path}#comments">' in listing
    assert "No posts or comments yet." not in text
    post_service.user_page.assert_awaited_once_with("SomeOne", None, None, None, logged_in)
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[post], comments=[comment])
    report_service.listing_reports.assert_awaited_once_with(logged_in, [post])


def test_user_page_comments_banned_viewer(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    report_service: MagicMock,
    banned: Viewer,
) -> None:
    post_service.user_page.return_value = (make_user(), UserPage([make_comment()], None, {}))
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/user/SomeOne?type=comment").text)

    assert "<p>Great news</p>" in entry
    assert "report-control" not in entry
    report_service.form_reasons.assert_not_awaited()


@pytest.mark.parametrize(
    ("removed_at", "deleted_at", "placeholder"),
    [
        (datetime(2026, 10, 20, tzinfo=UTC), None, "[removed]"),
        (None, datetime(2026, 10, 20, tzinfo=UTC), "[deleted]"),
    ],
)
def test_user_page_comment_on_hidden_post(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    logged_in: Viewer,
    removed_at: datetime | None,
    deleted_at: datetime | None,
    placeholder: str,
) -> None:
    post = make_post(title="Houseki no Kuni", removed_at=removed_at, deleted_at=deleted_at)
    comment = make_comment(post=post)
    post_service.user_page.return_value = (make_user(), UserPage([comment], None, {}))
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/user/SomeOne?type=comment").text)

    assert f'Comment on {placeholder} in <a href="/~anime">~anime</a>' in entry
    assert "Houseki" not in entry
    # a hidden post doesn't hide the comment
    assert "<p>Great news</p>" in entry


def test_user_page_hidden_comment_for_holder(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    log_in: Callable[[Viewer], Viewer],
) -> None:
    log_in(make_viewer(Grant.COMMENT_REMOVE))
    comment = make_comment(removed_at=datetime(2026, 10, 20, tzinfo=UTC), removal_reason=None)
    post_service.user_page.return_value = (make_user(), UserPage([comment], None, {}))
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/user/SomeOne?type=comment").text)

    assert "<p>Great news</p>" in entry
    assert "Removed" in entry


@pytest.mark.parametrize(
    ("post_user_id", "gated"),
    # the post's gate applies unless the viewer wrote the post
    [(3, True), (7, False)],
)
def test_user_page_comment_gate(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    logged_in: Viewer,
    post_user_id: int,
    gated: bool,
) -> None:
    post = make_post(tags=["spoiler.frieren"], user_id=post_user_id)
    comment = make_comment(post=post)
    post_service.user_page.return_value = (make_user(), UserPage([comment], None, {}))
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/user/SomeOne?type=comment").text)

    assert ('<details class="concealed">' in entry) is gated
    assert "<p>Great news</p>" in entry


@pytest.mark.parametrize(
    "query",
    [
        "type=junk",
        "type=",
        "type=all",
        "after=abc123",
        "after=",
        "type=comment&after=1734567890123456-abc12",
        "before=abc123",
        "before=",
        "type=post&before=1734567890123456-abc12",
        "after=1734567890123456&before=1734567890123455",
    ],
)
def test_user_page_bad_query(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, query: str
) -> None:
    response = client.get(f"/user/SomeOne?{query}")

    assert response.status_code == 404
    post_service.user_page.assert_not_awaited()


@pytest.mark.parametrize(
    ("query", "kind", "after", "before"),
    [
        (f"after={CURSOR}", None, CURSOR, None),
        (f"type=post&after={CURSOR}", ItemKind.POST, CURSOR, None),
        (f"type=comment&after={CURSOR}", ItemKind.COMMENT, CURSOR, None),
        (f"before={CURSOR}", None, None, CURSOR),
        (f"type=post&before={CURSOR}", ItemKind.POST, None, CURSOR),
        (f"type=comment&before={CURSOR}", ItemKind.COMMENT, None, CURSOR),
    ],
)
def test_user_page_cursor(
    client: TestClient,
    post_service: MagicMock,
    logged_in: Viewer,
    query: str,
    kind: ItemKind | None,
    after: TimeCursor | None,
    before: TimeCursor | None,
) -> None:
    client.get(f"/user/SomeOne?{query}")

    post_service.user_page.assert_awaited_once_with("SomeOne", kind, after, before, logged_in)


@pytest.mark.parametrize(
    ("query", "item", "prev", "next_", "navs"),
    [
        ("", ItemKind.POST, None, None, []),
        (
            "",
            ItemKind.POST,
            None,
            CURSOR,
            [
                '<nav class="pagination">'
                '<a href="/user/SomeOne?after=1734567890123456" rel="next">Next</a></nav>'
            ],
        ),
        (
            "type=post",
            ItemKind.POST,
            None,
            CURSOR,
            [
                '<nav class="pagination"><a href="/user/SomeOne?type=post&amp;'
                'after=1734567890123456" rel="next">Next</a></nav>'
            ],
        ),
        (
            "type=comment",
            ItemKind.COMMENT,
            None,
            CURSOR,
            [
                '<nav class="pagination"><a href="/user/SomeOne?type=comment&amp;'
                'after=1734567890123456" rel="next">Next</a></nav>'
            ],
        ),
        (
            "",
            ItemKind.COMMENT,
            PREV_CURSOR,
            CURSOR,
            [
                '<nav class="pagination">'
                '<a href="/user/SomeOne?before=1734571490123456" rel="prev">Prev</a>'
                '<a href="/user/SomeOne?after=1734567890123456" rel="next">Next</a></nav>'
            ],
        ),
        (
            "type=comment",
            ItemKind.COMMENT,
            PREV_CURSOR,
            CURSOR,
            [
                '<nav class="pagination"><a href="/user/SomeOne?type=comment&amp;'
                'before=1734571490123456" rel="prev">Prev</a>'
                '<a href="/user/SomeOne?type=comment&amp;'
                'after=1734567890123456" rel="next">Next</a></nav>'
            ],
        ),
        (
            "type=post",
            ItemKind.POST,
            PREV_CURSOR,
            None,
            [
                '<nav class="pagination"><a href="/user/SomeOne?type=post&amp;'
                'before=1734571490123456" rel="prev">Prev</a></nav>'
            ],
        ),
    ],
    ids=[
        "single-page",
        "all-next",
        "posts-next",
        "comments-next",
        "all-both",
        "comments-both",
        "posts-prev",
    ],
)
def test_user_page_pagination(
    client: TestClient,
    post_service: MagicMock,
    logged_in: Viewer,
    query: str,
    item: ItemKind,
    prev: TimeCursor | None,
    next_: TimeCursor | None,
    navs: list[str],
) -> None:
    page = UserPage([ITEM_BUILDERS[item]()], next_, {}, prev)
    post_service.user_page.return_value = (make_user(), page)

    text = client.get(f"/user/SomeOne?{query}").text

    assert re.findall(r'<nav class="pagination".*?</nav>', text, re.DOTALL) == navs
    assert "listing-controls" not in text


def test_user_page_redirects_to_canonical_case(client: TestClient, logged_in: Viewer) -> None:
    response = client.get(f"/user/someone?after={CURSOR}")

    assert response.status_code == 301
    assert response.headers["location"] == "/user/SomeOne"


def test_user_page_not_found(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.user_page.side_effect = UserNotFound("nobody")

    response = client.get("/user/nobody")

    assert response.status_code == 404
    assert "404 Not Found" in response.text


@pytest.mark.parametrize(
    ("is_admin", "grants", "role"),
    [
        (False, {Grant.ALL}, "Moderator"),
        (False, {Grant.EDIT_TITLE}, "Trusted user"),
        (True, set(), "Admin"),
        (True, {Grant.ALL}, "Admin"),
    ],
)
def test_user_page_role(
    client: TestClient,
    post_service: MagicMock,
    grant_service: MagicMock,
    logged_in: Viewer,
    is_admin: bool,
    grants: set[Grant],
    role: str,
) -> None:
    post_service.user_page.return_value = (make_user(is_admin=is_admin), UserPage([], None, {}))
    grant_service.site_grants.return_value = frozenset(grants)

    text = client.get("/user/SomeOne").text

    assert f'<dd class="user-role"><a href="/moderators">{role}</a></dd>' in text


def test_user_page_modmail_link_for_holder(
    client: TestClient, log_in: Callable[[Viewer], Viewer]
) -> None:
    log_in(MODMAIL_HOLDER)

    text = client.get("/user/SomeOne").text

    link = '<a class="user-send-message" href="/mod/mail/to/SomeOne">Message as moderators</a>'
    assert link in text


def test_user_page_notes_for_holder(
    client: TestClient, log_in: Callable[[Viewer], Viewer], mod_note_service: MagicMock
) -> None:
    holder = log_in(make_viewer(Grant.USER_MOD_NOTES))
    mod_note_service.summaries.return_value = {
        3: ModNoteSummary(2, "spam_warning", "Spam warning", "links to spam", datetime.now(UTC))
    }

    response = client.get("/user/SomeOne")

    assert '<section class="user-mod-notes">' in response.text
    assert '<span id="mod-note-badge-user" class="mod-note-badge-slot">' in response.text
    assert 'class="mod-note-badge mod-note-spam_warning" href="/mod/notes/SomeOne"' in response.text
    assert "links to spam" in response.text
    assert '<span class="mod-note-badge-more">+1</span>' in response.text
    history_link = '<a class="mod-note-history-link" href="/mod/notes/SomeOne">Mod note history</a>'
    assert history_link in response.text
    assert '<details id="mod-note-control-user" class="mod-note-control">' in response.text
    assert 'hx-post="/mod/notes/SomeOne"' in response.text
    assert 'name="post"' not in response.text
    mod_note_service.summaries.assert_awaited_once_with(holder, {3})


def test_user_page_notes_on_own_page(
    client: TestClient, log_in: Callable[[Viewer], Viewer]
) -> None:
    log_in(make_viewer(Grant.USER_MOD_NOTES, id=3))

    response = client.get("/user/SomeOne")

    assert '<section class="user-mod-notes">' in response.text
    # without notes the slot is empty but still there as htmx's swap target
    assert '<span id="mod-note-badge-user" class="mod-note-badge-slot"></span>' in response.text


def test_user_page_bans_for_holder(
    client: TestClient, log_in: Callable[[Viewer], Viewer], ban_service: MagicMock
) -> None:
    holder = log_in(make_viewer(Grant.USER_BAN))
    ban_service.markers.return_value = {3}

    text = " ".join(client.get("/user/SomeOne").text.split())

    assert (
        '<section class="user-bans"> <h2>Bans</h2> <span class="ban-marker">banned</span>'
        ' <a class="ban-link" href="/mod/bans/SomeOne">Bans and ban form</a> </section>'
    ) in text
    ban_service.markers.assert_awaited_once_with(holder, {3})


def test_user_page_bans_not_banned(client: TestClient, log_in: Callable[[Viewer], Viewer]) -> None:
    log_in(make_viewer(Grant.USER_BAN))

    text = client.get("/user/SomeOne").text

    assert '<section class="user-bans">' in text
    assert "ban-marker" not in text


def test_user_page_no_bans_with_other_grants(
    client: TestClient, ban_service: MagicMock, log_in: Callable[[Viewer], Viewer]
) -> None:
    viewer = log_in(make_viewer(Grant.USER_MOD_NOTES, Grant.MODMAIL))

    text = client.get("/user/SomeOne").text

    for marker in ("user-bans", "ban-marker", "/mod/bans"):
        assert marker not in text
    ban_service.markers.assert_awaited_once_with(viewer, {3})


def test_user_page_admin(client: TestClient, admin: Viewer) -> None:
    text = client.get("/user/SomeOne").text

    assert 'class="admin-tools"' in text
    assert 'action="/user/SomeOne/invites"' in text
    assert '<label class="form-label" for="invites_available">Invites available</label>' in text
    assert 'value="2"' in text
    assert "aria-invalid" not in text
    # the inviter is only on the tree page
    assert "Invited by" not in text
    assert 'action="/user/SomeOne/grants"' in text
    assert '<legend class="form-label">Grants</legend>' in text
    labels = [
        'for="grant-all">Everything',
        'for="grant-post.edit_tags">Edit tags',
        'for="grant-post.edit_title">Edit title',
    ]
    positions = [text.index(label) for label in labels]
    assert positions == sorted(positions)
    for grant in Grant:
        assert _checkbox(text, grant) == ""
    assert "Saved." not in text


def test_user_page_admin_target(client: TestClient, post_service: MagicMock, admin: Viewer) -> None:
    post_service.user_page.return_value = (make_user(is_admin=True), UserPage([], None, {}))

    text = client.get("/user/SomeOne").text

    assert "Admin account" in text
    assert 'name="invites_available"' not in text
    assert 'name="grants"' not in text
    assert 'href="/user/SomeOne/invite-tree">Invited 3 accounts</a>' in text


@pytest.mark.parametrize(
    ("count", "label"),
    [(3, "Invited 3 accounts"), (1, "Invited 1 account"), (0, "Invited 0 accounts")],
)
def test_user_page_invite_count_for_admin(
    client: TestClient, invite_service: MagicMock, admin: Viewer, count: int, label: str
) -> None:
    invite_service.invitee_count.return_value = count

    text = client.get("/user/SomeOne").text

    invite_count = page_part(text, '<p class="invite-count">', "</p>")
    assert invite_count == (
        f'<p class="invite-count"><a href="/user/SomeOne/invite-tree">{label}</a>'
    )
    # outside the admin tools, so the htmx responses don't need it
    assert text.index('class="invite-count"') < text.index('id="admin-tools"')
    invite_service.invitee_count.assert_awaited_once()
    assert invite_service.invitee_count.await_args is not None
    actor, target = invite_service.invitee_count.await_args.args
    assert actor is admin
    assert target.id == 3


@pytest.mark.parametrize("viewer", [ALL_HOLDER, THEMSELF], ids=["all-holder", "themself"])
def test_user_page_no_invite_count_for_non_admin(
    client: TestClient,
    invite_service: MagicMock,
    log_in: Callable[[Viewer], Viewer],
    viewer: Viewer,
) -> None:
    log_in(viewer)

    text = client.get("/user/SomeOne").text

    assert "invite-count" not in text
    assert "invite-tree" not in text
    invite_service.invitee_count.assert_not_awaited()


@pytest.mark.parametrize(
    ("held", "everything", "edit_tags", "edit_title"),
    [
        ({Grant.EDIT_TAGS}, "", " checked", ""),
        ({Grant.ALL}, " checked", " checked disabled", " checked disabled"),
    ],
)
def test_grants_form_held(
    client: TestClient,
    grant_service: MagicMock,
    admin: Viewer,
    held: set[Grant],
    everything: str,
    edit_tags: str,
    edit_title: str,
) -> None:
    grant_service.site_grants.return_value = frozenset(held)

    text = client.get("/user/SomeOne").text

    assert _checkbox(text, Grant.ALL) == everything
    assert _checkbox(text, Grant.EDIT_TAGS) == edit_tags
    assert _checkbox(text, Grant.EDIT_TITLE) == edit_title


@pytest.mark.parametrize("value", [" 3 ", "0", "1000"])
def test_set_invites_redirects(
    client: TestClient, invite_service: MagicMock, admin: Viewer, value: str
) -> None:
    response = client.post("/user/someone/invites", data={"invites_available": value})

    assert response.status_code == 303
    assert response.headers["location"] == "/user/SomeOne"
    invite_service.set_invites_available.assert_awaited_once_with(
        actor=admin, username="someone", value=int(value), origin=ORIGIN
    )
    assert "Saved." not in client.get("/user/SomeOne").text


@pytest.mark.parametrize("headers", [{}, HTMX], ids=["plain", "htmx"])
def test_set_invites_logged_out_not_found(
    client: TestClient, invite_service: MagicMock, headers: dict[str, str]
) -> None:
    response = client.post(
        "/user/SomeOne/invites", data={"invites_available": "3"}, headers=headers
    )

    assert response.status_code == 404
    assert "hx-redirect" not in response.headers
    invite_service.set_invites_available.assert_not_awaited()


def test_set_invites_not_found(
    client: TestClient, invite_service: MagicMock, admin: Viewer
) -> None:
    invite_service.set_invites_available.side_effect = UserNotFound("nobody")

    response = client.post("/user/nobody/invites", data={"invites_available": "3"})

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("value", "headers"),
    [("3", {}), ("abc", {}), ("1001", {}), ("3", HTMX)],
    ids=["valid", "unparseable", "out-of-range", "htmx"],
)
def test_set_invites_not_admin_forbidden(
    client: TestClient,
    invite_service: MagicMock,
    logged_in: Viewer,
    value: str,
    headers: dict[str, str],
) -> None:
    response = client.post(
        "/user/SomeOne/invites", data={"invites_available": value}, headers=headers
    )

    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")
    assert "hx-redirect" not in response.headers
    invite_service.set_invites_available.assert_not_awaited()


def test_set_invites_admin_target_forbidden(
    client: TestClient, invite_service: MagicMock, admin: Viewer
) -> None:
    invite_service.set_invites_available.side_effect = NotAllowed()

    response = client.post("/user/SomeOne/invites", data={"invites_available": "3"})

    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")


@pytest.mark.parametrize(
    "value",
    [
        "",
        " abc ",
        "1.5",
        pytest.param("1" * 5000, id="past-int-digit-limit"),
        " -1 ",
        " 1001 ",
    ],
)
def test_set_invites_invalid_plain(
    client: TestClient,
    post_service: MagicMock,
    invite_service: MagicMock,
    mod_note_service: MagicMock,
    ban_service: MagicMock,
    admin: Viewer,
    value: str,
) -> None:
    post = make_post(title="Houseki no Kuni")
    post_service.user_page.return_value = (make_user(), UserPage([post], None, {}))

    response = client.post("/user/someone/invites", data={"invites_available": value})

    assert response.status_code == 422
    text = response.text
    assert "Enter a whole number from 0 to 1000." in text
    assert f'value="{value.strip()}"' in text
    assert 'aria-describedby="invites_available-error"' in text
    assert "Houseki no Kuni" in text
    assert 'href="/user/SomeOne/invite-tree">Invited 3 accounts</a>' in text
    invite_service.set_invites_available.assert_not_awaited()
    post_service.user_page.assert_awaited_once_with("someone", None, None, None, admin)
    mod_note_service.summaries.assert_awaited_once_with(admin, {3})
    ban_service.markers.assert_awaited_once_with(admin, {3})


@pytest.mark.parametrize("value", [" -1 ", "x"])
def test_set_invites_htmx_invalid_returns_section(
    client: TestClient,
    post_service: MagicMock,
    invite_service: MagicMock,
    grant_service: MagicMock,
    admin: Viewer,
    value: str,
) -> None:
    grant_service.site_grants.return_value = frozenset({Grant.EDIT_TAGS})

    response = client.post("/user/someone/invites", data={"invites_available": value}, headers=HTMX)

    assert response.status_code == 422
    text = response.text
    assert text.startswith('<section class="admin-tools" id="admin-tools"')
    assert "<html" not in text
    assert f'value="{value.strip()}"' in text
    assert "Enter a whole number from 0 to 1000." in text
    assert 'hx-post="/user/SomeOne/invites" hx-target="#admin-tools"' in text
    assert _checkbox(text, Grant.EDIT_TAGS) == " checked"
    assert "Saved." not in text
    assert "invite-count" not in text
    invite_service.invite_target.assert_awaited_once_with("someone")
    invite_service.set_invites_available.assert_not_awaited()
    invite_service.invitee_count.assert_not_awaited()
    grant_service.site_grants.assert_awaited_once_with(invite_service.invite_target.return_value)
    post_service.user_page.assert_not_awaited()


def test_set_invites_htmx_success_shows_saved(
    client: TestClient,
    post_service: MagicMock,
    invite_service: MagicMock,
    grant_service: MagicMock,
    admin: Viewer,
) -> None:
    target = make_user(invites_available=5)
    invite_service.set_invites_available.return_value = target
    grant_service.site_grants.return_value = frozenset({Grant.EDIT_TAGS})

    response = client.post("/user/someone/invites", data={"invites_available": "5"}, headers=HTMX)

    assert response.status_code == 200
    text = response.text
    assert text.startswith('<section class="admin-tools" id="admin-tools"')
    assert 'value="5"' in text
    assert '<span class="invites-saved" role="status">Saved.</span>' in text
    assert "grants-saved" not in text
    assert _checkbox(text, Grant.EDIT_TAGS) == " checked"
    assert "invite-count" not in text
    invite_service.set_invites_available.assert_awaited_once_with(
        actor=admin, username="someone", value=5, origin=ORIGIN
    )
    invite_service.invitee_count.assert_not_awaited()
    grant_service.site_grants.assert_awaited_once_with(target)
    post_service.user_page.assert_not_awaited()


def test_set_invites_htmx_unknown_user(
    client: TestClient, invite_service: MagicMock, admin: Viewer
) -> None:
    invite_service.invite_target.side_effect = UserNotFound("nobody")

    response = client.post("/user/nobody/invites", data={"invites_available": "x"}, headers=HTMX)

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("data", "grants"),
    [
        ({"grants": ["all", "post.edit_tags"]}, {Grant.ALL, Grant.EDIT_TAGS}),
        # browsers send nothing for unticked checkboxes
        ({}, set()),
    ],
    ids=["two-ticked", "none-ticked"],
)
def test_set_grants_redirects(
    client: TestClient,
    grant_service: MagicMock,
    admin: Viewer,
    data: dict[str, list[str]],
    grants: set[Grant],
) -> None:
    response = client.post("/user/someone/grants", data=data)

    assert response.status_code == 303
    assert response.headers["location"] == "/user/SomeOne"
    grant_service.set_grants.assert_awaited_once_with(
        actor=admin, username="someone", grants=grants, origin=ORIGIN
    )


def test_set_grants_logged_out_not_found(client: TestClient, grant_service: MagicMock) -> None:
    response = client.post("/user/SomeOne/grants", data={"grants": "all"})

    assert response.status_code == 404
    grant_service.set_grants.assert_not_awaited()


@pytest.mark.parametrize("value", ["all", "nonsense"])
def test_set_grants_not_admin_forbidden(
    client: TestClient, grant_service: MagicMock, logged_in: Viewer, value: str
) -> None:
    response = client.post("/user/SomeOne/grants", data={"grants": value})

    assert response.status_code == 403
    grant_service.set_grants.assert_not_awaited()


def test_set_grants_unknown_value(
    client: TestClient, grant_service: MagicMock, admin: Viewer
) -> None:
    response = client.post("/user/SomeOne/grants", data={"grants": ["all", "post.delete"]})

    assert response.status_code == 422
    grant_service.set_grants.assert_not_awaited()


def test_set_grants_not_found(client: TestClient, grant_service: MagicMock, admin: Viewer) -> None:
    grant_service.set_grants.side_effect = UserNotFound("nobody")

    assert client.post("/user/nobody/grants", data={"grants": "all"}).status_code == 404


def test_set_grants_admin_target_forbidden(
    client: TestClient, grant_service: MagicMock, admin: Viewer
) -> None:
    grant_service.set_grants.side_effect = NotAllowed()

    assert client.post("/user/SomeOne/grants", data={"grants": "all"}).status_code == 403


def test_set_grants_htmx_renders_saved_grants(
    client: TestClient,
    post_service: MagicMock,
    grant_service: MagicMock,
    invite_service: MagicMock,
    admin: Viewer,
) -> None:
    grant_service.site_grants.return_value = frozenset({Grant.ALL})

    response = client.post("/user/someone/grants", data={"grants": "all"}, headers=HTMX)

    assert response.status_code == 200
    assert response.text.startswith('<section class="admin-tools" id="admin-tools"')
    assert 'hx-post="/user/SomeOne/grants" hx-target="#admin-tools"' in response.text
    assert '<span class="grants-saved" role="status">Saved.</span>' in response.text
    assert "invites-saved" not in response.text
    assert "invite-count" not in response.text
    assert _checkbox(response.text, Grant.ALL) == " checked"
    assert _checkbox(response.text, Grant.EDIT_TAGS) == " checked disabled"
    grant_service.site_grants.assert_awaited_once_with(grant_service.set_grants.return_value)
    invite_service.invitee_count.assert_not_awaited()
    post_service.user_page.assert_not_awaited()


def _tree(*, deleted: bool = False) -> InviteTree:
    """Return SomeOne's invite tree. `deleted` deletes the inviter and the older invitee."""
    inviter = make_user(id=2, username="Inviter", slug="invtr")
    newer = make_user(id=4, username="Newer", slug="newer")
    older = make_user(id=5, username="Older", slug="older")
    if deleted:
        for user in (inviter, older):
            user.username = None
            user.deleted_at = DELETED_AT
    invitees = [
        (newer, datetime(2026, 11, 5, 9, 0, tzinfo=UTC)),
        (older, datetime(2026, 10, 1, tzinfo=UTC)),
    ]
    return InviteTree(make_user(), inviter, invitees)


def test_invite_tree_page(
    client: TestClient, invite_service: MagicMock, mod_note_service: MagicMock, admin: Viewer
) -> None:
    invite_service.invite_tree.return_value = _tree()

    response = client.get("/user/SomeOne/invite-tree")

    assert response.status_code == 200
    text = response.text
    assert '<a href="/user/SomeOne">SomeOne</a>' in page_header(text)
    assert '<h1 class="heading-main">Invite tree: SomeOne</h1>' in text
    assert '<a class="invite-tree-back" href="/user/SomeOne">Back to SomeOne</a>' in text
    assert '<dl class="invite-tree">' in text
    assert "<dt>Invited by</dt>" in text
    assert '<a href="/user/Inviter">Inviter</a>' in text
    assert "<dt>Invited</dt>" in text
    assert '<a href="/user/Newer">Newer</a>' in text
    assert '<time datetime="2026-11-05T09:00:00+00:00">2026-11-05</time>' in text
    assert '<a href="/user/Older">Older</a>' in text
    assert text.index("Newer") < text.index("Older")
    assert "[deleted user]" not in text
    invite_service.invite_tree.assert_awaited_once_with(admin, "SomeOne")
    mod_note_service.summaries.assert_awaited_once_with(admin, {2, 4, 5})


def test_invite_tree_page_admin_account(
    client: TestClient, invite_service: MagicMock, admin: Viewer
) -> None:
    invite_service.invite_tree.return_value = InviteTree(make_user(is_admin=True), None, [])

    response = client.get("/user/SomeOne/invite-tree")

    assert response.status_code == 200
    assert "Invite tree: SomeOne" in response.text


def test_invite_tree_page_empty(
    client: TestClient, mod_note_service: MagicMock, admin: Viewer
) -> None:
    text = client.get("/user/SomeOne/invite-tree").text

    assert "<dt>Invited by</dt>\n  <dd>None</dd>" in text
    assert "<dt>Invited</dt>\n  <dd>Nobody</dd>" in text
    assert "<ol" not in text.split('<dl class="invite-tree">')[1]
    mod_note_service.summaries.assert_awaited_once_with(admin, set())


def test_invite_tree_page_deleted_accounts(
    client: TestClient, invite_service: MagicMock, admin: Viewer
) -> None:
    invite_service.invite_tree.return_value = _tree(deleted=True)

    text = client.get("/user/SomeOne/invite-tree").text

    assert text.count("[deleted user]") == 2
    assert 'href="/user/None"' not in text
    assert '<a href="/user/Newer">Newer</a>' in text


def test_invite_tree_logged_out_not_found(client: TestClient, invite_service: MagicMock) -> None:
    response = client.get("/user/SomeOne/invite-tree")

    assert response.status_code == 404
    invite_service.invite_tree.assert_not_awaited()


@pytest.mark.parametrize(
    "viewer", [MEMBER, ALL_HOLDER, THEMSELF], ids=["member", "all-holder", "themself"]
)
def test_invite_tree_non_admin_forbidden(
    client: TestClient,
    invite_service: MagicMock,
    mod_note_service: MagicMock,
    log_in: Callable[[Viewer], Viewer],
    viewer: Viewer,
) -> None:
    log_in(viewer)
    invite_service.invite_tree.side_effect = NotAllowed

    response = client.get("/user/SomeOne/invite-tree")

    assert response.status_code == 403
    assert "Invited" not in response.text
    invite_service.invite_tree.assert_awaited_once_with(viewer, "SomeOne")
    mod_note_service.summaries.assert_not_awaited()


def test_invite_tree_unknown_not_found(
    client: TestClient, invite_service: MagicMock, admin: Viewer
) -> None:
    invite_service.invite_tree.side_effect = UserNotFound("nobody")

    assert client.get("/user/nobody/invite-tree").status_code == 404


def test_invite_tree_redirects_to_canonical_case(
    client: TestClient, mod_note_service: MagicMock, admin: Viewer
) -> None:
    response = client.get("/user/someone/invite-tree")

    assert response.status_code == 301
    assert response.headers["location"] == "/user/SomeOne/invite-tree"
    mod_note_service.summaries.assert_not_awaited()


def test_invite_tree_badges(
    client: TestClient, invite_service: MagicMock, mod_note_service: MagicMock, admin: Viewer
) -> None:
    invite_service.invite_tree.return_value = _tree(deleted=True)
    summary = ModNoteSummary(1, "ban", "Ban", None, datetime.now(UTC))
    mod_note_service.summaries.return_value = {2: summary, 4: summary, 5: summary}

    text = client.get("/user/SomeOne/invite-tree").text

    assert '<span id="mod-note-badge-tree-invtr" class="mod-note-badge-slot">' in text
    assert '<span id="mod-note-badge-tree-newer" class="mod-note-badge-slot">' in text
    assert '<span id="mod-note-badge-tree-older" class="mod-note-badge-slot">' in text
    # linked for the live account, a plain span for the deleted ones
    assert text.count('<a class="mod-note-badge mod-note-ban" href="/mod/notes/Newer"') == 1
    assert text.count('<span class="mod-note-badge mod-note-ban"') == 2
    assert "/mod/notes/None" not in text
    mod_note_service.summaries.assert_awaited_once_with(admin, {2, 4, 5})
