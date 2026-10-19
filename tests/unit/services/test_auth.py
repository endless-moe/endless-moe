from dataclasses import dataclass
from datetime import timedelta
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.models import User
from endless_moe.services import auth as auth_service
from endless_moe.services.auth import AuthService, RegistrationInvalid
from endless_moe.services.rate_limits import RateLimited, rate_limit_key
from endless_moe.services.users import UsernameTaken

PASSWORD = "mai waifu"
CLIENT_HOST = "2001:db8::7"
CLIENT_NETWORK = "2001:db8::/64"

_PATCHED = (
    "username_is_taken",
    "hash_secret",
    "create_user",
    "authenticate",
    "get_user",
    "create_login_session",
    "delete_login_session",
    "login_session_user_id",
    "count_attempt",
    "attempt_count",
    "extend_window",
    "retry_after",
)


@dataclass
class Calls:
    """The functions `AuthService` calls, each replaced by an autospecced mock."""

    username_is_taken: MagicMock
    hash_secret: MagicMock
    create_user: MagicMock
    authenticate: MagicMock
    get_user: MagicMock
    create_login_session: MagicMock
    delete_login_session: MagicMock
    login_session_user_id: MagicMock
    count_attempt: MagicMock
    attempt_count: MagicMock
    extend_window: MagicMock
    retry_after: MagicMock


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {name: create_autospec(getattr(auth_service, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(auth_service, name, mock)
    calls = Calls(**mocks)
    # autospec returns a MagicMock by default; each test sees a plain "nothing found" world
    calls.username_is_taken.return_value = False
    calls.hash_secret.return_value = "hashed"
    calls.create_user.return_value = User(id=7, username="MyUser", password_hash="hashed")
    calls.authenticate.return_value = None
    calls.get_user.return_value = None
    calls.create_login_session.return_value = "new-token"
    calls.delete_login_session.return_value = None
    calls.login_session_user_id.return_value = None
    calls.count_attempt.return_value = 1
    calls.attempt_count.return_value = 0
    calls.extend_window.return_value = None
    calls.retry_after.return_value = timedelta(minutes=5)
    return calls


@pytest.fixture
def redis() -> MagicMock:
    # only passed through to the mocked session functions; autospec on Redis costs ~0.1s
    return MagicMock(spec=Redis)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        database_url="",
        redis_url="",
        login_ip_limit=20,
        login_failure_limit=6,
        login_failure_lockout_minutes=360,
        login_username_failure_limit=100,
        register_ip_limit=5,
    )


@pytest.fixture
def auth(session: MagicMock, redis: MagicMock, settings: Settings) -> AuthService:
    return AuthService(cast(AsyncSession, session), cast(Redis, redis), settings)


async def _register(
    auth: AuthService,
    username: str = "MyUser",
    password: str = PASSWORD,
    password_confirm: str | None = None,
) -> User:
    return await auth.register(
        username=username,
        password=password,
        password_confirm=password if password_confirm is None else password_confirm,
        client_host=CLIENT_HOST,
    )


async def test_register_creates_and_commits(
    auth: AuthService, session: MagicMock, calls: Calls
) -> None:
    user = await _register(auth)

    assert user is calls.create_user.return_value
    calls.hash_secret.assert_awaited_once_with(PASSWORD)
    calls.create_user.assert_awaited_once_with(session, username="MyUser", password_hash="hashed")
    session.commit.assert_awaited_once()


async def test_register_strips_username_not_password(auth: AuthService, calls: Calls) -> None:
    await _register(auth, username="\u3000 MyUser\u00a0", password=f" {PASSWORD} ")

    calls.username_is_taken.assert_awaited_once()
    assert calls.create_user.await_args is not None
    assert calls.create_user.await_args.kwargs["username"] == "MyUser"
    calls.hash_secret.assert_awaited_once_with(f" {PASSWORD} ")


# decomposed accent + fullwidth vs plain: look identical, so must match; both directions so
# each field's normalization is exercised
_UNNORMALIZED = "cafe\u0301 \uff50\uff41\uff53\uff53"
_NORMALIZED = "caf\u00e9 pass"


@pytest.mark.parametrize(
    ("password", "password_confirm"),
    [(_UNNORMALIZED, _NORMALIZED), (_NORMALIZED, _UNNORMALIZED)],
)
async def test_password_normalized_before_compare_and_hash(
    auth: AuthService, calls: Calls, password: str, password_confirm: str
) -> None:
    await _register(auth, password=password, password_confirm=password_confirm)

    calls.hash_secret.assert_awaited_once_with(_NORMALIZED)


async def test_control_characters_allowed_in_password(auth: AuthService, calls: Calls) -> None:
    await _register(auth, password="pass\x00word")

    calls.hash_secret.assert_awaited_once_with("pass\x00word")


@pytest.mark.parametrize(
    ("fields", "field", "message"),
    [
        ({"username": "my user"}, "username", "Usernames must be"),
        ({"password": "short", "password_confirm": "short"}, "password", "at least 8 characters"),
        ({"password_confirm": "something else"}, "password_confirm", "Passwords don't match."),
    ],
)
async def test_invalid_input_refused(
    auth: AuthService,
    session: MagicMock,
    calls: Calls,
    fields: dict[str, str],
    field: str,
    message: str,
) -> None:
    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth, **fields)

    assert set(raised.value.errors) == {field}
    assert message in raised.value.errors[field]
    calls.hash_secret.assert_not_awaited()
    calls.create_user.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_register_reports_every_field(auth: AuthService, calls: Calls) -> None:
    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth, username=" my user ", password="short", password_confirm="other")

    assert raised.value.username == "my user"
    assert set(raised.value.errors) == {"username", "password", "password_confirm"}


async def test_invalid_input_skips_taken_check(auth: AuthService, calls: Calls) -> None:
    with pytest.raises(RegistrationInvalid):
        await _register(auth, username="my user")

    calls.username_is_taken.assert_not_awaited()


async def test_taken_username_skips_hashing(
    auth: AuthService, session: MagicMock, calls: Calls
) -> None:
    calls.username_is_taken.return_value = True

    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth)

    assert raised.value.errors == {"username": "The username MyUser is already taken."}
    calls.username_is_taken.assert_awaited_once_with(session, "MyUser")
    calls.hash_secret.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_taken_username_race_refused(
    auth: AuthService, session: MagicMock, calls: Calls
) -> None:
    # pre-check passed, then the unique index refused the insert
    calls.create_user.side_effect = UsernameTaken("MyUser")

    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth)

    assert raised.value.errors == {"username": "The username MyUser is already taken."}
    session.commit.assert_not_awaited()


async def test_register_counts_client_attempt(
    auth: AuthService, redis: MagicMock, calls: Calls
) -> None:
    await _register(auth)

    calls.count_attempt.assert_awaited_once_with(redis, rate_limit_key("register", CLIENT_NETWORK))


async def test_register_counts_refused_attempt(auth: AuthService, calls: Calls) -> None:
    with pytest.raises(RegistrationInvalid):
        await _register(auth, username="my user")

    calls.count_attempt.assert_awaited_once()


async def test_register_at_limit_allowed(auth: AuthService, calls: Calls) -> None:
    calls.count_attempt.return_value = 5

    await _register(auth)

    calls.create_user.assert_awaited_once()


async def test_register_over_limit_refused(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: Calls
) -> None:
    calls.count_attempt.return_value = 6

    with pytest.raises(RateLimited) as raised:
        await _register(auth)

    assert raised.value.retry_after == timedelta(minutes=5)
    calls.retry_after.assert_awaited_once_with(redis, rate_limit_key("register", CLIENT_NETWORK))
    calls.username_is_taken.assert_not_awaited()
    calls.hash_secret.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.fixture
def account(calls: Calls) -> User:
    user = User(id=7, username="MyUser", password_hash="x")
    calls.authenticate.return_value = user
    return user


async def test_log_in_returns_new_token(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: Calls, account: User
) -> None:
    token = await auth.log_in(
        username="  myuser ", password=PASSWORD, old_token=None, client_host=CLIENT_HOST
    )

    assert token == "new-token"
    calls.authenticate.assert_awaited_once_with(session, username="myuser", password=PASSWORD)
    calls.create_login_session.assert_awaited_once_with(redis, account.id)
    calls.delete_login_session.assert_not_awaited()
    # persists a rehash from authenticate
    session.commit.assert_awaited_once()


async def test_log_in_ends_old_session(
    auth: AuthService, redis: MagicMock, calls: Calls, account: User
) -> None:
    await auth.log_in(
        username="MyUser", password=PASSWORD, old_token="old-token", client_host=CLIENT_HOST
    )

    calls.delete_login_session.assert_awaited_once_with(redis, "old-token")


async def test_log_in_failure_changes_nothing(
    auth: AuthService, session: MagicMock, calls: Calls
) -> None:
    token = await auth.log_in(
        username="MyUser", password="wrong", old_token="old-token", client_host=CLIENT_HOST
    )

    assert token is None
    calls.delete_login_session.assert_not_awaited()
    calls.create_login_session.assert_not_awaited()
    session.commit.assert_not_awaited()


_LOGIN_KEY = rate_limit_key("login", CLIENT_NETWORK)
_CLIENT_FAILURES = rate_limit_key("login-failure", f"{CLIENT_NETWORK}\nmyuser")
_USERNAME_FAILURES = rate_limit_key("login-failure-username", "myuser")


async def _log_in(auth: AuthService, username: str = "MyUser", password: str = PASSWORD) -> None:
    await auth.log_in(username=username, password=password, old_token=None, client_host=CLIENT_HOST)


async def test_log_in_counts_client_attempt(
    auth: AuthService, redis: MagicMock, calls: Calls, account: User
) -> None:
    await _log_in(auth)

    calls.count_attempt.assert_awaited_once_with(redis, _LOGIN_KEY)


async def test_log_in_checks_both_failure_counts(
    auth: AuthService, redis: MagicMock, calls: Calls, account: User
) -> None:
    await _log_in(auth, username="  MYUSER ")

    assert calls.attempt_count.await_args_list == [
        call(redis, _CLIENT_FAILURES),
        call(redis, _USERNAME_FAILURES),
    ]


async def test_log_in_failure_counts_per_client_and_username(
    auth: AuthService, redis: MagicMock, calls: Calls
) -> None:
    await _log_in(auth, username="  MYUSER ", password="wrong")

    assert calls.count_attempt.await_args_list == [
        call(redis, _LOGIN_KEY),
        call(redis, _CLIENT_FAILURES),
        call(redis, _USERNAME_FAILURES),
    ]
    calls.extend_window.assert_not_awaited()


async def test_log_in_failure_reaching_limit_locks_out(
    auth: AuthService, redis: MagicMock, calls: Calls
) -> None:
    calls.count_attempt.return_value = 6

    await _log_in(auth, password="wrong")

    calls.extend_window.assert_awaited_once_with(redis, _CLIENT_FAILURES, timedelta(hours=6))


async def test_log_in_success_not_counted_as_failure(
    auth: AuthService, redis: MagicMock, calls: Calls, account: User
) -> None:
    await _log_in(auth)

    calls.count_attempt.assert_awaited_once_with(redis, _LOGIN_KEY)
    calls.extend_window.assert_not_awaited()


async def test_log_in_client_over_limit_refused(
    auth: AuthService, redis: MagicMock, calls: Calls, account: User
) -> None:
    calls.count_attempt.return_value = 21

    with pytest.raises(RateLimited) as raised:
        await _log_in(auth)

    assert raised.value.retry_after == timedelta(minutes=5)
    calls.retry_after.assert_awaited_once_with(redis, _LOGIN_KEY)
    calls.authenticate.assert_not_awaited()


async def test_log_in_client_at_limit_allowed(
    auth: AuthService, calls: Calls, account: User
) -> None:
    calls.count_attempt.return_value = 20

    await _log_in(auth)

    calls.authenticate.assert_awaited_once()


@pytest.mark.parametrize(
    ("counts", "key"),
    [([6, 0], _CLIENT_FAILURES), ([0, 100], _USERNAME_FAILURES)],
    ids=["client", "username"],
)
async def test_log_in_at_failure_limit_refused(
    auth: AuthService,
    session: MagicMock,
    redis: MagicMock,
    calls: Calls,
    account: User,
    counts: list[int],
    key: str,
) -> None:
    # refused even with the right password, so guessing can't continue past the limit
    calls.attempt_count.side_effect = counts

    with pytest.raises(RateLimited):
        await _log_in(auth)

    calls.retry_after.assert_awaited_once_with(redis, key)
    calls.authenticate.assert_not_awaited()
    calls.create_login_session.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_log_in_below_failure_limits_allowed(
    auth: AuthService, calls: Calls, account: User
) -> None:
    calls.attempt_count.side_effect = [5, 99]

    await _log_in(auth)

    calls.authenticate.assert_awaited_once()


async def test_log_out_ends_session(auth: AuthService, redis: MagicMock, calls: Calls) -> None:
    await auth.log_out("token")

    calls.delete_login_session.assert_awaited_once_with(redis, "token")


async def test_log_out_without_token(auth: AuthService, calls: Calls) -> None:
    await auth.log_out(None)

    calls.delete_login_session.assert_not_awaited()


async def test_current_user(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: Calls
) -> None:
    user = User(id=7, username="MyUser", password_hash="x")
    calls.login_session_user_id.return_value = user.id
    calls.get_user.return_value = user

    assert await auth.current_user("token") is user
    calls.login_session_user_id.assert_awaited_once_with(redis, "token")
    calls.get_user.assert_awaited_once_with(session, user.id)


async def test_current_user_without_token(auth: AuthService, calls: Calls) -> None:
    assert await auth.current_user(None) is None
    calls.login_session_user_id.assert_not_awaited()


async def test_current_user_unknown_token(auth: AuthService, calls: Calls) -> None:
    assert await auth.current_user("not-a-real-token") is None
    calls.get_user.assert_not_awaited()


async def test_current_user_deleted(auth: AuthService, calls: Calls) -> None:
    # session outlived its user
    calls.login_session_user_id.return_value = 7

    assert await auth.current_user("token") is None
