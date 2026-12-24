from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from unittest.mock import MagicMock, create_autospec

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.users import UserNotFound
from endless_moe.deps import (
    get_auth,
    get_ban_service,
    get_bookmark_service,
    get_comment_service,
    get_conversation_service,
    get_grant_service,
    get_group_service,
    get_ignore_service,
    get_invite_service,
    get_mod_note_service,
    get_modmail_service,
    get_notification_service,
    get_post_service,
    get_report_service,
)
from endless_moe.errors import NotAllowed
from endless_moe.lib.cursors import ItemKind, TimeCursor
from endless_moe.main import app
from endless_moe.models import Comment, Group, Post, User
from endless_moe.models.audit_event import Origin
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.auth import AuthService
from endless_moe.services.bookmarks import BookmarkState
from endless_moe.services.conversations import ConversationService
from endless_moe.services.grants import GrantService
from endless_moe.services.invites import InviteService, InviteTree
from endless_moe.services.mod_notes import ModNoteService, ModNoteSummary
from endless_moe.services.modmail import ModmailService
from endless_moe.services.posts import PostService, UserPage

CURSOR = TimeCursor.parse("1734567890123456")

# TestClient's request.client.host and default User-Agent
ORIGIN = Origin("testclient", "testclient")


def _profile_user(*, is_admin: bool = False) -> User:
    return User(
        id=3,
        username="SomeOne",
        created_at=datetime(2026, 10, 15, 1, 2, tzinfo=UTC),
        is_admin=is_admin,
        invites_available=2,
    )


def _post() -> Post:
    return Post(
        id=1,
        slug="abc123",
        title="Houseki no Kuni season 2 announced",
        tags=[],
        comment_count=0,
        created_at=datetime(2026, 10, 18, 12, 0, tzinfo=UTC),
        group=Group(id=1, path="anime"),
        user=_profile_user(),
    )


@pytest.fixture
def auth() -> MagicMock:
    mock: MagicMock = create_autospec(AuthService, instance=True)
    mock.current_user.return_value = None
    return mock


@pytest.fixture
def post_service() -> MagicMock:
    mock: MagicMock = create_autospec(PostService, instance=True)
    mock.user_page.return_value = (_profile_user(), UserPage([], None, {}))
    return mock


@pytest.fixture
def invite_service() -> MagicMock:
    mock: MagicMock = create_autospec(InviteService, instance=True)
    mock.set_invites_available.return_value = _profile_user()
    mock.invite_target.return_value = _profile_user()
    mock.invitee_count.return_value = 3
    mock.invite_tree.return_value = InviteTree(_profile_user(), None, [])
    return mock


@pytest.fixture
def grant_service() -> MagicMock:
    mock: MagicMock = create_autospec(GrantService, instance=True)
    mock.set_grants.return_value = _profile_user()
    mock.site_grants.return_value = frozenset()
    return mock


@pytest.fixture
def mod_note_service() -> MagicMock:
    mock: MagicMock = create_autospec(ModNoteService, instance=True)
    mock.summaries.return_value = {}
    return mock


@pytest.fixture
def conversation_service() -> MagicMock:
    mock: MagicMock = create_autospec(ConversationService, instance=True)
    # current_viewer renders the count in the header; the autospec default is a truthy mock
    mock.unread_count.return_value = 0
    return mock


@pytest.fixture
def modmail_service() -> MagicMock:
    mock: MagicMock = create_autospec(ModmailService, instance=True)
    # current_viewer renders the count in the header for holders
    mock.unread_count.return_value = 0
    return mock


@pytest.fixture
def client(
    auth: MagicMock,
    post_service: MagicMock,
    invite_service: MagicMock,
    grant_service: MagicMock,
    mod_note_service: MagicMock,
    ban_service: MagicMock,
    conversation_service: MagicMock,
    modmail_service: MagicMock,
    notification_service: MagicMock,
    report_service: MagicMock,
    bookmark_service: MagicMock,
    ignore_service: MagicMock,
    comment_service: MagicMock,
    group_service: MagicMock,
) -> Iterator[TestClient]:
    app.dependency_overrides[get_auth] = lambda: auth
    app.dependency_overrides[get_group_service] = lambda: group_service
    app.dependency_overrides[get_notification_service] = lambda: notification_service
    app.dependency_overrides[get_modmail_service] = lambda: modmail_service
    app.dependency_overrides[get_report_service] = lambda: report_service
    app.dependency_overrides[get_conversation_service] = lambda: conversation_service
    app.dependency_overrides[get_post_service] = lambda: post_service
    app.dependency_overrides[get_invite_service] = lambda: invite_service
    app.dependency_overrides[get_grant_service] = lambda: grant_service
    app.dependency_overrides[get_mod_note_service] = lambda: mod_note_service
    app.dependency_overrides[get_ban_service] = lambda: ban_service
    app.dependency_overrides[get_bookmark_service] = lambda: bookmark_service
    app.dependency_overrides[get_ignore_service] = lambda: ignore_service
    app.dependency_overrides[get_comment_service] = lambda: comment_service
    yield TestClient(app, follow_redirects=False)
    app.dependency_overrides.clear()


@pytest.fixture
def logged_in(client: TestClient, auth: MagicMock) -> Viewer:
    user = Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


@pytest.fixture
def admin(client: TestClient, auth: MagicMock) -> Viewer:
    user = Viewer(id=7, username="MyUser", is_admin=True, grants=frozenset(), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def test_user_page_logged_out_not_found(client: TestClient, post_service: MagicMock) -> None:
    response = client.get("/user/SomeOne")

    assert response.status_code == 404
    post_service.user_page.assert_not_awaited()


def test_user_page_lists_posts(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post = _post()
    post_service.user_page.return_value = (_profile_user(), UserPage([post], None, {}))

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
    post = _post()
    post_service.user_page.return_value = (_profile_user(), UserPage([post], None, {}))

    text = client.get(url).text

    assert f'<a class="permalink" href="{post.url_path}">Link</a>' in text
    assert 'class="report-control"' in text
    # the Report form's route reads the page out of Referer
    assert 'name="back"' not in text
    assert "View post" not in text
    report_service.listing_reports.assert_awaited_once_with(logged_in, [post])


def test_user_page_bookmark_state(
    client: TestClient,
    post_service: MagicMock,
    bookmark_service: MagicMock,
    logged_in: Viewer,
) -> None:
    post = _post()
    post_service.user_page.return_value = (_profile_user(), UserPage([post], None, {}))
    bookmark_service.state.return_value = BookmarkState(post_ids=frozenset({post.id}))

    text = client.get("/user/SomeOne").text

    assert 'action="/~anime/abc123/unbookmark"' in text
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[post], comments=[])


def test_user_page_ignore_state(
    client: TestClient,
    post_service: MagicMock,
    ignore_service: MagicMock,
    logged_in: Viewer,
) -> None:
    post = _post()
    post_service.user_page.return_value = (_profile_user(), UserPage([post], None, {}))
    ignore_service.ignored.return_value = frozenset({post.id})

    text = client.get("/user/SomeOne").text

    assert 'action="/~anime/abc123/unignore"' in text
    ignore_service.ignored.assert_awaited_once_with(logged_in, [post])


def test_user_page_banned_no_report(
    client: TestClient, post_service: MagicMock, report_service: MagicMock, banned: Viewer
) -> None:
    post_service.user_page.return_value = (_profile_user(), UserPage([_post()], None, {}))

    text = client.get("/user/SomeOne").text

    assert 'class="report-control"' not in text
    report_service.form_reasons.assert_not_awaited()


def test_user_page_new_comment_count(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post = _post()
    post.comment_count = 5
    post_service.user_page.return_value = (_profile_user(), UserPage([post], None, {post.id: 2}))

    text = client.get("/user/SomeOne").text

    new_label = '<span class="post-new-comments">(2 new)</span>'
    assert f'<a href="{post.url_path}#comments">5 comments {new_label}</a>' in text


def test_user_page_has_no_sort_links(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.user_page.return_value = (_profile_user(), UserPage([_post()], CURSOR, {}))

    text = client.get("/user/SomeOne?type=post").text

    assert "listing-controls" not in text
    assert 'href="/user/SomeOne?type=post&amp;after=1734567890123456" rel="next"' in text


def test_user_page_removed_marker(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post = _post()
    post.removed_at = datetime(2026, 10, 20, tzinfo=UTC)
    post_service.user_page.return_value = (_profile_user(), UserPage([post], None, {}))

    text = client.get("/user/SomeOne").text

    assert '<span class="removed-label">Removed</span>' in text
    # a removed post's path has no title slug
    assert 'href="/~anime/abc123"' in text


def _admin_deleted(post: Post) -> Post:
    post.deleted_at = datetime(2026, 10, 20, tzinfo=UTC)
    post.admin_deleted = True
    return post


def test_user_page_admin_deleted_for_author(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    # the listing serves the post as the post page does: no title or author
    older = _post()
    older.slug = "def456"
    older.title = "Older post"
    deleted = _admin_deleted(_post())
    # the viewer wrote it: the admin deletion is named only to the author and holders
    deleted.user_id = logged_in.id
    deleted.link = "https://example.com/x"
    deleted.removed_at = datetime(2026, 10, 19, tzinfo=UTC)
    post_service.user_page.return_value = (_profile_user(), UserPage([deleted, older], None, {}))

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
    post = _admin_deleted(_post())
    post_service.user_page.return_value = (_profile_user(), UserPage([post], None, {}))

    text = client.get("/user/SomeOne").text

    assert '<a href="/~anime/abc123">Houseki no Kuni season 2 announced</a>' in text
    assert '<span class="deleted-label">Deleted by an admin</span>' in text
    assert '<a class="post-author" href="/user/SomeOne">SomeOne</a>' in text


def test_user_page_empty(client: TestClient, logged_in: Viewer) -> None:
    assert "No posts yet." in client.get("/user/SomeOne?type=post").text


def test_user_page_all_empty(client: TestClient, logged_in: Viewer) -> None:
    assert "No posts or comments yet." in client.get("/user/SomeOne").text


def test_user_page_tabs(client: TestClient, logged_in: Viewer) -> None:
    text = client.get("/user/SomeOne?type=post").text

    assert '<nav class="tabs" aria-label="Item type">' in text
    assert '<a href="/user/SomeOne">All</a>' in text
    assert '<a href="/user/SomeOne?type=post" aria-current="page">Posts</a>' in text
    assert '<a href="/user/SomeOne?type=comment">Comments</a>' in text


def _comment(post: Post | None = None, **values: object) -> Comment:
    fields: dict[str, object] = {
        "id": 5,
        "slug": "cmt123",
        "post_id": 1,
        "user_id": 3,
        "depth": 0,
        "text": "Great news",
        "tags": [],
        "created_at": datetime(2026, 10, 19, 12, 0, tzinfo=UTC),
        "post": post or _post(),
        "user": _profile_user(),
        "removed_by": None,
    }
    return Comment(**(fields | values))


def _entry(text: str) -> str:
    entry = text[text.index('<section class="comment-entry">') :]
    return entry[: entry.index("</section>")]


def test_user_page_comments_tab(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    mod_note_service: MagicMock,
    report_service: MagicMock,
    logged_in: Viewer,
) -> None:
    comment = _comment()
    post_service.user_page.return_value = (_profile_user(), UserPage([comment], None, {}))
    comment_service.comment_html.return_value = "<p>Great news</p>"
    bookmark_service.state.return_value = BookmarkState(comment_ids=frozenset({comment.id}))

    response = client.get("/user/SomeOne?type=comment")

    assert response.status_code == 200
    text = response.text
    assert '<a href="/user/SomeOne?type=post">Posts</a>' in text
    assert '<a href="/user/SomeOne?type=comment" aria-current="page">Comments</a>' in text
    entry = _entry(text)
    assert (
        '<p class="comment-entry-on">Comment on '
        '<a href="/~anime/abc123/houseki_no_kuni_season_2_announced">'
        "Houseki no Kuni season 2 announced</a>"
        ' in <a href="/~anime">~anime</a></p>'
    ) in entry
    assert '<article id="comment-cmt123" class="comment" data-comment-depth="0"' in entry
    assert "<p>Great news</p>" in entry
    assert 'action="/~anime/abc123/comments/cmt123/unbookmark"' in entry
    assert '<details class="report-control"' in entry
    assert "No comments yet." not in text
    assert 'rel="next"' not in text
    post_service.user_page.assert_awaited_once_with(
        "SomeOne", ItemKind.COMMENT, None, None, logged_in
    )
    comment_service.comment_html.assert_awaited_once_with(comment, logged_in)
    bookmark_service.state.assert_awaited_once_with(logged_in, posts=[], comments=[comment])
    mod_note_service.summaries.assert_awaited_once_with(logged_in, {3})
    report_service.item_reports.assert_awaited_once_with(logged_in, comment.post, [comment])
    report_service.listing_reports.assert_awaited_once_with(logged_in, [])


def test_user_page_all_tab(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    bookmark_service: MagicMock,
    report_service: MagicMock,
    logged_in: Viewer,
) -> None:
    post = _post()
    comment = _comment()
    post_service.user_page.return_value = (
        _profile_user(),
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
    # interleaved in the service's order: the comment entry, then the post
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
    post_service.user_page.return_value = (_profile_user(), UserPage([_comment()], None, {}))
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/user/SomeOne?type=comment").text)

    assert "<p>Great news</p>" in entry
    assert "report-control" not in entry
    report_service.form_reasons.assert_not_awaited()


@pytest.mark.parametrize(
    ("values", "placeholder"),
    [
        ({"removed_at": datetime(2026, 10, 20, tzinfo=UTC)}, "[removed]"),
        ({"deleted_at": datetime(2026, 10, 20, tzinfo=UTC)}, "[deleted]"),
    ],
)
def test_user_page_comment_on_hidden_post(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    logged_in: Viewer,
    values: dict[str, object],
    placeholder: str,
) -> None:
    post = _post()
    for name, value in values.items():
        setattr(post, name, value)
    post_service.user_page.return_value = (_profile_user(), UserPage([_comment(post)], None, {}))
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/user/SomeOne?type=comment").text)

    assert f'Comment on {placeholder} in <a href="/~anime">~anime</a>' in entry
    assert "Houseki" not in entry
    # judged apart from its post: the comment is listed
    assert "<p>Great news</p>" in entry


def test_user_page_hidden_comment_for_holder(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, auth: MagicMock
) -> None:
    holder = Viewer(
        id=8, username="Mod", is_admin=False, grants=frozenset({Grant.COMMENT_REMOVE}), ban=None
    )
    client.cookies.set("session", "token")
    auth.current_user.return_value = holder
    comment = _comment(removed_at=datetime(2026, 10, 20, tzinfo=UTC), removal_reason=None)
    post_service.user_page.return_value = (_profile_user(), UserPage([comment], None, {}))
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/user/SomeOne?type=comment").text)

    # labeled as in the comment tree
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
    post = _post()
    post.tags = ["spoiler.frieren"]
    post.user_id = post_user_id
    post_service.user_page.return_value = (_profile_user(), UserPage([_comment(post)], None, {}))
    comment_service.comment_html.return_value = "<p>Great news</p>"

    entry = _entry(client.get("/user/SomeOne?type=comment").text)

    assert ('<details class="concealed">' in entry) is gated
    assert "<p>Great news</p>" in entry


def test_user_page_comments_empty(client: TestClient, logged_in: Viewer) -> None:
    text = client.get("/user/SomeOne?type=comment").text

    assert "<p>No comments yet.</p>" in text
    assert "No posts yet." not in text


def test_user_page_comments_next_link(
    client: TestClient, post_service: MagicMock, comment_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.user_page.return_value = (_profile_user(), UserPage([_comment()], CURSOR, {}))

    text = client.get("/user/SomeOne?type=comment").text

    assert (
        '<a href="/user/SomeOne?type=comment&amp;after=1734567890123456" rel="next">Next</a>'
        in text
    )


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


def test_user_page_send_message_link(client: TestClient, logged_in: Viewer) -> None:
    text = client.get("/user/SomeOne").text

    assert '<a class="user-send-message" href="/messages/to/SomeOne">Send a message</a>' in text


def test_user_page_banned_no_send_message_link(client: TestClient, banned: Viewer) -> None:
    text = client.get("/user/SomeOne").text

    assert "user-send-message" not in text
    assert "ban-notice" in text


def test_user_page_own_no_send_message_link(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    own = User(id=7, username="MyUser", created_at=datetime(2026, 10, 15, tzinfo=UTC))
    post_service.user_page.return_value = (own, UserPage([], None, {}))

    assert "user-send-message" not in client.get("/user/MyUser").text


def _log_in_holder(client: TestClient, auth: MagicMock) -> Viewer:
    user = Viewer(
        id=7, username="MyUser", is_admin=False, grants=frozenset({Grant.MODMAIL}), ban=None
    )
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


MODMAIL_LINK = '<a class="user-send-message" href="/mod/mail/to/SomeOne">Message as moderators</a>'


def test_user_page_modmail_link_for_holder(client: TestClient, auth: MagicMock) -> None:
    _log_in_holder(client, auth)

    assert MODMAIL_LINK in client.get("/user/SomeOne").text


def test_user_page_modmail_link_absent_on_own_page(
    client: TestClient, auth: MagicMock, post_service: MagicMock
) -> None:
    viewer = _log_in_holder(client, auth)
    own = User(
        id=viewer.id, username=viewer.username, created_at=datetime(2026, 10, 15, tzinfo=UTC)
    )
    post_service.user_page.return_value = (own, UserPage([], None, {}))

    assert "Message as moderators" not in client.get("/user/MyUser").text


def test_user_page_modmail_link_absent_for_member(client: TestClient, logged_in: Viewer) -> None:
    assert "Message as moderators" not in client.get("/user/SomeOne").text


def test_user_page_sidebar_join_date(client: TestClient, logged_in: Viewer) -> None:
    text = client.get("/user/SomeOne").text

    assert '<time datetime="2026-10-15T01:02:00+00:00">2026-10-15</time>' in text


@pytest.mark.parametrize(
    ("query", "kind"),
    [
        (f"after={CURSOR}", None),
        (f"type=post&after={CURSOR}", ItemKind.POST),
        (f"type=comment&after={CURSOR}", ItemKind.COMMENT),
    ],
)
def test_user_page_after(
    client: TestClient,
    post_service: MagicMock,
    logged_in: Viewer,
    query: str,
    kind: ItemKind | None,
) -> None:
    client.get(f"/user/SomeOne?{query}")

    post_service.user_page.assert_awaited_once_with("SomeOne", kind, CURSOR, None, logged_in)


def test_user_page_next_link(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.user_page.return_value = (_profile_user(), UserPage([_post()], CURSOR, {}))

    text = client.get("/user/SomeOne?type=post").text

    assert (
        '<nav class="pagination"><a href="/user/SomeOne?type=post&amp;after=1734567890123456"'
        ' rel="next">Next</a></nav>'
    ) in text


def test_user_page_all_next_link(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.user_page.return_value = (_profile_user(), UserPage([_post()], CURSOR, {}))

    text = client.get("/user/SomeOne").text

    assert (
        '<nav class="pagination"><a href="/user/SomeOne?after=1734567890123456"'
        ' rel="next">Next</a></nav>'
    ) in text


@pytest.mark.parametrize(
    ("query", "kind"),
    [
        (f"before={CURSOR}", None),
        (f"type=post&before={CURSOR}", ItemKind.POST),
        (f"type=comment&before={CURSOR}", ItemKind.COMMENT),
    ],
)
def test_user_page_before(
    client: TestClient,
    post_service: MagicMock,
    logged_in: Viewer,
    query: str,
    kind: ItemKind | None,
) -> None:
    client.get(f"/user/SomeOne?{query}")

    post_service.user_page.assert_awaited_once_with("SomeOne", kind, None, CURSOR, logged_in)


@pytest.mark.parametrize(("query", "tab_query"), [("", ""), ("type=comment", "type=comment&amp;")])
def test_user_page_prev_link(
    client: TestClient,
    post_service: MagicMock,
    comment_service: MagicMock,
    logged_in: Viewer,
    query: str,
    tab_query: str,
) -> None:
    prev = TimeCursor.parse("1734571490123456")
    post_service.user_page.return_value = (
        _profile_user(),
        UserPage([_comment()], CURSOR, {}, prev),
    )

    text = client.get(f"/user/SomeOne?{query}").text

    assert (
        f'<nav class="pagination"><a href="/user/SomeOne?{tab_query}before={prev}" rel="prev">'
        f'Prev</a><a href="/user/SomeOne?{tab_query}after={CURSOR}" rel="next">Next</a></nav>'
    ) in text


def test_user_page_prev_without_next(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.user_page.return_value = (
        _profile_user(),
        UserPage([_post()], None, {}, CURSOR),
    )

    text = client.get("/user/SomeOne?type=post").text

    assert (
        '<nav class="pagination"><a href="/user/SomeOne?type=post&amp;before=1734567890123456"'
        ' rel="prev">Prev</a></nav>'
    ) in text
    assert 'rel="next"' not in text


def test_user_page_first_page_without_pagination(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.user_page.return_value = (_profile_user(), UserPage([_post()], None, {}))

    assert 'class="pagination"' not in client.get("/user/SomeOne").text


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


def test_admin_sidebar_shown_to_admin(client: TestClient, admin: Viewer) -> None:
    text = client.get("/user/SomeOne").text

    assert 'class="admin-tools"' in text
    assert 'action="/user/SomeOne/invites"' in text
    assert '<label class="form-label" for="invites_available">Invites available</label>' in text
    assert 'value="2"' in text
    assert "aria-invalid" not in text


def test_admin_sidebar_hidden_from_member(client: TestClient, logged_in: Viewer) -> None:
    text = client.get("/user/SomeOne").text

    assert "admin-tools" not in text
    assert 'name="invites_available"' not in text


def test_admin_sidebar_for_admin_target(
    client: TestClient, post_service: MagicMock, admin: Viewer
) -> None:
    post_service.user_page.return_value = (_profile_user(is_admin=True), UserPage([], None, {}))

    text = client.get("/user/SomeOne").text

    assert "Admin account" in text
    assert 'name="invites_available"' not in text


def test_sidebar_never_shows_inviter(client: TestClient, admin: Viewer) -> None:
    text = client.get("/user/SomeOne").text

    # the inviter and invitees are on the tree page alone
    assert "Invited by" not in text


def test_set_invites_redirects(
    client: TestClient, invite_service: MagicMock, admin: Viewer
) -> None:
    response = client.post("/user/someone/invites", data={"invites_available": " 3 "})

    assert response.status_code == 303
    assert response.headers["location"] == "/user/SomeOne"
    invite_service.set_invites_available.assert_awaited_once_with(
        actor=admin, username="someone", value=3, origin=ORIGIN
    )


def test_set_invites_logged_out_not_found(client: TestClient, invite_service: MagicMock) -> None:
    response = client.post("/user/SomeOne/invites", data={"invites_available": "3"})

    assert response.status_code == 404
    invite_service.set_invites_available.assert_not_awaited()


def test_set_invites_not_found(
    client: TestClient, invite_service: MagicMock, admin: Viewer
) -> None:
    invite_service.set_invites_available.side_effect = UserNotFound("nobody")

    response = client.post("/user/nobody/invites", data={"invites_available": "3"})

    assert response.status_code == 404


@pytest.mark.parametrize("value", ["3", "abc", "1001"])
def test_set_invites_not_admin_forbidden(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer, value: str
) -> None:
    response = client.post("/user/SomeOne/invites", data={"invites_available": value})

    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")
    invite_service.set_invites_available.assert_not_awaited()


def test_set_invites_admin_target_forbidden(
    client: TestClient, invite_service: MagicMock, admin: Viewer
) -> None:
    invite_service.set_invites_available.side_effect = NotAllowed()

    response = client.post("/user/SomeOne/invites", data={"invites_available": "3"})

    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")


@pytest.mark.parametrize("value", ["0", "1000"])
def test_set_invites_bounds_accepted(
    client: TestClient, invite_service: MagicMock, admin: Viewer, value: str
) -> None:
    response = client.post("/user/someone/invites", data={"invites_available": value})

    assert response.status_code == 303
    invite_service.set_invites_available.assert_awaited_once_with(
        actor=admin, username="someone", value=int(value), origin=ORIGIN
    )


@pytest.mark.parametrize("value", ["-1", "1001"])
def test_set_invites_out_of_range_rerenders(
    client: TestClient,
    post_service: MagicMock,
    invite_service: MagicMock,
    admin: Viewer,
    value: str,
) -> None:
    post_service.user_page.return_value = (_profile_user(), UserPage([_post()], None, {}))

    response = client.post("/user/someone/invites", data={"invites_available": f" {value} "})

    assert response.status_code == 422
    assert "Enter a whole number from 0 to 1000." in response.text
    assert f'value="{value}"' in response.text
    assert 'aria-describedby="invites_available-error"' in response.text
    assert "Houseki no Kuni season 2 announced" in response.text
    invite_service.set_invites_available.assert_not_awaited()
    post_service.user_page.assert_awaited_once_with("someone", None, None, None, admin)


@pytest.mark.parametrize(
    "value", ["", " abc ", "1.5", pytest.param("1" * 5000, id="past-int-digit-limit")]
)
def test_set_invites_unparseable_rerenders(
    client: TestClient,
    post_service: MagicMock,
    invite_service: MagicMock,
    admin: Viewer,
    value: str,
) -> None:
    response = client.post("/user/someone/invites", data={"invites_available": value})

    assert response.status_code == 422
    assert "Enter a whole number from 0 to 1000." in response.text
    assert f'value="{value.strip()}"' in response.text
    invite_service.set_invites_available.assert_not_awaited()
    post_service.user_page.assert_awaited_once_with("someone", None, None, None, admin)


HTMX = {"HX-Request": "true"}


def test_set_invites_htmx_invalid_returns_section(
    client: TestClient, post_service: MagicMock, invite_service: MagicMock, admin: Viewer
) -> None:
    response = client.post(
        "/user/someone/invites", data={"invites_available": " -1 "}, headers=HTMX
    )

    assert response.status_code == 422
    assert response.text.startswith('<section class="admin-tools" id="admin-tools"')
    assert "<html" not in response.text
    assert 'value="-1"' in response.text
    assert "Enter a whole number from 0 to 1000." in response.text
    assert 'hx-post="/user/SomeOne/invites" hx-target="#admin-tools"' in response.text
    assert "Saved." not in response.text
    invite_service.invite_target.assert_awaited_once_with("someone")
    invite_service.set_invites_available.assert_not_awaited()
    post_service.user_page.assert_not_awaited()


def test_set_invites_htmx_success_shows_saved(
    client: TestClient, post_service: MagicMock, invite_service: MagicMock, admin: Viewer
) -> None:
    target = _profile_user()
    target.invites_available = 5
    invite_service.set_invites_available.return_value = target

    response = client.post("/user/someone/invites", data={"invites_available": "5"}, headers=HTMX)

    assert response.status_code == 200
    assert response.text.startswith('<section class="admin-tools" id="admin-tools"')
    assert 'value="5"' in response.text
    assert '<span class="invites-saved" role="status">Saved.</span>' in response.text
    invite_service.set_invites_available.assert_awaited_once_with(
        actor=admin, username="someone", value=5, origin=ORIGIN
    )
    post_service.user_page.assert_not_awaited()


def test_set_invites_htmx_unknown_user(
    client: TestClient, invite_service: MagicMock, admin: Viewer
) -> None:
    invite_service.invite_target.side_effect = UserNotFound("nobody")

    response = client.post("/user/nobody/invites", data={"invites_available": "x"}, headers=HTMX)

    assert response.status_code == 404


def test_set_invites_plain_has_no_saved_note(
    client: TestClient, invite_service: MagicMock, admin: Viewer
) -> None:
    response = client.post("/user/someone/invites", data={"invites_available": "5"})

    assert response.status_code == 303
    assert "Saved." not in client.get("/user/SomeOne").text


def test_set_invites_htmx_not_admin_forbidden(
    client: TestClient, invite_service: MagicMock, logged_in: Viewer
) -> None:
    response = client.post("/user/SomeOne/invites", data={"invites_available": "3"}, headers=HTMX)

    assert response.status_code == 403
    assert "hx-redirect" not in response.headers


def test_set_invites_htmx_logged_out_not_found(
    client: TestClient, invite_service: MagicMock
) -> None:
    response = client.post("/user/SomeOne/invites", data={"invites_available": "3"}, headers=HTMX)

    assert response.status_code == 404
    assert "hx-redirect" not in response.headers


def _checkbox(text: str, grant: Grant) -> str:
    """Return the attributes after `value` on `grant`'s checkbox in `text`."""
    marker = f'name="grants" type="checkbox" value="{grant}"'
    start = text.index(marker) + len(marker)
    return text[start : text.index(">", start)]


@pytest.mark.parametrize(
    ("grants", "role"),
    [((Grant.ALL,), "Moderator"), ((Grant.EDIT_TITLE,), "Trusted user")],
)
def test_user_page_role(
    client: TestClient,
    grant_service: MagicMock,
    logged_in: Viewer,
    grants: tuple[Grant, ...],
    role: str,
) -> None:
    grant_service.site_grants.return_value = frozenset(grants)

    assert (
        f'<dd class="user-role"><a href="/moderators">{role}</a></dd>'
        in client.get("/user/SomeOne").text
    )


def test_user_page_no_role(client: TestClient, logged_in: Viewer) -> None:
    assert "user-role" not in client.get("/user/SomeOne").text


@pytest.mark.parametrize("grants", [(), (Grant.ALL,)])
def test_user_page_admin_role(
    client: TestClient,
    post_service: MagicMock,
    grant_service: MagicMock,
    logged_in: Viewer,
    grants: tuple[Grant, ...],
) -> None:
    post_service.user_page.return_value = (_profile_user(is_admin=True), UserPage([], None, {}))
    grant_service.site_grants.return_value = frozenset(grants)

    assert (
        '<dd class="user-role"><a href="/moderators">Admin</a></dd>'
        in client.get("/user/SomeOne").text
    )


def test_grants_form_shown_to_admin(client: TestClient, admin: Viewer) -> None:
    text = client.get("/user/SomeOne").text

    assert 'action="/user/SomeOne/grants"' in text
    assert '<legend class="form-label">Grants</legend>' in text
    labels = ['for="grant-all">Everything', 'for="grant-post.edit_tags">Edit tags']
    labels.append('for="grant-post.edit_title">Edit title')
    positions = [text.index(label) for label in labels]
    assert positions == sorted(positions)
    for grant in Grant:
        assert _checkbox(text, grant) == ""
    assert "Saved." not in text


def test_grants_form_hidden_from_member(client: TestClient, logged_in: Viewer) -> None:
    assert 'name="grants"' not in client.get("/user/SomeOne").text


def test_grants_form_for_admin_target(
    client: TestClient, post_service: MagicMock, admin: Viewer
) -> None:
    post_service.user_page.return_value = (_profile_user(is_admin=True), UserPage([], None, {}))

    assert 'name="grants"' not in client.get("/user/SomeOne").text


def test_grants_form_one_held(client: TestClient, grant_service: MagicMock, admin: Viewer) -> None:
    grant_service.site_grants.return_value = frozenset({Grant.EDIT_TAGS})

    text = client.get("/user/SomeOne").text

    assert _checkbox(text, Grant.ALL) == ""
    assert _checkbox(text, Grant.EDIT_TAGS) == " checked"
    assert _checkbox(text, Grant.EDIT_TITLE) == ""


def test_grants_form_everything_held(
    client: TestClient, grant_service: MagicMock, admin: Viewer
) -> None:
    grant_service.site_grants.return_value = frozenset({Grant.ALL})

    text = client.get("/user/SomeOne").text

    assert _checkbox(text, Grant.ALL) == " checked"
    assert _checkbox(text, Grant.EDIT_TAGS) == " checked disabled"
    assert _checkbox(text, Grant.EDIT_TITLE) == " checked disabled"


def test_set_grants_redirects(client: TestClient, grant_service: MagicMock, admin: Viewer) -> None:
    response = client.post("/user/someone/grants", data={"grants": ["all", "post.edit_tags"]})

    assert response.status_code == 303
    assert response.headers["location"] == "/user/SomeOne"
    grant_service.set_grants.assert_awaited_once_with(
        actor=admin, username="someone", grants={Grant.ALL, Grant.EDIT_TAGS}, origin=ORIGIN
    )


def test_set_grants_none_ticked(
    client: TestClient, grant_service: MagicMock, admin: Viewer
) -> None:
    response = client.post("/user/someone/grants")

    assert response.status_code == 303
    grant_service.set_grants.assert_awaited_once_with(
        actor=admin, username="someone", grants=set(), origin=ORIGIN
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
    client: TestClient, post_service: MagicMock, grant_service: MagicMock, admin: Viewer
) -> None:
    grant_service.site_grants.return_value = frozenset({Grant.ALL})

    response = client.post("/user/someone/grants", data={"grants": "all"}, headers=HTMX)

    assert response.status_code == 200
    assert response.text.startswith('<section class="admin-tools" id="admin-tools"')
    assert 'hx-post="/user/SomeOne/grants" hx-target="#admin-tools"' in response.text
    assert '<span class="grants-saved" role="status">Saved.</span>' in response.text
    assert "invites-saved" not in response.text
    assert _checkbox(response.text, Grant.ALL) == " checked"
    assert _checkbox(response.text, Grant.EDIT_TAGS) == " checked disabled"
    grant_service.site_grants.assert_awaited_once_with(grant_service.set_grants.return_value)
    post_service.user_page.assert_not_awaited()


def test_set_invites_htmx_renders_grants(
    client: TestClient, invite_service: MagicMock, grant_service: MagicMock, admin: Viewer
) -> None:
    grant_service.site_grants.return_value = frozenset({Grant.EDIT_TAGS})

    response = client.post("/user/someone/invites", data={"invites_available": "5"}, headers=HTMX)

    assert _checkbox(response.text, Grant.EDIT_TAGS) == " checked"
    assert "grants-saved" not in response.text
    grant_service.site_grants.assert_awaited_once_with(
        invite_service.set_invites_available.return_value
    )


def test_set_invites_invalid_htmx_renders_grants(
    client: TestClient, invite_service: MagicMock, grant_service: MagicMock, admin: Viewer
) -> None:
    grant_service.site_grants.return_value = frozenset({Grant.EDIT_TAGS})

    response = client.post("/user/someone/invites", data={"invites_available": "x"}, headers=HTMX)

    assert response.status_code == 422
    assert _checkbox(response.text, Grant.EDIT_TAGS) == " checked"
    grant_service.site_grants.assert_awaited_once_with(invite_service.invite_target.return_value)


def test_user_page_reads_profile_grants(
    client: TestClient, post_service: MagicMock, grant_service: MagicMock, logged_in: Viewer
) -> None:
    client.get("/user/SomeOne")

    grant_service.site_grants.assert_awaited_once_with(post_service.user_page.return_value[0])


def _notes_holder(client: TestClient, auth: MagicMock, *, user_id: int = 7) -> Viewer:
    user = Viewer(
        id=user_id,
        username="MyUser",
        is_admin=False,
        grants=frozenset({Grant.USER_MOD_NOTES}),
        ban=None,
    )
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def test_user_page_notes_for_holder(
    client: TestClient, auth: MagicMock, mod_note_service: MagicMock
) -> None:
    holder = _notes_holder(client, auth)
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
    client: TestClient, auth: MagicMock, post_service: MagicMock
) -> None:
    _notes_holder(client, auth, user_id=3)

    response = client.get("/user/SomeOne")

    assert '<section class="user-mod-notes">' in response.text
    # no notes: the slot stays as an add's swap target
    assert '<span id="mod-note-badge-user" class="mod-note-badge-slot"></span>' in response.text


def test_user_page_no_notes_for_member(
    client: TestClient, logged_in: Viewer, mod_note_service: MagicMock
) -> None:
    response = client.get("/user/SomeOne")

    for marker in ("user-mod-notes", "mod-note-badge", "/mod/notes", "Add mod note"):
        assert marker not in response.text
    mod_note_service.summaries.assert_awaited_once_with(logged_in, {3})


def test_set_invites_rerender_has_mod_note_summaries(
    client: TestClient, admin: Viewer, mod_note_service: MagicMock
) -> None:
    client.post("/user/someone/invites", data={"invites_available": "x"})

    mod_note_service.summaries.assert_awaited_once_with(admin, {3})


def _ban_holder(client: TestClient, auth: MagicMock, *grants: Grant) -> Viewer:
    user = Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(grants), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def test_user_page_bans_for_holder(
    client: TestClient, auth: MagicMock, ban_service: MagicMock
) -> None:
    holder = _ban_holder(client, auth, Grant.USER_BAN)
    ban_service.markers.return_value = {3}

    text = " ".join(client.get("/user/SomeOne").text.split())

    assert (
        '<section class="user-bans"> <h2>Bans</h2> <span class="ban-marker">banned</span>'
        ' <a class="ban-link" href="/mod/bans/SomeOne">Bans and ban form</a> </section>'
    ) in text
    ban_service.markers.assert_awaited_once_with(holder, {3})


def test_user_page_bans_not_banned(client: TestClient, auth: MagicMock) -> None:
    _ban_holder(client, auth, Grant.USER_BAN)

    text = client.get("/user/SomeOne").text

    assert '<section class="user-bans">' in text
    assert "ban-marker" not in text


@pytest.mark.parametrize("grants", [(), (Grant.USER_MOD_NOTES, Grant.MODMAIL)])
def test_user_page_no_bans_without_grant(
    client: TestClient, auth: MagicMock, ban_service: MagicMock, grants: tuple[Grant, ...]
) -> None:
    viewer = _ban_holder(client, auth, *grants)

    text = client.get("/user/SomeOne").text

    for marker in ("user-bans", "ban-marker", "/mod/bans"):
        assert marker not in text
    ban_service.markers.assert_awaited_once_with(viewer, {3})


def test_set_invites_rerender_has_ban_markers(
    client: TestClient, admin: Viewer, ban_service: MagicMock
) -> None:
    client.post("/user/someone/invites", data={"invites_available": "x"})

    ban_service.markers.assert_awaited_once_with(admin, {3})


def _invite_count(text: str) -> str | None:
    start = text.find('<p class="invite-count">')
    if start == -1:
        return None
    return text[start : text.index("</p>", start) + 4]


@pytest.mark.parametrize(
    ("count", "label"),
    [(3, "Invited 3 accounts"), (1, "Invited 1 account"), (0, "Invited 0 accounts")],
)
def test_user_page_invite_count_for_admin(
    client: TestClient, invite_service: MagicMock, admin: Viewer, count: int, label: str
) -> None:
    invite_service.invitee_count.return_value = count

    text = client.get("/user/SomeOne").text

    assert _invite_count(text) == (
        f'<p class="invite-count"><a href="/user/SomeOne/invite-tree">{label}</a></p>'
    )
    # outside the admin tools, so the htmx responses don't need it
    assert text.index('class="invite-count"') < text.index('id="admin-tools"')
    invite_service.invitee_count.assert_awaited_once()
    assert invite_service.invitee_count.await_args is not None
    actor, target = invite_service.invitee_count.await_args.args
    assert actor is admin
    assert target.id == 3


def test_user_page_invite_count_on_admin_account(
    client: TestClient, post_service: MagicMock, admin: Viewer
) -> None:
    post_service.user_page.return_value = (_profile_user(is_admin=True), UserPage([], None, {}))

    text = client.get("/user/SomeOne").text

    assert 'href="/user/SomeOne/invite-tree">Invited 3 accounts</a>' in text


def _log_in_as(client: TestClient, auth: MagicMock, viewer: Viewer) -> Viewer:
    client.cookies.set("session", "token")
    auth.current_user.return_value = viewer
    return viewer


def _member_viewer() -> Viewer:
    return Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None)


def _all_holder() -> Viewer:
    user = Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset({Grant.ALL}), ban=None)
    return user


def _themself() -> Viewer:
    return Viewer(id=3, username="SomeOne", is_admin=False, grants=frozenset(), ban=None)


@pytest.mark.parametrize("viewer", [_member_viewer, _all_holder, _themself])
def test_user_page_no_invite_count_for_non_admin(
    client: TestClient,
    auth: MagicMock,
    invite_service: MagicMock,
    viewer: Callable[[], Viewer],
) -> None:
    # _themself has the profile user's id, 3
    _log_in_as(client, auth, viewer())

    text = client.get("/user/SomeOne").text

    assert "invite-count" not in text
    assert "invite-tree" not in text
    invite_service.invitee_count.assert_not_awaited()


def test_set_invites_rerender_has_invite_count(
    client: TestClient, invite_service: MagicMock, admin: Viewer
) -> None:
    response = client.post("/user/someone/invites", data={"invites_available": "x"})

    assert response.status_code == 422
    assert 'href="/user/SomeOne/invite-tree">Invited 3 accounts</a>' in response.text


@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("/user/someone/invites", {"invites_available": "x"}),
        ("/user/someone/invites", {"invites_available": "5"}),
        ("/user/someone/grants", {"grants": "all"}),
    ],
)
def test_admin_tools_htmx_has_no_invite_count(
    client: TestClient, invite_service: MagicMock, admin: Viewer, path: str, data: dict[str, str]
) -> None:
    response = client.post(path, data=data, headers=HTMX)

    assert response.text.startswith('<section class="admin-tools" id="admin-tools"')
    assert "invite-count" not in response.text
    invite_service.invitee_count.assert_not_awaited()


DELETED_AT = datetime(2026, 11, 1, tzinfo=UTC)


def _tree_user(user_id: int, username: str | None, slug: str) -> User:
    return User(
        id=user_id,
        username=username,
        slug=slug,
        deleted_at=None if username else DELETED_AT,
    )


def _tree(*, inviter: bool = True, deleted: bool = False) -> InviteTree:
    invitees = [
        (_tree_user(4, "Newer", "newer"), datetime(2026, 11, 5, 9, 0, tzinfo=UTC)),
        (_tree_user(5, None if deleted else "Older", "older"), datetime(2026, 10, 1, tzinfo=UTC)),
    ]
    parent = _tree_user(2, None if deleted else "Inviter", "invtr") if inviter else None
    return InviteTree(_profile_user(), parent, invitees)


def test_invite_tree_page(
    client: TestClient, invite_service: MagicMock, mod_note_service: MagicMock, admin: Viewer
) -> None:
    invite_service.invite_tree.return_value = _tree()

    response = client.get("/user/SomeOne/invite-tree")

    assert response.status_code == 200
    text = response.text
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
    invite_service.invite_tree.return_value = InviteTree(_profile_user(is_admin=True), None, [])

    response = client.get("/user/SomeOne/invite-tree")

    assert response.status_code == 200
    assert "Invite tree: SomeOne" in response.text


def test_invite_tree_page_empty(
    client: TestClient, invite_service: MagicMock, mod_note_service: MagicMock, admin: Viewer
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


@pytest.mark.parametrize("viewer", [_member_viewer, _all_holder, _themself])
def test_invite_tree_non_admin_forbidden(
    client: TestClient,
    auth: MagicMock,
    invite_service: MagicMock,
    mod_note_service: MagicMock,
    viewer: Callable[[], Viewer],
) -> None:
    viewing = _log_in_as(client, auth, viewer())
    invite_service.invite_tree.side_effect = NotAllowed

    response = client.get("/user/SomeOne/invite-tree")

    assert response.status_code == 403
    assert "Invited" not in response.text
    invite_service.invite_tree.assert_awaited_once_with(viewing, "SomeOne")
    mod_note_service.summaries.assert_not_awaited()


def test_invite_tree_unknown_not_found(
    client: TestClient, invite_service: MagicMock, admin: Viewer
) -> None:
    invite_service.invite_tree.side_effect = UserNotFound("nobody")

    assert client.get("/user/nobody/invite-tree").status_code == 404


def test_invite_tree_redirects_to_canonical_case(
    client: TestClient, invite_service: MagicMock, mod_note_service: MagicMock, admin: Viewer
) -> None:
    response = client.get("/user/someone/invite-tree")

    assert response.status_code == 301
    assert response.headers["location"] == "/user/SomeOne/invite-tree"
    mod_note_service.summaries.assert_not_awaited()


def test_invite_tree_badges(
    client: TestClient, auth: MagicMock, invite_service: MagicMock, mod_note_service: MagicMock
) -> None:
    viewer = Viewer(id=7, username="MyUser", is_admin=True, grants=frozenset(), ban=None)
    _log_in_as(client, auth, viewer)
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
    mod_note_service.summaries.assert_awaited_once_with(viewer, {2, 4, 5})


def _header(html: str) -> str:
    start = html.index('<header id="site-header">')
    return html[start : html.index("</header>", start)]


def test_user_page_header_context(
    client: TestClient, post_service: MagicMock, logged_in: Viewer
) -> None:
    post_service.user_page.return_value = (_profile_user(), UserPage([_post()], None, {}))

    header = _header(client.get("/user/SomeOne").text)

    assert '<div class="site-header-context"><a href="/user/SomeOne">SomeOne</a></div>' in header


def test_invite_tree_header_context(
    client: TestClient, invite_service: MagicMock, mod_note_service: MagicMock, admin: Viewer
) -> None:
    invite_service.invite_tree.return_value = _tree()

    header = _header(client.get("/user/SomeOne/invite-tree").text)

    assert '<a href="/user/SomeOne">SomeOne</a>' in header
