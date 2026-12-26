from dataclasses import dataclass
from datetime import timedelta
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.rate_limits import RateLimited, rate_limit_key
from endless_moe.lib.usernames import username_hash
from endless_moe.models import ReservedUsername, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.viewer import Viewer
from endless_moe.services import users as user_service_module
from endless_moe.services.users import (
    NO_CONTENT_CHOICE,
    NO_MESSAGES_CHOICE,
    WRONG_PASSWORD,
    WRONG_USERNAME,
    UserDeletionInvalid,
    UserService,
)

PASSWORD = "mai waifu"
FAILURES_KEY = rate_limit_key("reauth-failure", "7")
ORIGIN = Origin("203.0.113.5", "UA")

_PATCHED = (
    "authenticate",
    "lock_user",
    "delete_unused_invite_codes",
    "delete_user_grants",
    "delete_user_preferences",
    "delete_user_post_visits",
    "delete_user_bookmarks",
    "delete_user_ignores",
    "delete_user_group_subscriptions",
    "delete_user_group_listing_defaults",
    "delete_user_notifications",
    "close_reports_on_user_content",
    "delete_user_posts",
    "delete_user_comments",
    "refresh_post_activity",
    "delete_user_messages",
    "delete_user_subjects",
    "attempt_count",
    "count_attempt",
    "retry_after",
    "record_audit_event",
    "cancel_email_confirmation",
    "cancel_password_reset",
)


@dataclass
class Calls:
    """The functions `UserService` calls, each replaced by an autospecced mock."""

    authenticate: MagicMock
    lock_user: MagicMock
    delete_unused_invite_codes: MagicMock
    delete_user_grants: MagicMock
    delete_user_preferences: MagicMock
    delete_user_post_visits: MagicMock
    delete_user_bookmarks: MagicMock
    delete_user_ignores: MagicMock
    delete_user_group_subscriptions: MagicMock
    delete_user_group_listing_defaults: MagicMock
    delete_user_notifications: MagicMock
    close_reports_on_user_content: MagicMock
    delete_user_posts: MagicMock
    delete_user_comments: MagicMock
    refresh_post_activity: MagicMock
    delete_user_messages: MagicMock
    delete_user_subjects: MagicMock
    attempt_count: MagicMock
    count_attempt: MagicMock
    retry_after: MagicMock
    record_audit_event: MagicMock
    cancel_email_confirmation: MagicMock
    cancel_password_reset: MagicMock


@pytest.fixture
def actor() -> Viewer:
    return Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None)


@pytest.fixture
def locked() -> User:
    return User(
        id=7,
        username="MyUser",
        password_hash="stored-hash",
        email_hash="stored-email-hash",
        email_note="work",
        is_admin=True,
        invites_available=3,
    )


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, locked: User) -> Calls:
    mocks = {name: create_autospec(getattr(user_service_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(user_service_module, name, mock)
    calls = Calls(**mocks)
    calls.authenticate.return_value = User(id=7, username="MyUser")
    calls.lock_user.return_value = locked
    calls.attempt_count.return_value = 0
    calls.count_attempt.return_value = 1
    calls.retry_after.return_value = timedelta(minutes=20)
    calls.record_audit_event.return_value = None
    calls.cancel_email_confirmation.return_value = None
    calls.cancel_password_reset.return_value = None
    calls.close_reports_on_user_content.return_value = None
    calls.delete_user_comments.return_value = set()
    calls.refresh_post_activity.return_value = None
    return calls


@pytest.fixture
def redis() -> MagicMock:
    # only passed through to the mocked rate limit functions
    return MagicMock(spec=Redis)


@pytest.fixture
def service(session: MagicMock, redis: MagicMock) -> UserService:
    settings = Settings(database_url="", redis_url="")
    return UserService(cast(AsyncSession, session), cast(Redis, redis), settings)


async def _delete(
    service: UserService,
    actor: Viewer,
    *,
    username: str = "MyUser",
    password: str = PASSWORD,
    delete_content: bool | None = False,
    delete_messages: bool | None = False,
) -> None:
    await service.delete(
        actor=actor,
        password=password,
        username=username,
        delete_content=delete_content,
        delete_messages=delete_messages,
        origin=ORIGIN,
    )


def _reserved(session: MagicMock) -> ReservedUsername:
    session.add.assert_called_once()
    reserved = session.add.call_args.args[0]
    assert isinstance(reserved, ReservedUsername)
    return reserved


async def test_delete_rate_limited(
    service: UserService, session: MagicMock, redis: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.attempt_count.return_value = 6

    with pytest.raises(RateLimited) as raised:
        await _delete(service, actor, username="wrong")

    assert raised.value.retry_after == timedelta(minutes=20)
    calls.attempt_count.assert_awaited_once_with(redis, FAILURES_KEY)
    calls.authenticate.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_delete_wrong_username(
    service: UserService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    with pytest.raises(UserDeletionInvalid) as raised:
        await _delete(service, actor, username="SomeoneElse")

    assert raised.value.errors == {"username": WRONG_USERNAME}
    calls.authenticate.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_delete_username_case_insensitive(
    service: UserService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    await _delete(service, actor, username=" MYUSER ")

    calls.authenticate.assert_awaited_once_with(session, username="MyUser", password=PASSWORD)
    session.commit.assert_awaited_once()


async def test_delete_no_content_choice(
    service: UserService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    with pytest.raises(UserDeletionInvalid) as raised:
        await _delete(service, actor, username="wrong", delete_content=None)

    assert raised.value.errors == {"username": WRONG_USERNAME, "content": NO_CONTENT_CHOICE}
    calls.authenticate.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_delete_wrong_password(
    service: UserService, session: MagicMock, redis: MagicMock, calls: Calls, actor: Viewer
) -> None:
    calls.authenticate.return_value = None

    with pytest.raises(UserDeletionInvalid) as raised:
        await _delete(service, actor, password="wrong", delete_content=True)

    assert raised.value.errors == {"password": WRONG_PASSWORD}
    calls.count_attempt.assert_awaited_once_with(redis, FAILURES_KEY)
    calls.lock_user.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_delete_keeps_content(
    service: UserService, session: MagicMock, calls: Calls, actor: Viewer, locked: User
) -> None:
    await _delete(service, actor)

    calls.lock_user.assert_awaited_once_with(session, 7)
    reserved = _reserved(session)
    assert reserved.name_hash == username_hash("myuser")
    assert reserved.reason == "deleted_account"
    assert locked.username is None
    assert locked.password_hash is None
    assert locked.is_admin is False
    assert locked.invites_available == 0
    assert locked.deleted_at is not None
    calls.delete_unused_invite_codes.assert_awaited_once_with(session, user=locked)
    calls.delete_user_posts.assert_not_awaited()
    calls.delete_user_comments.assert_not_awaited()
    calls.delete_user_messages.assert_not_awaited()
    calls.delete_user_subjects.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()
    session.commit.assert_awaited_once()


async def test_delete_removes_personal_rows(
    service: UserService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    order = MagicMock()
    order.attach_mock(calls.delete_user_grants, "delete_user_grants")
    order.attach_mock(calls.delete_user_preferences, "delete_user_preferences")
    order.attach_mock(calls.delete_user_post_visits, "delete_user_post_visits")
    order.attach_mock(calls.delete_user_bookmarks, "delete_user_bookmarks")
    order.attach_mock(calls.delete_user_ignores, "delete_user_ignores")
    order.attach_mock(calls.delete_user_group_subscriptions, "delete_user_group_subscriptions")
    order.attach_mock(
        calls.delete_user_group_listing_defaults, "delete_user_group_listing_defaults"
    )
    order.attach_mock(session.commit, "commit")

    await _delete(service, actor)

    assert order.mock_calls == [
        call.delete_user_grants(session, user_id=7),
        call.delete_user_preferences(session, user_id=7),
        call.delete_user_post_visits(session, user_id=7),
        call.delete_user_bookmarks(session, user_id=7),
        call.delete_user_ignores(session, user_id=7),
        call.delete_user_group_subscriptions(session, user_id=7),
        call.delete_user_group_listing_defaults(session, user_id=7),
        call.commit(),
    ]


async def test_delete_account_removes_notifications(
    service: UserService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    order = MagicMock()
    order.attach_mock(calls.delete_user_notifications, "delete_user_notifications")
    order.attach_mock(session.commit, "commit")

    await _delete(service, actor)

    assert order.mock_calls == [
        call.delete_user_notifications(session, recipient_id=7),
        call.commit(),
    ]


async def test_delete_all_content(
    service: UserService, session: MagicMock, calls: Calls, actor: Viewer, locked: User
) -> None:
    await _delete(service, actor, delete_content=True)

    calls.delete_user_posts.assert_awaited_once_with(session, user=locked, at=locked.deleted_at)
    calls.delete_user_comments.assert_awaited_once_with(session, user=locked, at=locked.deleted_at)
    session.commit.assert_awaited_once()


async def test_delete_account_with_content_order(
    service: UserService, session: MagicMock, calls: Calls, actor: Viewer, locked: User
) -> None:
    order = MagicMock()
    order.attach_mock(calls.close_reports_on_user_content, "close_reports_on_user_content")
    order.attach_mock(calls.delete_user_posts, "delete_user_posts")
    order.attach_mock(calls.delete_user_comments, "delete_user_comments")
    order.attach_mock(calls.refresh_post_activity, "refresh_post_activity")
    order.attach_mock(session.commit, "commit")
    calls.delete_user_comments.return_value = {4, 9}

    await _delete(service, actor, delete_content=True)

    # before the content is marked deleted: it closes reports only on content not yet deleted
    at = locked.deleted_at
    assert order.mock_calls == [
        call.close_reports_on_user_content(session, user=locked, at=at),
        call.delete_user_comments(session, user=locked, at=at),
        call.refresh_post_activity(session, {4, 9}),
        call.delete_user_posts(session, user=locked, at=at),
        call.commit(),
    ]


async def test_delete_account_without_content_skips_refresh(
    service: UserService, calls: Calls, actor: Viewer
) -> None:
    await _delete(service, actor)

    calls.refresh_post_activity.assert_not_awaited()


async def test_delete_account_keep_content_leaves_reports(
    service: UserService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    await _delete(service, actor)

    calls.close_reports_on_user_content.assert_not_awaited()
    session.commit.assert_awaited_once()


async def test_delete_account_messages_choice_required(
    service: UserService, calls: Calls, actor: Viewer
) -> None:
    with pytest.raises(UserDeletionInvalid) as raised:
        await _delete(service, actor, username="wrong", delete_content=None, delete_messages=None)

    assert raised.value.errors == {
        "username": WRONG_USERNAME,
        "content": NO_CONTENT_CHOICE,
        "messages": NO_MESSAGES_CHOICE,
    }
    calls.authenticate.assert_not_awaited()


async def test_delete_account_messages_deleted(
    service: UserService, session: MagicMock, calls: Calls, actor: Viewer, locked: User
) -> None:
    order = MagicMock()
    order.attach_mock(calls.delete_user_grants, "delete_user_grants")
    order.attach_mock(calls.delete_user_messages, "delete_user_messages")
    order.attach_mock(calls.delete_user_subjects, "delete_user_subjects")
    order.attach_mock(session.commit, "commit")

    await _delete(service, actor, delete_messages=True)

    at = locked.deleted_at
    assert order.mock_calls == [
        call.delete_user_grants(session, user_id=7),
        call.delete_user_messages(session, user=locked, at=at),
        call.delete_user_subjects(session, user=locked, at=at),
        call.commit(),
    ]
    calls.delete_user_posts.assert_not_awaited()
    calls.delete_user_comments.assert_not_awaited()


async def test_delete_account_messages_kept(
    service: UserService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    await _delete(service, actor, delete_content=True, delete_messages=False)

    calls.delete_user_messages.assert_not_awaited()
    calls.delete_user_subjects.assert_not_awaited()
    session.commit.assert_awaited_once()


async def test_delete_concurrently_deleted(
    service: UserService, session: MagicMock, calls: Calls, actor: Viewer, locked: User
) -> None:
    locked.username = None

    await _delete(service, actor)

    session.add.assert_not_called()
    calls.delete_unused_invite_codes.assert_not_awaited()
    calls.delete_user_grants.assert_not_awaited()
    calls.delete_user_preferences.assert_not_awaited()
    calls.delete_user_post_visits.assert_not_awaited()
    calls.delete_user_bookmarks.assert_not_awaited()
    calls.delete_user_ignores.assert_not_awaited()
    calls.delete_user_group_subscriptions.assert_not_awaited()
    calls.delete_user_group_listing_defaults.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()
    calls.cancel_email_confirmation.assert_not_awaited()
    calls.cancel_password_reset.assert_not_awaited()


@pytest.mark.parametrize(("delete_content", "delete_messages"), [(True, False), (False, True)])
async def test_delete_records_event(
    service: UserService,
    session: MagicMock,
    calls: Calls,
    actor: Viewer,
    delete_content: bool,
    delete_messages: bool,
) -> None:
    order = MagicMock()
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    await _delete(service, actor, delete_content=delete_content, delete_messages=delete_messages)

    assert order.mock_calls == [
        call.record(
            session,
            action=AuditAction.ACCOUNT_DELETED,
            origin=ORIGIN,
            actor_id=7,
            details={"content_deleted": delete_content, "messages_deleted": delete_messages},
        ),
        call.commit(),
    ]


async def test_delete_clears_email(
    service: UserService,
    session: MagicMock,
    redis: MagicMock,
    calls: Calls,
    actor: Viewer,
    locked: User,
) -> None:
    order = MagicMock()
    order.attach_mock(session.commit, "commit")
    order.attach_mock(calls.cancel_email_confirmation, "cancel_email_confirmation")
    order.attach_mock(calls.cancel_password_reset, "cancel_password_reset")

    await _delete(service, actor)

    assert locked.email_hash is None
    assert locked.email_note is None
    assert order.mock_calls == [
        call.commit(),
        call.cancel_email_confirmation(redis, 7),
        call.cancel_password_reset(redis, 7),
    ]
