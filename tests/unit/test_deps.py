from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import create_autospec

import pytest
from fastapi import Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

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
    get_user_service,
)
from endless_moe.login_cookie import cookie_name
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer, ViewerBan
from endless_moe.services.auth import AuthService
from endless_moe.services.bans import BanService
from endless_moe.services.bookmarks import BookmarkService
from endless_moe.services.conversations import ConversationService
from endless_moe.services.groups import GroupService
from endless_moe.services.ignores import IgnoreService
from endless_moe.services.modmail import ModmailService
from endless_moe.services.notifications import NotificationService
from endless_moe.services.reports import ReportService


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


def test_get_auth_wraps_session_redis_settings_and_mailer() -> None:
    session = cast(AsyncSession, object())
    redis = cast(Redis, object())
    settings = Settings(database_url="", redis_url="")
    mailer = cast(Mailer, object())

    auth = get_auth(session, redis, settings, mailer)

    assert auth.session is session
    assert auth.redis is redis
    assert auth.settings is settings
    assert auth.mailer is mailer


def test_get_user_service_wraps_session_redis_and_settings() -> None:
    session = cast(AsyncSession, object())
    redis = cast(Redis, object())
    settings = Settings(database_url="", redis_url="")

    user_service = get_user_service(session, redis, settings)

    assert user_service.session is session
    assert user_service.redis is redis
    assert user_service.settings is settings


def test_get_post_service_wraps_session_redis_and_settings() -> None:
    session = cast(AsyncSession, object())
    redis = cast(Redis, object())
    settings = Settings(database_url="", redis_url="")

    post_service = get_post_service(session, redis, settings)

    assert post_service.session is session
    assert post_service.redis is redis
    assert post_service.settings is settings


def test_get_preview_service_wraps_session_redis_and_settings() -> None:
    session = cast(AsyncSession, object())
    redis = cast(Redis, object())
    settings = Settings(database_url="", redis_url="")

    preview_service = get_preview_service(session, redis, settings)

    assert preview_service.session is session
    assert preview_service.redis is redis
    assert preview_service.settings is settings


def test_get_comment_service_wraps_session_and_settings() -> None:
    session = cast(AsyncSession, object())
    settings = Settings(database_url="", redis_url="")

    comment_service = get_comment_service(session, settings)

    assert comment_service.session is session
    assert comment_service.settings is settings


def test_get_invite_service_wraps_session_and_expiry() -> None:
    session = cast(AsyncSession, object())
    settings = Settings(database_url="", redis_url="", invite_expiry_days=3)

    invite_service = get_invite_service(session, settings)

    assert invite_service.session is session
    assert invite_service.expiry == timedelta(days=3)


def test_get_grant_service_wraps_session() -> None:
    session = cast(AsyncSession, object())

    assert get_grant_service(session).session is session


def test_get_mod_log_service_wraps_session() -> None:
    session = cast(AsyncSession, object())

    assert get_mod_log_service(session).session is session


def test_get_moderation_service_wraps_session() -> None:
    session = cast(AsyncSession, object())

    assert get_moderation_service(session).session is session


def test_get_ban_service_wraps_session() -> None:
    session = cast(AsyncSession, object())

    assert get_ban_service(session).session is session


def test_get_bookmark_service_wraps_session() -> None:
    session = cast(AsyncSession, object())

    service = get_bookmark_service(session)

    assert isinstance(service, BookmarkService)
    assert service.session is session


def test_get_ignore_service_wraps_session() -> None:
    session = cast(AsyncSession, object())

    service = get_ignore_service(session)

    assert isinstance(service, IgnoreService)
    assert service.session is session


def test_get_group_service_wraps_session() -> None:
    session = cast(AsyncSession, object())

    service = get_group_service(session)

    assert isinstance(service, GroupService)
    assert service.session is session


def test_get_mod_note_service_wraps_session() -> None:
    session = cast(AsyncSession, object())

    assert get_mod_note_service(session).session is session


def test_get_preference_service_wraps_session() -> None:
    session = cast(AsyncSession, object())

    assert get_preference_service(session).session is session


def test_get_modmail_service_wraps_session() -> None:
    session = cast(AsyncSession, object())

    assert get_modmail_service(session).session is session


def test_get_conversation_service_wraps_session_redis_and_settings() -> None:
    session = cast(AsyncSession, object())
    redis = cast(Redis, object())
    settings = Settings(database_url="", redis_url="")

    conversation_service = get_conversation_service(session, redis, settings)

    assert conversation_service.session is session
    assert conversation_service.redis is redis
    assert conversation_service.settings is settings


def test_get_notification_service_wraps_session() -> None:
    session = cast(AsyncSession, object())

    assert get_notification_service(session).session is session


def test_get_report_service_wraps_session_redis_and_settings() -> None:
    session = cast(AsyncSession, object())
    redis = cast(Redis, object())
    settings = Settings(database_url="", redis_url="")

    report_service = get_report_service(session, redis, settings)

    assert report_service.session is session
    assert report_service.redis is redis
    assert report_service.settings is settings


def test_get_recovery_service_wraps_session_redis_settings_and_mailer() -> None:
    session = cast(AsyncSession, object())
    redis = cast(Redis, object())
    settings = Settings(database_url="", redis_url="")
    mailer = cast(Mailer, object())

    recovery_service = get_recovery_service(session, redis, settings, mailer)

    assert recovery_service.session is session
    assert recovery_service.redis is redis
    assert recovery_service.settings is settings
    assert recovery_service.mailer is mailer


def _current_viewer_request(settings: Settings) -> Request:
    return cast(
        Request,
        SimpleNamespace(cookies={cookie_name(settings): "token"}, state=SimpleNamespace()),
    )


def _viewer(grants: frozenset[str] = frozenset(), ban: ViewerBan | None = None) -> Viewer:
    return Viewer(id=7, username="MyUser", is_admin=False, grants=grants, ban=ban)


async def test_current_viewer_sets_unread_count() -> None:
    settings = Settings(database_url="", redis_url="")
    user = _viewer()
    auth = create_autospec(AuthService, instance=True)
    auth.current_user.return_value = user
    conversations = create_autospec(ConversationService, instance=True)
    conversations.unread_count.return_value = 3
    modmail = create_autospec(ModmailService, instance=True)
    reports = create_autospec(ReportService, instance=True)
    bans = create_autospec(BanService, instance=True)
    notifications = create_autospec(NotificationService, instance=True)
    groups = create_autospec(GroupService, instance=True)
    notifications.unread_count.return_value = 4
    groups.subscribed_paths.return_value = frozenset({"anime"})
    request = _current_viewer_request(settings)

    assert (
        await current_viewer(
            request, auth, settings, conversations, modmail, reports, bans, notifications, groups
        )
        is user
    )

    auth.current_user.assert_awaited_once_with("token")
    conversations.unread_count.assert_awaited_once_with(user)
    assert request.state.viewer is user
    assert request.state.unread_messages == 3
    notifications.unread_count.assert_awaited_once_with(user)
    assert request.state.unread_notifications == 4
    groups.subscribed_paths.assert_awaited_once_with(user)
    assert request.state.subscribed_groups == frozenset({"anime"})
    # a member without the modmail grant
    modmail.unread_count.assert_not_called()
    assert request.state.unread_modmail == 0
    # nor the reports grant
    reports.open_count.assert_not_called()
    assert request.state.open_reports == 0
    # nor banned
    bans.conversation_slug.assert_not_called()
    assert request.state.ban_conversation_slug is None


async def test_current_viewer_sets_modmail_count_for_holder() -> None:
    settings = Settings(database_url="", redis_url="")
    user = _viewer(frozenset({Grant.MODMAIL}))
    auth = create_autospec(AuthService, instance=True)
    auth.current_user.return_value = user
    conversations = create_autospec(ConversationService, instance=True)
    conversations.unread_count.return_value = 0
    modmail = create_autospec(ModmailService, instance=True)
    reports = create_autospec(ReportService, instance=True)
    bans = create_autospec(BanService, instance=True)
    notifications = create_autospec(NotificationService, instance=True)
    groups = create_autospec(GroupService, instance=True)
    notifications.unread_count.return_value = 0
    modmail.unread_count.return_value = 2
    request = _current_viewer_request(settings)

    assert (
        await current_viewer(
            request, auth, settings, conversations, modmail, reports, bans, notifications, groups
        )
        is user
    )

    modmail.unread_count.assert_awaited_once_with(user)
    assert request.state.unread_modmail == 2


async def test_current_viewer_logged_out_count_zero() -> None:
    settings = Settings(database_url="", redis_url="")
    auth = create_autospec(AuthService, instance=True)
    auth.current_user.return_value = None
    conversations = create_autospec(ConversationService, instance=True)
    modmail = create_autospec(ModmailService, instance=True)
    reports = create_autospec(ReportService, instance=True)
    bans = create_autospec(BanService, instance=True)
    notifications = create_autospec(NotificationService, instance=True)
    groups = create_autospec(GroupService, instance=True)
    notifications.unread_count.return_value = 0
    request = _current_viewer_request(settings)

    assert (
        await current_viewer(
            request, auth, settings, conversations, modmail, reports, bans, notifications, groups
        )
        is None
    )

    conversations.unread_count.assert_not_called()
    notifications.unread_count.assert_not_called()
    assert request.state.unread_notifications == 0
    groups.subscribed_paths.assert_not_called()
    assert request.state.subscribed_groups == frozenset()
    modmail.unread_count.assert_not_called()
    assert request.state.viewer is None
    assert request.state.unread_messages == 0
    assert request.state.unread_modmail == 0
    reports.open_count.assert_not_called()
    assert request.state.open_reports == 0
    bans.conversation_slug.assert_not_called()
    assert request.state.ban_conversation_slug is None


async def test_nav_count_excludes_unseen() -> None:
    # the count is the service's, which applies the user's remove grants
    settings = Settings(database_url="", redis_url="")
    user = _viewer(frozenset({Grant.REPORTS}))
    auth = create_autospec(AuthService, instance=True)
    auth.current_user.return_value = user
    conversations = create_autospec(ConversationService, instance=True)
    conversations.unread_count.return_value = 0
    modmail = create_autospec(ModmailService, instance=True)
    reports = create_autospec(ReportService, instance=True)
    bans = create_autospec(BanService, instance=True)
    notifications = create_autospec(NotificationService, instance=True)
    groups = create_autospec(GroupService, instance=True)
    notifications.unread_count.return_value = 0
    reports.open_count.return_value = 5
    request = _current_viewer_request(settings)

    assert (
        await current_viewer(
            request, auth, settings, conversations, modmail, reports, bans, notifications, groups
        )
        is user
    )

    reports.open_count.assert_awaited_once_with(user)
    assert request.state.open_reports == 5


async def test_current_viewer_sets_ban_conversation_slug() -> None:
    settings = Settings(database_url="", redis_url="")
    user = _viewer(ban=ViewerBan(id=51, expires_at=None))
    auth = create_autospec(AuthService, instance=True)
    auth.current_user.return_value = user
    conversations = create_autospec(ConversationService, instance=True)
    conversations.unread_count.return_value = 0
    modmail = create_autospec(ModmailService, instance=True)
    reports = create_autospec(ReportService, instance=True)
    bans = create_autospec(BanService, instance=True)
    notifications = create_autospec(NotificationService, instance=True)
    groups = create_autospec(GroupService, instance=True)
    notifications.unread_count.return_value = 0
    bans.conversation_slug.return_value = "convaaaa"
    request = _current_viewer_request(settings)

    assert (
        await current_viewer(
            request, auth, settings, conversations, modmail, reports, bans, notifications, groups
        )
        is user
    )

    bans.conversation_slug.assert_awaited_once_with(user)
    assert request.state.ban_conversation_slug == "convaaaa"


@pytest.mark.parametrize(
    ("viewer", "expected"),
    [
        (_viewer(frozenset({Grant.POST_MOVE})), ["anime", "manga"]),
        (_viewer(), []),
        (_viewer(frozenset({Grant.POST_MOVE}), ViewerBan(id=51, expires_at=None)), []),
        (None, []),
    ],
    ids=["holder", "member", "banned holder", "logged out"],
)
async def test_current_viewer_move_targets(viewer: Viewer | None, expected: list[str]) -> None:
    settings = Settings(database_url="", redis_url="")
    auth = create_autospec(AuthService, instance=True)
    auth.current_user.return_value = viewer
    conversations = create_autospec(ConversationService, instance=True)
    modmail = create_autospec(ModmailService, instance=True)
    reports = create_autospec(ReportService, instance=True)
    bans = create_autospec(BanService, instance=True)
    notifications = create_autospec(NotificationService, instance=True)
    groups = create_autospec(GroupService, instance=True)
    groups.move_targets.return_value = ["anime", "manga"]
    request = _current_viewer_request(settings)

    await current_viewer(
        request, auth, settings, conversations, modmail, reports, bans, notifications, groups
    )

    assert request.state.move_targets == expected
    if expected:
        groups.move_targets.assert_awaited_once_with(viewer)
    else:
        groups.move_targets.assert_not_called()
