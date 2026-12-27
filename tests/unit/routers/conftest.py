from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.posts import PostPage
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
    get_mod_log_service,
    get_mod_note_service,
    get_moderation_service,
    get_modmail_service,
    get_notification_service,
    get_post_service,
    get_preview_service,
    get_report_service,
)
from endless_moe.main import app
from endless_moe.models import Group, Post, User
from endless_moe.models.viewer import Viewer
from endless_moe.services.auth import AuthService
from endless_moe.services.bans import BanService
from endless_moe.services.bookmarks import BookmarkService, BookmarkState
from endless_moe.services.comments import CommentService, Thread
from endless_moe.services.conversations import ConversationService
from endless_moe.services.grants import GrantService
from endless_moe.services.groups import GroupService
from endless_moe.services.ignores import IgnoreService
from endless_moe.services.invites import InviteService
from endless_moe.services.mod_log import ModLogPage, ModLogService
from endless_moe.services.mod_notes import ModNoteService
from endless_moe.services.moderation import ModerationService
from endless_moe.services.modmail import ModmailService
from endless_moe.services.notifications import NotificationPage, NotificationService
from endless_moe.services.posts import GroupListing, PostService
from endless_moe.services.previews import PreviewService
from endless_moe.services.reports import QueuePage, ReportService
from tests.unit.builders import make_viewer
from tests.unit.mocks import reused_autospec


@pytest.fixture
def make_post() -> Callable[..., Post]:
    """
    Return a builder for a post in ~anime by MyUser, with group and user loaded.

    New tests use `builders.make_post`.
    """

    def build(
        *,
        slug: str = "abc123",
        title: str = "NGNL season 2 announced",
        link: str | None = None,
        text: str | None = None,
        tags: list[str] | None = None,
        comment_count: int = 0,
    ) -> Post:
        return Post(
            id=1,
            slug=slug,
            title=title,
            link=link,
            text=text,
            tags=tags or [],
            comment_count=comment_count,
            created_at=datetime(2026, 10, 18, 12, 0, tzinfo=UTC),
            group=Group(id=1, path="anime", short_description="Japanese animation"),
            user=User(id=7, username="MyUser"),
        )

    return build


@pytest.fixture
def auth() -> MagicMock:
    mock = reused_autospec(AuthService)
    mock.current_user.return_value = None
    return mock


@pytest.fixture
def post_service() -> MagicMock:
    mock = reused_autospec(PostService)
    mock.front_page.return_value = PostPage([], None)
    mock.group_page.return_value = GroupListing(
        Group(id=1, path="anime", short_description="Japanese animation"),
        PostPage([], None),
        has_subgroups=False,
    )
    mock.post.return_value = None
    mock.submit_group.return_value = Group(id=1, path="anime")
    mock.groups.return_value = []
    return mock


@pytest.fixture
def comment_service() -> MagicMock:
    mock = reused_autospec(CommentService)
    mock.thread.return_value = Thread(None, [], 0)
    mock.comment_html.return_value = ""
    return mock


@pytest.fixture
def preview_service() -> MagicMock:
    mock = reused_autospec(PreviewService)
    mock.preview_markdown.return_value = "<p><strong>b</strong></p>\n"
    mock.form_preview.return_value = ""
    return mock


@pytest.fixture
def mod_log_service() -> MagicMock:
    mock = reused_autospec(ModLogService)
    mock.post_log.return_value = []
    mock.mod_log.return_value = ModLogPage([], None)
    return mock


@pytest.fixture
def moderation_service() -> MagicMock:
    return reused_autospec(ModerationService)


@pytest.fixture
def mod_note_service() -> MagicMock:
    mock = reused_autospec(ModNoteService)
    mock.summaries.return_value = {}
    mock.summary.return_value = None
    return mock


@pytest.fixture
def ban_service() -> MagicMock:
    mock = reused_autospec(BanService)
    mock.markers.return_value = set()
    # current_viewer renders the slug in a banned user's notice
    mock.conversation_slug.return_value = None
    return mock


@pytest.fixture
def conversation_service() -> MagicMock:
    mock = reused_autospec(ConversationService)
    # current_viewer renders the count in the header; the autospec default is a truthy mock
    mock.unread_count.return_value = 0
    return mock


@pytest.fixture
def modmail_service() -> MagicMock:
    mock = reused_autospec(ModmailService)
    # current_viewer renders the count in the header for holders
    mock.unread_count.return_value = 0
    return mock


@pytest.fixture
def notification_service() -> MagicMock:
    mock = reused_autospec(NotificationService)
    mock.page.return_value = NotificationPage([], [], None)
    # current_viewer renders the count in the header; the autospec default is a truthy mock
    mock.unread_count.return_value = 0
    return mock


@pytest.fixture
def report_service() -> MagicMock:
    mock = reused_autospec(ReportService)
    mock.form_reasons.return_value = []
    mock.queue.return_value = QueuePage([], None)
    mock.item_reports.return_value = {}
    mock.listing_reports.return_value = {}
    # current_viewer renders the count in the header for holders
    mock.open_count.return_value = 0
    return mock


@pytest.fixture
def bookmark_service() -> MagicMock:
    mock = reused_autospec(BookmarkService)
    mock.state.return_value = BookmarkState()
    return mock


@pytest.fixture
def ignore_service() -> MagicMock:
    mock = reused_autospec(IgnoreService)
    mock.ignored.return_value = frozenset()
    return mock


@pytest.fixture
def group_service() -> MagicMock:
    mock = reused_autospec(GroupService)
    mock.subscribed_paths.return_value = frozenset()
    mock.move_targets.return_value = ["anime", "manga"]
    return mock


@pytest.fixture
def invite_service() -> MagicMock:
    return reused_autospec(InviteService)


@pytest.fixture
def grant_service() -> MagicMock:
    return reused_autospec(GrantService)


@pytest.fixture
def client(
    auth: MagicMock,
    post_service: MagicMock,
    comment_service: MagicMock,
    preview_service: MagicMock,
    mod_log_service: MagicMock,
    moderation_service: MagicMock,
    mod_note_service: MagicMock,
    ban_service: MagicMock,
    conversation_service: MagicMock,
    modmail_service: MagicMock,
    report_service: MagicMock,
    notification_service: MagicMock,
    bookmark_service: MagicMock,
    ignore_service: MagicMock,
    group_service: MagicMock,
    invite_service: MagicMock,
    grant_service: MagicMock,
) -> Iterator[TestClient]:
    app.dependency_overrides[get_auth] = lambda: auth
    app.dependency_overrides[get_group_service] = lambda: group_service
    app.dependency_overrides[get_modmail_service] = lambda: modmail_service
    app.dependency_overrides[get_conversation_service] = lambda: conversation_service
    app.dependency_overrides[get_mod_log_service] = lambda: mod_log_service
    app.dependency_overrides[get_moderation_service] = lambda: moderation_service
    app.dependency_overrides[get_mod_note_service] = lambda: mod_note_service
    app.dependency_overrides[get_ban_service] = lambda: ban_service
    app.dependency_overrides[get_post_service] = lambda: post_service
    app.dependency_overrides[get_comment_service] = lambda: comment_service
    app.dependency_overrides[get_preview_service] = lambda: preview_service
    app.dependency_overrides[get_report_service] = lambda: report_service
    app.dependency_overrides[get_notification_service] = lambda: notification_service
    app.dependency_overrides[get_bookmark_service] = lambda: bookmark_service
    app.dependency_overrides[get_ignore_service] = lambda: ignore_service
    app.dependency_overrides[get_invite_service] = lambda: invite_service
    app.dependency_overrides[get_grant_service] = lambda: grant_service
    yield TestClient(app, follow_redirects=False)
    app.dependency_overrides.clear()


@pytest.fixture
def post(post_service: MagicMock, make_post: Callable[..., Post]) -> Post:
    """Return a post in ~anime by MyUser, which `post_service.post` returns."""
    post = make_post()
    post_service.post.return_value = post
    return post


@pytest.fixture
def log_in(client: TestClient, auth: MagicMock) -> Callable[[Viewer], Viewer]:
    """Return a function that logs `client` in as the given viewer and returns the viewer."""

    def log_in_as(viewer: Viewer) -> Viewer:
        client.cookies.set("session", "token")
        auth.current_user.return_value = viewer
        return viewer

    return log_in_as


@pytest.fixture
def logged_in(log_in: Callable[[Viewer], Viewer]) -> Viewer:
    """Log in MyUser, who has no grants."""
    return log_in(make_viewer())


@pytest.fixture
def banned(log_in: Callable[[Viewer], Viewer]) -> Viewer:
    """Log in MyUser with a permanent ban."""
    return log_in(make_viewer(banned=True))


@pytest.fixture
def admin(log_in: Callable[[Viewer], Viewer]) -> Viewer:
    """Log in MyUser as an admin."""
    return log_in(make_viewer(is_admin=True))
