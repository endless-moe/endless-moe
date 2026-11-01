from dataclasses import dataclass
from datetime import timedelta
from typing import cast
from unittest.mock import MagicMock, create_autospec

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.lib.usernames import username_hash
from endless_moe.models import ReservedUsername, User
from endless_moe.services import user_deletion
from endless_moe.services.rate_limits import RateLimited, rate_limit_key
from endless_moe.services.user_deletion import (
    NO_CONTENT_CHOICE,
    WRONG_PASSWORD,
    WRONG_USERNAME,
    UserDeletionInvalid,
    UserDeletionService,
)

PASSWORD = "mai waifu"
FAILURES_KEY = rate_limit_key("delete-account-failure", "7")

_PATCHED = (
    "authenticate",
    "lock_user",
    "delete_unused_invite_codes",
    "delete_user_posts",
    "delete_user_comments",
    "attempt_count",
    "count_attempt",
    "retry_after",
)


@dataclass
class Calls:
    """The functions `UserDeletionService` calls, each replaced by an autospecced mock."""

    authenticate: MagicMock
    lock_user: MagicMock
    delete_unused_invite_codes: MagicMock
    delete_user_posts: MagicMock
    delete_user_comments: MagicMock
    attempt_count: MagicMock
    count_attempt: MagicMock
    retry_after: MagicMock


@pytest.fixture
def user() -> User:
    return User(id=7, username="MyUser")


@pytest.fixture
def locked() -> User:
    return User(
        id=7, username="MyUser", password_hash="stored-hash", is_admin=True, invites_available=3
    )


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, user: User, locked: User) -> Calls:
    mocks = {name: create_autospec(getattr(user_deletion, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(user_deletion, name, mock)
    calls = Calls(**mocks)
    calls.authenticate.return_value = user
    calls.lock_user.return_value = locked
    calls.attempt_count.return_value = 0
    calls.count_attempt.return_value = 1
    calls.retry_after.return_value = timedelta(minutes=20)
    return calls


@pytest.fixture
def redis() -> MagicMock:
    # only passed through to the mocked rate limit functions
    return MagicMock(spec=Redis)


@pytest.fixture
def service(session: MagicMock, redis: MagicMock) -> UserDeletionService:
    settings = Settings(database_url="", redis_url="")
    return UserDeletionService(cast(AsyncSession, session), cast(Redis, redis), settings)


async def _delete(
    service: UserDeletionService,
    user: User,
    *,
    username: str = "MyUser",
    password: str = PASSWORD,
    delete_content: bool | None = False,
) -> None:
    await service.delete(
        user=user,
        password=password,
        username=username,
        delete_content=delete_content,
    )


def _reserved(session: MagicMock) -> ReservedUsername:
    session.add.assert_called_once()
    reserved = session.add.call_args.args[0]
    assert isinstance(reserved, ReservedUsername)
    return reserved


async def test_delete_rate_limited(
    service: UserDeletionService, session: MagicMock, redis: MagicMock, calls: Calls, user: User
) -> None:
    calls.attempt_count.return_value = 6

    with pytest.raises(RateLimited) as raised:
        await _delete(service, user, username="wrong")

    assert raised.value.retry_after == timedelta(minutes=20)
    calls.attempt_count.assert_awaited_once_with(redis, FAILURES_KEY)
    calls.authenticate.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_delete_wrong_username(
    service: UserDeletionService, session: MagicMock, calls: Calls, user: User
) -> None:
    with pytest.raises(UserDeletionInvalid) as raised:
        await _delete(service, user, username="SomeoneElse")

    assert raised.value.errors == {"username": WRONG_USERNAME}
    calls.authenticate.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_delete_username_case_insensitive(
    service: UserDeletionService, session: MagicMock, calls: Calls, user: User
) -> None:
    await _delete(service, user, username=" MYUSER ")

    calls.authenticate.assert_awaited_once_with(session, username="MyUser", password=PASSWORD)
    session.commit.assert_awaited_once()


async def test_delete_no_content_choice(
    service: UserDeletionService, session: MagicMock, calls: Calls, user: User
) -> None:
    with pytest.raises(UserDeletionInvalid) as raised:
        await _delete(service, user, username="wrong", delete_content=None)

    assert raised.value.errors == {"username": WRONG_USERNAME, "content": NO_CONTENT_CHOICE}
    calls.authenticate.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_delete_wrong_password(
    service: UserDeletionService, session: MagicMock, redis: MagicMock, calls: Calls, user: User
) -> None:
    calls.authenticate.return_value = None

    with pytest.raises(UserDeletionInvalid) as raised:
        await _delete(service, user, password="wrong", delete_content=True)

    assert raised.value.errors == {"password": WRONG_PASSWORD}
    calls.count_attempt.assert_awaited_once_with(redis, FAILURES_KEY)
    calls.lock_user.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_delete_keeps_content(
    service: UserDeletionService, session: MagicMock, calls: Calls, user: User, locked: User
) -> None:
    await _delete(service, user)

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
    calls.count_attempt.assert_not_awaited()
    session.commit.assert_awaited_once()


async def test_delete_all_content(
    service: UserDeletionService, session: MagicMock, calls: Calls, user: User, locked: User
) -> None:
    await _delete(service, user, delete_content=True)

    calls.delete_user_posts.assert_awaited_once_with(session, user=locked, at=locked.deleted_at)
    calls.delete_user_comments.assert_awaited_once_with(session, user=locked, at=locked.deleted_at)
    session.commit.assert_awaited_once()


async def test_delete_concurrently_deleted(
    service: UserDeletionService, session: MagicMock, calls: Calls, user: User, locked: User
) -> None:
    locked.username = None

    await _delete(service, user)

    session.add.assert_not_called()
    calls.delete_unused_invite_codes.assert_not_awaited()
    session.commit.assert_not_awaited()
