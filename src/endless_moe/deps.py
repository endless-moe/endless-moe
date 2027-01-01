from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import Depends, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from endless_moe.config import Settings, get_settings
from endless_moe.connectors.mail import Mailer
from endless_moe.login_cookie import read_login_token
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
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


async def get_session(request: Request) -> AsyncGenerator[AsyncSession]:
    """Yield a session for this request. Uncommitted work is rolled back when it closes."""
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    async with factory() as session:
        yield session


def get_redis(request: Request) -> Redis:
    redis: Redis = request.app.state.redis
    return redis


def get_mailer(request: Request) -> Mailer:
    mailer: Mailer = request.app.state.mailer
    return mailer


DbSession = Annotated[AsyncSession, Depends(get_session)]
RedisClient = Annotated[Redis, Depends(get_redis)]
AppSettings = Annotated[Settings, Depends(get_settings)]
MailerDep = Annotated[Mailer, Depends(get_mailer)]


def get_auth(
    session: DbSession, redis: RedisClient, settings: AppSettings, mailer: MailerDep
) -> AuthService:
    return AuthService(session, redis, settings, mailer)


Auth = Annotated[AuthService, Depends(get_auth)]


def get_user_service(session: DbSession, redis: RedisClient, settings: AppSettings) -> UserService:
    return UserService(session, redis, settings)


UserServiceDep = Annotated[UserService, Depends(get_user_service)]


def get_post_service(session: DbSession, redis: RedisClient, settings: AppSettings) -> PostService:
    return PostService(session, redis, settings)


PostServiceDep = Annotated[PostService, Depends(get_post_service)]


def get_comment_service(session: DbSession, settings: AppSettings) -> CommentService:
    return CommentService(session, settings)


CommentServiceDep = Annotated[CommentService, Depends(get_comment_service)]


def get_preview_service(
    session: DbSession, redis: RedisClient, settings: AppSettings
) -> PreviewService:
    return PreviewService(session, redis, settings)


PreviewServiceDep = Annotated[PreviewService, Depends(get_preview_service)]


def get_invite_service(session: DbSession, settings: AppSettings) -> InviteService:
    return InviteService(session, settings)


InviteServiceDep = Annotated[InviteService, Depends(get_invite_service)]


def get_grant_service(session: DbSession) -> GrantService:
    return GrantService(session)


GrantServiceDep = Annotated[GrantService, Depends(get_grant_service)]


def get_mod_log_service(session: DbSession) -> ModLogService:
    return ModLogService(session)


ModLogServiceDep = Annotated[ModLogService, Depends(get_mod_log_service)]


def get_moderation_service(session: DbSession) -> ModerationService:
    return ModerationService(session)


ModerationServiceDep = Annotated[ModerationService, Depends(get_moderation_service)]


def get_mod_note_service(session: DbSession) -> ModNoteService:
    return ModNoteService(session)


ModNoteServiceDep = Annotated[ModNoteService, Depends(get_mod_note_service)]


def get_preference_service(session: DbSession) -> PreferenceService:
    return PreferenceService(session)


PreferenceServiceDep = Annotated[PreferenceService, Depends(get_preference_service)]


def get_ban_service(session: DbSession) -> BanService:
    return BanService(session)


BanServiceDep = Annotated[BanService, Depends(get_ban_service)]


def get_recovery_service(
    session: DbSession, redis: RedisClient, settings: AppSettings, mailer: MailerDep
) -> RecoveryService:
    return RecoveryService(session, redis, settings, mailer)


RecoveryServiceDep = Annotated[RecoveryService, Depends(get_recovery_service)]


def get_conversation_service(
    session: DbSession, redis: RedisClient, settings: AppSettings
) -> ConversationService:
    return ConversationService(session, redis, settings)


ConversationServiceDep = Annotated[ConversationService, Depends(get_conversation_service)]


def get_modmail_service(session: DbSession) -> ModmailService:
    return ModmailService(session)


ModmailServiceDep = Annotated[ModmailService, Depends(get_modmail_service)]


def get_report_service(
    session: DbSession, redis: RedisClient, settings: AppSettings
) -> ReportService:
    return ReportService(session, redis, settings)


ReportServiceDep = Annotated[ReportService, Depends(get_report_service)]


def get_notification_service(session: DbSession) -> NotificationService:
    return NotificationService(session)


NotificationServiceDep = Annotated[NotificationService, Depends(get_notification_service)]


def get_bookmark_service(session: DbSession) -> BookmarkService:
    return BookmarkService(session)


BookmarkServiceDep = Annotated[BookmarkService, Depends(get_bookmark_service)]


def get_vote_service(session: DbSession, settings: AppSettings) -> VoteService:
    return VoteService(session, settings)


VoteServiceDep = Annotated[VoteService, Depends(get_vote_service)]


def get_ignore_service(session: DbSession) -> IgnoreService:
    return IgnoreService(session)


IgnoreServiceDep = Annotated[IgnoreService, Depends(get_ignore_service)]


def get_group_service(session: DbSession) -> GroupService:
    return GroupService(session)


GroupServiceDep = Annotated[GroupService, Depends(get_group_service)]


def get_tag_list_service(session: DbSession) -> TagListService:
    return TagListService(session)


TagListServiceDep = Annotated[TagListService, Depends(get_tag_list_service)]


def get_tag_suggest_service(
    session: DbSession, redis: RedisClient, settings: AppSettings
) -> TagSuggestService:
    return TagSuggestService(session, redis, settings)


TagSuggestServiceDep = Annotated[TagSuggestService, Depends(get_tag_suggest_service)]


async def current_viewer(
    request: Request,
    auth: Auth,
    settings: AppSettings,
    conversations: ConversationServiceDep,
    modmail: ModmailServiceDep,
    reports: ReportServiceDep,
    bans: BanServiceDep,
    notifications: NotificationServiceDep,
    groups: GroupServiceDep,
    tag_lists: TagListServiceDep,
) -> Viewer | None:
    """
    Get the logged-in user. Sessions of deleted users count as logged out.

    Also sets the `request.state` values that templates use, like the sidebar's counts. A count that
    needs a grant is 0 without it.
    """
    viewer = await auth.current_user(read_login_token(request, settings))
    request.state.viewer = viewer
    request.state.unread_messages = await conversations.unread_count(viewer) if viewer else 0
    request.state.unread_notifications = await notifications.unread_count(viewer) if viewer else 0
    request.state.unread_modmail = (
        await modmail.unread_count(viewer) if viewer and viewer.may(Grant.MODMAIL) else 0
    )
    request.state.open_reports = (
        await reports.open_count(viewer) if viewer and viewer.may(Grant.REPORTS) else 0
    )
    # also None if the ban didn't start a conversation
    request.state.ban_conversation_slug = (
        await bans.conversation_slug(viewer) if viewer and viewer.banned else None
    )
    request.state.subscribed_groups = (
        await groups.subscribed_paths(viewer) if viewer else frozenset()
    )
    request.state.move_targets = (
        await groups.move_targets(viewer) if viewer and viewer.may(Grant.POST_MOVE) else []
    )
    request.state.tag_list = await tag_lists.tag_list()
    return viewer


CurrentViewer = Annotated[Viewer | None, Depends(current_viewer)]
