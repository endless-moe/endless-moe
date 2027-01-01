from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest
from redis.asyncio import Redis

from endless_moe.config import Settings
from endless_moe.data.rate_limits import RateLimited, rate_limit_key
from endless_moe.lib.usernames import username_hash
from endless_moe.models import ReservedUsername, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.services import users as user_service_module
from endless_moe.services.users import (
    NO_CONTENT_CHOICE,
    NO_MESSAGES_CHOICE,
    WRONG_PASSWORD,
    WRONG_USERNAME,
    UserDeletionInvalid,
    UserService,
)
from tests.unit.builders import make_user, make_viewer
from tests.unit.mocks import patch_calls

ACTOR = make_viewer(id=7, username="MyUser")

PASSWORD = "mai waifu"
FAILURES_KEY = rate_limit_key("reauth-failure", "7")
ORIGIN = Origin("203.0.113.5", "UA")


@pytest.fixture
def locked() -> User:
    return make_user(
        id=7,
        username="MyUser",
        password_hash="stored-hash",
        email_hash="stored-email-hash",
        email_note="work",
        is_admin=True,
        invites_available=3,
    )


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, locked: User) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        user_service_module,
        "authenticate",
        "lock_user",
        "delete_unused_invite_codes",
        "delete_user_grants",
        "delete_user_preferences",
        "delete_user_post_visits",
        "delete_user_bookmarks",
        "delete_user_ignores",
        "delete_user_listing_ignores",
        "delete_user_group_subscriptions",
        "delete_user_group_listing_defaults",
        "delete_user_notifications",
        "lock_deletion_items",
        "delete_user_votes",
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
    calls.authenticate.return_value = make_user(id=7, username="MyUser")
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
    return UserService(session, redis, Settings(database_url="", redis_url=""))


async def _delete(
    service: UserService,
    *,
    username: str = "MyUser",
    password: str = PASSWORD,
    delete_content: bool | None = False,
    delete_messages: bool | None = False,
) -> None:
    await service.delete(
        actor=ACTOR,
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
    service: UserService, session: MagicMock, redis: MagicMock, calls: SimpleNamespace
) -> None:
    calls.attempt_count.return_value = 6

    with pytest.raises(RateLimited) as raised:
        await _delete(service, username="wrong")

    assert raised.value.retry_after == timedelta(minutes=20)
    calls.attempt_count.assert_awaited_once_with(redis, FAILURES_KEY)
    calls.authenticate.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("username", "delete_content", "delete_messages", "errors"),
    [
        ("SomeoneElse", False, False, {"username": WRONG_USERNAME}),
        ("wrong", None, False, {"username": WRONG_USERNAME, "content": NO_CONTENT_CHOICE}),
        (
            "wrong",
            None,
            None,
            {
                "username": WRONG_USERNAME,
                "content": NO_CONTENT_CHOICE,
                "messages": NO_MESSAGES_CHOICE,
            },
        ),
    ],
    ids=["username", "username_and_content", "every_field"],
)
async def test_delete_invalid(
    service: UserService,
    session: MagicMock,
    calls: SimpleNamespace,
    username: str,
    delete_content: bool | None,
    delete_messages: bool | None,
    errors: dict[str, str],
) -> None:
    with pytest.raises(UserDeletionInvalid) as raised:
        await _delete(
            service,
            username=username,
            delete_content=delete_content,
            delete_messages=delete_messages,
        )

    assert raised.value.errors == errors
    calls.authenticate.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_delete_username_case_insensitive(
    service: UserService, session: MagicMock, calls: SimpleNamespace
) -> None:
    await _delete(service, username=" MYUSER ")

    calls.authenticate.assert_awaited_once_with(session, username="MyUser", password=PASSWORD)
    session.commit.assert_awaited_once()


async def test_delete_wrong_password(
    service: UserService, session: MagicMock, redis: MagicMock, calls: SimpleNamespace
) -> None:
    calls.authenticate.return_value = None

    with pytest.raises(UserDeletionInvalid) as raised:
        await _delete(service, password="wrong", delete_content=True)

    assert raised.value.errors == {"password": WRONG_PASSWORD}
    calls.count_attempt.assert_awaited_once_with(redis, FAILURES_KEY)
    calls.lock_user.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_delete_keep_content(
    service: UserService, session: MagicMock, calls: SimpleNamespace, locked: User
) -> None:
    await _delete(service, delete_content=False, delete_messages=False)

    calls.lock_user.assert_awaited_once_with(session, 7)
    reserved = _reserved(session)
    assert reserved.name_hash == username_hash("myuser")
    assert reserved.reason == "deleted_account"
    assert locked.username is None
    assert locked.password_hash is None
    assert locked.email_hash is None
    assert locked.email_note is None
    assert locked.is_admin is False
    assert locked.invites_available == 0
    assert locked.deleted_at is not None
    calls.delete_unused_invite_codes.assert_awaited_once_with(session, user=locked)
    calls.close_reports_on_user_content.assert_not_awaited()
    calls.delete_user_posts.assert_not_awaited()
    calls.delete_user_comments.assert_not_awaited()
    calls.refresh_post_activity.assert_not_awaited()
    calls.delete_user_messages.assert_not_awaited()
    calls.delete_user_subjects.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()
    session.commit.assert_awaited_once()


async def test_delete_removes_personal_rows(
    service: UserService, session: MagicMock, redis: MagicMock, calls: SimpleNamespace, locked: User
) -> None:
    order = MagicMock()
    order.attach_mock(calls.delete_user_grants, "delete_user_grants")
    order.attach_mock(calls.delete_user_preferences, "delete_user_preferences")
    order.attach_mock(calls.delete_user_post_visits, "delete_user_post_visits")
    order.attach_mock(calls.delete_user_bookmarks, "delete_user_bookmarks")
    order.attach_mock(calls.delete_user_ignores, "delete_user_ignores")
    order.attach_mock(calls.delete_user_listing_ignores, "delete_user_listing_ignores")
    order.attach_mock(calls.delete_user_group_subscriptions, "delete_user_group_subscriptions")
    order.attach_mock(
        calls.delete_user_group_listing_defaults, "delete_user_group_listing_defaults"
    )
    order.attach_mock(calls.delete_user_notifications, "delete_user_notifications")
    order.attach_mock(calls.lock_deletion_items, "lock_deletion_items")
    order.attach_mock(calls.delete_user_votes, "delete_user_votes")
    order.attach_mock(session.commit, "commit")
    order.attach_mock(calls.cancel_email_confirmation, "cancel_email_confirmation")
    order.attach_mock(calls.cancel_password_reset, "cancel_password_reset")

    await _delete(service)

    assert locked.deleted_at is not None
    assert order.mock_calls == [
        call.delete_user_grants(session, user_id=7),
        call.delete_user_preferences(session, user_id=7),
        call.delete_user_post_visits(session, user_id=7),
        call.delete_user_bookmarks(session, user_id=7),
        call.delete_user_ignores(session, user_id=7),
        call.delete_user_listing_ignores(session, user_id=7),
        call.delete_user_group_subscriptions(session, user_id=7),
        call.delete_user_group_listing_defaults(session, user_id=7),
        call.delete_user_notifications(session, recipient_id=7),
        call.lock_deletion_items(session, user_id=7, include_content=False),
        call.delete_user_votes(
            session, user_id=7, open_after=locked.deleted_at - timedelta(days=30)
        ),
        call.commit(),
        call.cancel_email_confirmation(redis, 7),
        call.cancel_password_reset(redis, 7),
    ]


async def test_delete_with_content(
    service: UserService, session: MagicMock, calls: SimpleNamespace, locked: User
) -> None:
    order = MagicMock()
    order.attach_mock(calls.lock_deletion_items, "lock_deletion_items")
    order.attach_mock(calls.delete_user_votes, "delete_user_votes")
    order.attach_mock(calls.close_reports_on_user_content, "close_reports_on_user_content")
    order.attach_mock(calls.delete_user_posts, "delete_user_posts")
    order.attach_mock(calls.delete_user_comments, "delete_user_comments")
    order.attach_mock(calls.refresh_post_activity, "refresh_post_activity")
    order.attach_mock(session.commit, "commit")
    calls.delete_user_comments.return_value = {4, 9}

    await _delete(service, delete_content=True, delete_messages=False)

    # reports are closed first because closing skips content already marked deleted
    at = locked.deleted_at
    assert at is not None
    assert order.mock_calls == [
        call.lock_deletion_items(session, user_id=7, include_content=True),
        call.delete_user_votes(session, user_id=7, open_after=at - timedelta(days=30)),
        call.close_reports_on_user_content(session, user=locked, at=at),
        call.delete_user_comments(session, user=locked, at=at),
        call.refresh_post_activity(session, {4, 9}),
        call.delete_user_posts(session, user=locked, at=at),
        call.commit(),
    ]
    calls.delete_user_messages.assert_not_awaited()
    calls.delete_user_subjects.assert_not_awaited()


async def test_delete_with_messages(
    service: UserService, session: MagicMock, calls: SimpleNamespace, locked: User
) -> None:
    order = MagicMock()
    order.attach_mock(calls.delete_user_grants, "delete_user_grants")
    order.attach_mock(calls.delete_user_messages, "delete_user_messages")
    order.attach_mock(calls.delete_user_subjects, "delete_user_subjects")
    order.attach_mock(session.commit, "commit")

    await _delete(service, delete_messages=True)

    at = locked.deleted_at
    assert order.mock_calls == [
        call.delete_user_grants(session, user_id=7),
        call.delete_user_messages(session, user=locked, at=at),
        call.delete_user_subjects(session, user=locked, at=at),
        call.commit(),
    ]
    calls.delete_user_posts.assert_not_awaited()
    calls.delete_user_comments.assert_not_awaited()


async def test_delete_concurrently_deleted(
    service: UserService, session: MagicMock, calls: SimpleNamespace, locked: User
) -> None:
    locked.username = None

    await _delete(service)

    session.add.assert_not_called()
    calls.delete_unused_invite_codes.assert_not_awaited()
    calls.delete_user_grants.assert_not_awaited()
    calls.delete_user_preferences.assert_not_awaited()
    calls.delete_user_post_visits.assert_not_awaited()
    calls.delete_user_bookmarks.assert_not_awaited()
    calls.delete_user_ignores.assert_not_awaited()
    calls.delete_user_listing_ignores.assert_not_awaited()
    calls.delete_user_group_subscriptions.assert_not_awaited()
    calls.delete_user_group_listing_defaults.assert_not_awaited()
    calls.lock_deletion_items.assert_not_awaited()
    calls.delete_user_votes.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()
    calls.cancel_email_confirmation.assert_not_awaited()
    calls.cancel_password_reset.assert_not_awaited()


@pytest.mark.parametrize(("delete_content", "delete_messages"), [(True, False), (False, True)])
async def test_delete_records_event(
    service: UserService,
    session: MagicMock,
    calls: SimpleNamespace,
    delete_content: bool,
    delete_messages: bool,
) -> None:
    order = MagicMock()
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    await _delete(service, delete_content=delete_content, delete_messages=delete_messages)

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
