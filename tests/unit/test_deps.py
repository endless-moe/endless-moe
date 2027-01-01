from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from fastapi import Request
from redis.asyncio import Redis

from endless_moe.config import Settings
from endless_moe.connectors.mail import Mailer
from endless_moe.deps import (
    current_viewer,
    get_auth,
    get_ban_service,
    get_bookmark_service,
    get_comment_service,
    get_conversation_service,
    get_grant_service,
    get_group_service,
    get_ignore_service,
    get_invite_service,
    get_mailer,
    get_mod_log_service,
    get_mod_note_service,
    get_moderation_service,
    get_modmail_service,
    get_notification_service,
    get_post_service,
    get_preference_service,
    get_preview_service,
    get_recovery_service,
    get_redis,
    get_report_service,
    get_session,
    get_tag_list_service,
    get_tag_suggest_service,
    get_user_service,
    get_vote_service,
)
from endless_moe.login_cookie import cookie_name
from endless_moe.models.listed_tag import TagList
from endless_moe.models.user_grant import Grant
from endless_moe.services.auth import AuthService
from endless_moe.services.bans import BanService
from endless_moe.services.bookmarks import BookmarkService
from endless_moe.services.comments import CommentService
from endless_moe.services.conversations import ConversationService
from endless_moe.services.grants import GrantService
from endless_moe.services.groups import GroupService
from endless_moe.services.ignores import IgnoreService
from endless_moe.services.invites import InviteService
from endless_moe.services.mod_log import ModLogService
from endless_moe.services.mod_notes import ModNoteService
from endless_moe.services.moderation import ModerationService
from endless_moe.services.modmail import ModmailService
from endless_moe.services.notifications import NotificationService
from endless_moe.services.posts import PostService
from endless_moe.services.preferences import PreferenceService
from endless_moe.services.previews import PreviewService
from endless_moe.services.recovery import RecoveryService
from endless_moe.services.reports import ReportService
from endless_moe.services.tag_list import TagListService
from endless_moe.services.tag_suggestions import TagSuggestService
from endless_moe.services.users import UserService
from endless_moe.services.votes import VoteService
from tests.unit.builders import make_viewer
from tests.unit.mocks import reused_autospec


@pytest.fixture
def settings() -> Settings:
    return Settings(database_url="", redis_url="")


class FakeSession:
    closed = False

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        self.closed = True


async def test_get_session_yields_and_closes_session() -> None:
    session = FakeSession()
    app = SimpleNamespace(state=SimpleNamespace(session_factory=lambda: session))
    request = cast(Request, SimpleNamespace(app=app))

    dependency = get_session(request)
    yielded: object = await anext(dependency)
    assert yielded is session
    assert not session.closed

    await dependency.aclose()
    assert session.closed


def test_get_redis_returns_app_client() -> None:
    redis = object()
    request = cast(
        Request, SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=redis)))
    )

    assert get_redis(request) is redis


def test_get_mailer_returns_app_mailer() -> None:
    mailer = object()
    request = cast(
        Request, SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(mailer=mailer)))
    )

    assert get_mailer(request) is mailer


@pytest.mark.parametrize(
    ("getter", "service_class"),
    [
        (get_ban_service, BanService),
        (get_bookmark_service, BookmarkService),
        (get_grant_service, GrantService),
        (get_group_service, GroupService),
        (get_ignore_service, IgnoreService),
        (get_mod_log_service, ModLogService),
        (get_mod_note_service, ModNoteService),
        (get_moderation_service, ModerationService),
        (get_modmail_service, ModmailService),
        (get_notification_service, NotificationService),
        (get_preference_service, PreferenceService),
        (get_tag_list_service, TagListService),
    ],
)
def test_get_service_with_session(
    getter: Callable[..., Any], service_class: type[Any], session: MagicMock
) -> None:
    service = getter(session)

    assert isinstance(service, service_class)
    assert service.session is session


@pytest.mark.parametrize(
    ("getter", "service_class"),
    [
        (get_conversation_service, ConversationService),
        (get_post_service, PostService),
        (get_preview_service, PreviewService),
        (get_report_service, ReportService),
        (get_tag_suggest_service, TagSuggestService),
        (get_user_service, UserService),
    ],
)
def test_get_service_with_redis(
    getter: Callable[..., Any],
    service_class: type[Any],
    session: MagicMock,
    redis: Redis,
    settings: Settings,
) -> None:
    service = getter(session, redis, settings)

    assert isinstance(service, service_class)
    assert service.session is session
    assert service.redis is redis
    assert service.settings is settings


@pytest.mark.parametrize(
    ("getter", "service_class"), [(get_auth, AuthService), (get_recovery_service, RecoveryService)]
)
def test_get_service_with_mailer(
    getter: Callable[..., Any],
    service_class: type[Any],
    session: MagicMock,
    redis: Redis,
    settings: Settings,
) -> None:
    mailer = cast(Mailer, object())

    service = getter(session, redis, settings, mailer)

    assert isinstance(service, service_class)
    assert service.session is session
    assert service.redis is redis
    assert service.settings is settings
    assert service.mailer is mailer


@pytest.mark.parametrize(
    ("getter", "service_class"),
    [(get_comment_service, CommentService), (get_vote_service, VoteService)],
)
def test_get_service_with_settings(
    getter: Callable[..., Any], service_class: type[Any], session: MagicMock, settings: Settings
) -> None:
    service = getter(session, settings)

    assert isinstance(service, service_class)
    assert service.session is session
    assert service.settings is settings


def test_get_invite_service(session: MagicMock) -> None:
    settings = Settings(database_url="", redis_url="", invite_expiry_days=3)

    service = get_invite_service(session, settings)

    assert isinstance(service, InviteService)
    assert service.session is session
    assert service.expiry == timedelta(days=3)


@pytest.fixture
def viewer_request(settings: Settings) -> Request:
    return cast(
        Request,
        SimpleNamespace(cookies={cookie_name(settings): "token"}, state=SimpleNamespace()),
    )


@pytest.fixture
def services() -> SimpleNamespace:
    """Return mocks of the services `current_viewer` takes, by parameter name."""
    services = SimpleNamespace(
        auth=reused_autospec(AuthService),
        conversations=reused_autospec(ConversationService),
        modmail=reused_autospec(ModmailService),
        reports=reused_autospec(ReportService),
        bans=reused_autospec(BanService),
        notifications=reused_autospec(NotificationService),
        groups=reused_autospec(GroupService),
        tag_lists=reused_autospec(TagListService),
    )
    services.conversations.unread_count.return_value = 3
    services.notifications.unread_count.return_value = 4
    services.modmail.unread_count.return_value = 2
    services.reports.open_count.return_value = 5
    services.bans.conversation_slug.return_value = "convaaaa"
    services.groups.subscribed_paths.return_value = frozenset({"anime"})
    services.groups.move_targets.return_value = ["anime", "manga"]
    services.tag_lists.tag_list.return_value = TagList([])
    return services


async def test_current_viewer_member(
    viewer_request: Request, settings: Settings, services: SimpleNamespace
) -> None:
    viewer = make_viewer()
    services.auth.current_user.return_value = viewer

    result = await current_viewer(viewer_request, settings=settings, **vars(services))

    assert result is viewer
    services.auth.current_user.assert_awaited_once_with("token")
    assert viewer_request.state.viewer is viewer
    services.conversations.unread_count.assert_awaited_once_with(viewer)
    assert viewer_request.state.unread_messages == 3
    services.notifications.unread_count.assert_awaited_once_with(viewer)
    assert viewer_request.state.unread_notifications == 4
    services.groups.subscribed_paths.assert_awaited_once_with(viewer)
    assert viewer_request.state.subscribed_groups == frozenset({"anime"})
    assert viewer_request.state.tag_list is services.tag_lists.tag_list.return_value
    # these need a grant
    services.modmail.unread_count.assert_not_called()
    assert viewer_request.state.unread_modmail == 0
    services.reports.open_count.assert_not_called()
    assert viewer_request.state.open_reports == 0
    services.groups.move_targets.assert_not_called()
    assert viewer_request.state.move_targets == []
    # this needs a ban
    services.bans.conversation_slug.assert_not_called()
    assert viewer_request.state.ban_conversation_slug is None


async def test_current_viewer_logged_out(
    viewer_request: Request, settings: Settings, services: SimpleNamespace
) -> None:
    services.auth.current_user.return_value = None

    result = await current_viewer(viewer_request, settings=settings, **vars(services))

    assert result is None
    assert viewer_request.state.viewer is None
    services.conversations.unread_count.assert_not_called()
    assert viewer_request.state.unread_messages == 0
    services.notifications.unread_count.assert_not_called()
    assert viewer_request.state.unread_notifications == 0
    services.groups.subscribed_paths.assert_not_called()
    assert viewer_request.state.subscribed_groups == frozenset()
    assert viewer_request.state.tag_list is services.tag_lists.tag_list.return_value
    services.modmail.unread_count.assert_not_called()
    assert viewer_request.state.unread_modmail == 0
    services.reports.open_count.assert_not_called()
    assert viewer_request.state.open_reports == 0
    services.groups.move_targets.assert_not_called()
    assert viewer_request.state.move_targets == []
    services.bans.conversation_slug.assert_not_called()
    assert viewer_request.state.ban_conversation_slug is None


async def test_current_viewer_modmail_holder(
    viewer_request: Request, settings: Settings, services: SimpleNamespace
) -> None:
    viewer = make_viewer(Grant.MODMAIL)
    services.auth.current_user.return_value = viewer

    result = await current_viewer(viewer_request, settings=settings, **vars(services))

    assert result is viewer
    services.modmail.unread_count.assert_awaited_once_with(viewer)
    assert viewer_request.state.unread_modmail == 2


async def test_current_viewer_reports_holder(
    viewer_request: Request, settings: Settings, services: SimpleNamespace
) -> None:
    viewer = make_viewer(Grant.REPORTS)
    services.auth.current_user.return_value = viewer

    result = await current_viewer(viewer_request, settings=settings, **vars(services))

    assert result is viewer
    services.reports.open_count.assert_awaited_once_with(viewer)
    assert viewer_request.state.open_reports == 5


async def test_current_viewer_post_move_holder(
    viewer_request: Request, settings: Settings, services: SimpleNamespace
) -> None:
    viewer = make_viewer(Grant.POST_MOVE)
    services.auth.current_user.return_value = viewer

    await current_viewer(viewer_request, settings=settings, **vars(services))

    services.groups.move_targets.assert_awaited_once_with(viewer)
    assert viewer_request.state.move_targets == ["anime", "manga"]


async def test_current_viewer_banned(
    viewer_request: Request, settings: Settings, services: SimpleNamespace
) -> None:
    viewer = make_viewer(Grant.POST_MOVE, banned=True)
    services.auth.current_user.return_value = viewer

    result = await current_viewer(viewer_request, settings=settings, **vars(services))

    assert result is viewer
    services.bans.conversation_slug.assert_awaited_once_with(viewer)
    assert viewer_request.state.ban_conversation_slug == "convaaaa"
    # banned users can't use their grants
    services.groups.move_targets.assert_not_called()
    assert viewer_request.state.move_targets == []
