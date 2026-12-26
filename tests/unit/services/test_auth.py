from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import ANY, MagicMock, call, create_autospec

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.connectors.mail import Mailer, MailFailed
from endless_moe.data.rate_limits import RateLimited, rate_limit_key
from endless_moe.data.users import UsernameTaken
from endless_moe.models import InviteCode, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.viewer import Viewer
from endless_moe.services import auth as auth_service
from endless_moe.services.auth import (
    INVITE_CODE_INVALID,
    AuthService,
    PasswordChangeInvalid,
    Registration,
    RegistrationInvalid,
)
from endless_moe.services.recovery import INVALID_EMAIL, PASSWORDS_DIFFER
from endless_moe.services.users import WRONG_PASSWORD

PASSWORD = "mai waifu"
INVITE_CODE = "ABCDE-FGHJK-MNPQR"
ORIGIN = Origin("2001:db8::7", "UA")
CLIENT_NETWORK = "2001:db8::/64"
EMAIL = "Me@Example.com"

_PATCHED = (
    "username_is_taken",
    "hash_secret",
    "create_user",
    "subscribe_to_all_groups",
    "invite_code_is_live",
    "lock_live_invite_code",
    "mark_invite_code_used",
    "lock_user",
    "authenticate",
    "load_viewer",
    "get_user_by_username",
    "record_audit_event",
    "create_login_session",
    "delete_login_session",
    "login_session_user_id",
    "count_attempt",
    "attempt_count",
    "extend_window",
    "retry_after",
    "send_email_confirmation",
    "clear_attempts",
    "end_other_login_sessions",
    "cancel_password_reset",
    "cancel_email_confirmation",
)


@dataclass
class Calls:
    """The functions `AuthService` calls, each replaced by an autospecced mock."""

    username_is_taken: MagicMock
    hash_secret: MagicMock
    create_user: MagicMock
    subscribe_to_all_groups: MagicMock
    invite_code_is_live: MagicMock
    lock_live_invite_code: MagicMock
    mark_invite_code_used: MagicMock
    lock_user: MagicMock
    authenticate: MagicMock
    load_viewer: MagicMock
    get_user_by_username: MagicMock
    record_audit_event: MagicMock
    create_login_session: MagicMock
    delete_login_session: MagicMock
    login_session_user_id: MagicMock
    count_attempt: MagicMock
    attempt_count: MagicMock
    extend_window: MagicMock
    retry_after: MagicMock
    send_email_confirmation: MagicMock
    clear_attempts: MagicMock
    end_other_login_sessions: MagicMock
    cancel_password_reset: MagicMock
    cancel_email_confirmation: MagicMock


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
    calls.subscribe_to_all_groups.return_value = None
    calls.invite_code_is_live.return_value = True
    calls.lock_live_invite_code.return_value = InviteCode(id=1, code="ABCDEFGHJKMNPQR", user_id=3)
    calls.mark_invite_code_used.return_value = None
    calls.lock_user.return_value = User(id=3, is_admin=False, invites_available=2)
    calls.authenticate.return_value = None
    calls.load_viewer.return_value = None
    calls.get_user_by_username.return_value = None
    calls.record_audit_event.return_value = None
    calls.create_login_session.return_value = "new-token"
    calls.delete_login_session.return_value = None
    calls.login_session_user_id.return_value = None
    calls.count_attempt.return_value = 1
    calls.attempt_count.return_value = 0
    calls.extend_window.return_value = None
    calls.retry_after.return_value = timedelta(minutes=5)
    calls.send_email_confirmation.return_value = None
    calls.clear_attempts.return_value = None
    calls.end_other_login_sessions.return_value = None
    calls.cancel_password_reset.return_value = None
    calls.cancel_email_confirmation.return_value = None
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
def mailer() -> MagicMock:
    # only passed through to the mocked send_email_confirmation
    return MagicMock(spec=Mailer)


@pytest.fixture
def auth(
    session: MagicMock, redis: MagicMock, settings: Settings, mailer: MagicMock
) -> AuthService:
    return AuthService(
        cast(AsyncSession, session), cast(Redis, redis), settings, cast(Mailer, mailer)
    )


async def _register(
    auth: AuthService,
    username: str = "MyUser",
    password: str = PASSWORD,
    password_confirm: str | None = None,
    invite_code: str = INVITE_CODE,
    email: str = "",
    email_note: str = "",
) -> Registration:
    return await auth.register(
        invite_code=invite_code,
        username=username,
        password=password,
        password_confirm=password if password_confirm is None else password_confirm,
        email=email,
        email_note=email_note,
        origin=ORIGIN,
    )


async def test_register_creates_and_commits(
    auth: AuthService, session: MagicMock, calls: Calls
) -> None:
    user = (await _register(auth)).user

    assert user is calls.create_user.return_value
    calls.hash_secret.assert_awaited_once_with(PASSWORD)
    calls.create_user.assert_awaited_once_with(session, username="MyUser", password_hash="hashed")
    session.commit.assert_awaited_once()


async def test_register_subscribes_to_all_groups(
    auth: AuthService, session: MagicMock, calls: Calls
) -> None:
    order = MagicMock()
    order.attach_mock(calls.subscribe_to_all_groups, "subscribe")
    order.attach_mock(session.commit, "commit")

    await _register(auth)

    assert order.mock_calls == [call.subscribe(session, user_id=7, at=ANY), call.commit()]
    assert calls.subscribe_to_all_groups.await_args is not None
    assert calls.subscribe_to_all_groups.await_args.kwargs["at"].tzinfo is not None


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


async def test_register_redeems_code(auth: AuthService, session: MagicMock, calls: Calls) -> None:
    user = (await _register(auth)).user

    calls.invite_code_is_live.assert_awaited_once_with(
        session, code="ABCDEFGHJKMNPQR", expiry=timedelta(days=10)
    )
    calls.lock_live_invite_code.assert_awaited_once_with(
        session, code="ABCDEFGHJKMNPQR", expiry=timedelta(days=10)
    )
    calls.mark_invite_code_used.assert_called_once_with(
        calls.lock_live_invite_code.return_value, user=user
    )
    calls.lock_user.assert_awaited_once_with(session, 3)
    assert calls.lock_user.return_value.invites_available == 1
    session.commit.assert_awaited_once()


async def test_register_admin_code_keeps_allowance(auth: AuthService, calls: Calls) -> None:
    calls.lock_user.return_value = User(id=3, is_admin=True, invites_available=0)

    await _register(auth)

    assert calls.lock_user.return_value.invites_available == 0


async def test_register_allowance_floored(auth: AuthService, calls: Calls) -> None:
    calls.lock_user.return_value = User(id=3, is_admin=False, invites_available=0)

    await _register(auth)

    assert calls.lock_user.return_value.invites_available == 0


async def test_register_invalid_code_hides_other_errors(
    auth: AuthService, session: MagicMock, calls: Calls
) -> None:
    calls.invite_code_is_live.return_value = False

    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth, username="x", password="short", password_confirm="other")

    assert raised.value.errors == {"invite_code": INVITE_CODE_INVALID}
    calls.username_is_taken.assert_not_awaited()
    calls.hash_secret.assert_not_awaited()
    calls.lock_live_invite_code.assert_not_awaited()
    calls.create_user.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("invite_code", ["", "nope", "ABCDE\x00FGHJK"])
async def test_register_malformed_code_skips_query(
    auth: AuthService, calls: Calls, invite_code: str
) -> None:
    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth, invite_code=invite_code)

    assert raised.value.errors == {"invite_code": INVITE_CODE_INVALID}
    calls.invite_code_is_live.assert_not_awaited()
    calls.lock_live_invite_code.assert_not_awaited()


async def test_register_invalid_code_echoed_stripped(auth: AuthService, calls: Calls) -> None:
    calls.invite_code_is_live.return_value = False

    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth, invite_code=" bad ")

    assert raised.value.invite_code == "bad"


async def test_register_valid_code_echoed_stripped(auth: AuthService, calls: Calls) -> None:
    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth, username="my user", invite_code=f" {INVITE_CODE} ")

    assert raised.value.invite_code == INVITE_CODE


async def test_register_rate_limit_before_code(auth: AuthService, calls: Calls) -> None:
    calls.count_attempt.return_value = 6

    with pytest.raises(RateLimited):
        await _register(auth)

    calls.invite_code_is_live.assert_not_awaited()


async def test_register_taken_after_code(
    auth: AuthService, session: MagicMock, calls: Calls
) -> None:
    calls.username_is_taken.return_value = True

    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth)

    assert set(raised.value.errors) == {"username"}
    calls.invite_code_is_live.assert_awaited_once()
    calls.lock_live_invite_code.assert_not_awaited()
    calls.mark_invite_code_used.assert_not_called()
    session.commit.assert_not_awaited()


async def test_register_locks_code_after_hashing(
    auth: AuthService, session: MagicMock, calls: Calls
) -> None:
    order = MagicMock()
    order.attach_mock(calls.invite_code_is_live, "is_live")
    order.attach_mock(calls.hash_secret, "hash")
    order.attach_mock(calls.lock_live_invite_code, "lock")
    order.attach_mock(calls.create_user, "create")

    await _register(auth)

    expiry = timedelta(days=10)
    assert order.mock_calls == [
        call.is_live(session, code="ABCDEFGHJKMNPQR", expiry=expiry),
        call.hash(PASSWORD),
        call.lock(session, code="ABCDEFGHJKMNPQR", expiry=expiry),
        call.create(session, username="MyUser", password_hash="hashed"),
    ]


async def test_register_code_gone_by_lock(
    auth: AuthService, session: MagicMock, calls: Calls
) -> None:
    calls.lock_live_invite_code.return_value = None

    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth)

    assert raised.value.errors == {"invite_code": INVITE_CODE_INVALID}
    assert raised.value.username == "MyUser"
    calls.create_user.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_register_records_event(auth: AuthService, session: MagicMock, calls: Calls) -> None:
    order = MagicMock()
    order.attach_mock(calls.mark_invite_code_used, "mark_used")
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    user = (await _register(auth)).user

    assert order.mock_calls == [
        call.mark_used(calls.lock_live_invite_code.return_value, user=user),
        call.record(
            session,
            action=AuditAction.REGISTER,
            origin=ORIGIN,
            actor_id=7,
            target_user_id=3,
            details={"invite_code": "ABCDEFGHJKMNPQR"},
        ),
        call.commit(),
    ]


async def test_register_invalid_records_nothing(auth: AuthService, calls: Calls) -> None:
    with pytest.raises(RegistrationInvalid):
        await _register(auth, username="my user")

    calls.record_audit_event.assert_not_called()


async def test_register_rate_limited_records_nothing(auth: AuthService, calls: Calls) -> None:
    calls.count_attempt.return_value = 6

    with pytest.raises(RateLimited):
        await _register(auth)

    calls.record_audit_event.assert_not_called()


async def test_register_username_race_records_nothing(auth: AuthService, calls: Calls) -> None:
    calls.create_user.side_effect = UsernameTaken("MyUser")

    with pytest.raises(RegistrationInvalid):
        await _register(auth)

    calls.record_audit_event.assert_not_called()


async def test_register_code_gone_records_nothing(auth: AuthService, calls: Calls) -> None:
    calls.lock_live_invite_code.return_value = None

    with pytest.raises(RegistrationInvalid):
        await _register(auth)

    calls.record_audit_event.assert_not_called()


async def test_register_with_email(
    auth: AuthService,
    session: MagicMock,
    redis: MagicMock,
    settings: Settings,
    mailer: MagicMock,
    calls: Calls,
) -> None:
    order = MagicMock()
    order.attach_mock(session.commit, "commit")
    order.attach_mock(calls.send_email_confirmation, "send")

    registration = await _register(auth, email=f" {EMAIL} ", email_note=" work gmail ")

    assert registration == Registration(calls.create_user.return_value, True)
    assert order.mock_calls == [
        call.commit(),
        call.send(
            redis,
            mailer,
            settings,
            user_id=7,
            username="MyUser",
            email=f" {EMAIL} ",
            note="work gmail",
        ),
    ]


async def test_register_without_email(auth: AuthService, calls: Calls) -> None:
    registration = await _register(auth, email="  ", email_note="work gmail")

    assert registration == Registration(calls.create_user.return_value, None)
    calls.send_email_confirmation.assert_not_awaited()


async def test_register_event_has_no_email(auth: AuthService, calls: Calls) -> None:
    await _register(auth, email=EMAIL)

    assert calls.record_audit_event.call_args is not None
    assert calls.record_audit_event.call_args.kwargs["details"] == {
        "invite_code": "ABCDEFGHJKMNPQR"
    }


@pytest.mark.parametrize(
    ("fields", "field", "message"),
    [
        ({"email": "not-an-email"}, "email", INVALID_EMAIL),
        ({"email": EMAIL, "email_note": "a" * 101}, "email_note", "at most 100 characters"),
        ({"email": EMAIL, "email_note": "work\x00"}, "email_note", "control characters"),
    ],
)
async def test_register_invalid_email(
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
    calls.username_is_taken.assert_not_awaited()
    calls.hash_secret.assert_not_awaited()
    calls.create_user.assert_not_awaited()
    calls.send_email_confirmation.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_register_email_errors_with_other_fields(auth: AuthService, calls: Calls) -> None:
    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth, username="my user", email="nope", email_note="a" * 101)

    assert set(raised.value.errors) == {"username", "email", "email_note"}


async def test_register_invalid_carries_note_not_email(auth: AuthService, calls: Calls) -> None:
    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth, username="my user", email=EMAIL, email_note=" work gmail ")

    assert raised.value.email_note == "work gmail"
    assert EMAIL not in repr(vars(raised.value))
    assert EMAIL not in str(raised.value)


async def test_register_invalid_code_carries_note(auth: AuthService, calls: Calls) -> None:
    calls.invite_code_is_live.return_value = False

    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth, email="nope", email_note=" work gmail ")

    assert raised.value.errors == {"invite_code": INVITE_CODE_INVALID}
    assert raised.value.email_note == "work gmail"


async def test_register_mail_failed_still_registers(
    auth: AuthService, session: MagicMock, calls: Calls, caplog: pytest.LogCaptureFixture
) -> None:
    calls.send_email_confirmation.side_effect = MailFailed()

    registration = await _register(auth, email=EMAIL)

    assert registration == Registration(calls.create_user.return_value, False)
    session.commit.assert_awaited_once()
    assert "confirm mail not sent" in caplog.text
    assert EMAIL.lower() not in caplog.text.lower()


@pytest.fixture
def account(calls: Calls) -> User:
    user = User(id=7, username="MyUser", password_hash="x")
    calls.authenticate.return_value = user
    return user


async def test_log_in_returns_new_token(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: Calls, account: User
) -> None:
    token = await auth.log_in(
        username="  myuser ", password=PASSWORD, old_token=None, origin=ORIGIN
    )

    assert token == "new-token"
    calls.authenticate.assert_awaited_once_with(session, username="myuser", password=PASSWORD)
    calls.create_login_session.assert_awaited_once_with(redis, account.id)
    calls.delete_login_session.assert_not_awaited()
    # the audit row, and any rehash from authenticate
    session.commit.assert_awaited_once()


async def test_log_in_ends_old_session(
    auth: AuthService, redis: MagicMock, calls: Calls, account: User
) -> None:
    await auth.log_in(username="MyUser", password=PASSWORD, old_token="old-token", origin=ORIGIN)

    calls.delete_login_session.assert_awaited_once_with(redis, "old-token")


async def test_log_in_failure_keeps_sessions(auth: AuthService, calls: Calls) -> None:
    token = await auth.log_in(
        username="MyUser", password="wrong", old_token="old-token", origin=ORIGIN
    )

    assert token is None
    calls.delete_login_session.assert_not_awaited()
    calls.create_login_session.assert_not_awaited()


_LOGIN_KEY = rate_limit_key("login", CLIENT_NETWORK)
_CLIENT_FAILURES = rate_limit_key("login-failure", f"{CLIENT_NETWORK}\nmyuser")
_USERNAME_FAILURES = rate_limit_key("login-failure-username", "myuser")


async def _log_in(auth: AuthService, username: str = "MyUser", password: str = PASSWORD) -> None:
    await auth.log_in(username=username, password=password, old_token=None, origin=ORIGIN)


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


async def test_log_in_records_event(
    auth: AuthService, session: MagicMock, calls: Calls, account: User
) -> None:
    order = MagicMock()
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    await _log_in(auth)

    assert order.mock_calls == [
        call.record(session, action=AuditAction.LOGIN, origin=ORIGIN, actor_id=7),
        call.commit(),
    ]


async def test_log_in_failure_records_event(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: Calls
) -> None:
    calls.get_user_by_username.return_value = User(id=7, username="MyUser")
    order = MagicMock()
    order.attach_mock(calls.count_attempt, "count_attempt")
    order.attach_mock(calls.get_user_by_username, "lookup")
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    await _log_in(auth, username="  MyUser ", password="wrong")

    assert order.mock_calls == [
        call.count_attempt(redis, _LOGIN_KEY),
        call.count_attempt(redis, _CLIENT_FAILURES),
        call.count_attempt(redis, _USERNAME_FAILURES),
        call.lookup(session, "MyUser"),
        call.record(
            session,
            action=AuditAction.LOGIN_FAILED,
            origin=ORIGIN,
            actor_id=7,
            attempted_username="MyUser",
        ),
        call.commit(),
    ]


async def test_log_in_failure_unknown_username(
    auth: AuthService, session: MagicMock, calls: Calls
) -> None:
    await _log_in(auth, username="Nobody", password="wrong")

    calls.record_audit_event.assert_called_once_with(
        session,
        action=AuditAction.LOGIN_FAILED,
        origin=ORIGIN,
        actor_id=None,
        attempted_username="Nobody",
    )
    session.commit.assert_awaited_once()


async def test_log_in_rate_limited_records_nothing(
    auth: AuthService, session: MagicMock, calls: Calls
) -> None:
    calls.count_attempt.return_value = 21

    with pytest.raises(RateLimited):
        await _log_in(auth)

    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_log_out_ends_session(auth: AuthService, redis: MagicMock, calls: Calls) -> None:
    await auth.log_out("token", ORIGIN)

    calls.delete_login_session.assert_awaited_once_with(redis, "token")


async def test_log_out_without_token(auth: AuthService, session: MagicMock, calls: Calls) -> None:
    await auth.log_out(None, ORIGIN)

    calls.login_session_user_id.assert_not_awaited()
    calls.delete_login_session.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_log_out_records_event(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: Calls
) -> None:
    calls.login_session_user_id.return_value = 7
    order = MagicMock()
    order.attach_mock(calls.login_session_user_id, "user_id")
    order.attach_mock(calls.delete_login_session, "delete")
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    await auth.log_out("token", ORIGIN)

    assert order.mock_calls == [
        call.user_id(redis, "token"),
        call.delete(redis, "token"),
        call.record(session, action=AuditAction.LOGOUT, origin=ORIGIN, actor_id=7),
        call.commit(),
    ]


async def test_log_out_unknown_session(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: Calls
) -> None:
    await auth.log_out("token", ORIGIN)

    calls.delete_login_session.assert_awaited_once_with(redis, "token")
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_current_user(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: Calls
) -> None:
    # read per request, so a grant or ban change applies to an existing login
    viewer = Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None)
    calls.login_session_user_id.return_value = viewer.id
    calls.load_viewer.return_value = viewer

    before = datetime.now(UTC)
    assert await auth.current_user("token") is viewer
    after = datetime.now(UTC)
    calls.login_session_user_id.assert_awaited_once_with(redis, "token")
    calls.load_viewer.assert_awaited_once_with(session, 7, ANY)
    assert calls.load_viewer.await_args is not None
    now = calls.load_viewer.await_args.args[2]
    assert now.tzinfo is UTC
    assert before <= now <= after


async def test_current_user_without_token(auth: AuthService, calls: Calls) -> None:
    assert await auth.current_user(None) is None
    calls.login_session_user_id.assert_not_awaited()


async def test_current_user_unknown_token(auth: AuthService, calls: Calls) -> None:
    assert await auth.current_user("not-a-real-token") is None
    calls.load_viewer.assert_not_awaited()


async def test_current_user_deleted(auth: AuthService, calls: Calls) -> None:
    # session outlived its user
    calls.login_session_user_id.return_value = 7

    assert await auth.current_user("token") is None


NEW_PASSWORD = "mai new waifu"
REAUTH_KEY = rate_limit_key("reauth-failure", "7")


def _member() -> User:
    return User(id=7, username="MyUser", password_hash="hashed")


async def _change_password(
    auth: AuthService,
    *,
    viewer: Viewer | None = None,
    current_password: str = PASSWORD,
    password: str = NEW_PASSWORD,
    password_confirm: str | None = None,
    end_other_sessions: bool = False,
    old_token: str | None = "old-token",
) -> str:
    return await auth.change_password(
        actor=(
            Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None)
            if viewer is None
            else viewer
        ),
        current_password=current_password,
        password=password,
        password_confirm=password if password_confirm is None else password_confirm,
        end_other_sessions=end_other_sessions,
        old_token=old_token,
        origin=ORIGIN,
    )


@pytest.fixture
def changing(calls: Calls) -> User:
    """Set up a successful password change; return the user `lock_user` returns."""
    calls.authenticate.return_value = _member()
    calls.hash_secret.return_value = "new-hash"
    locked = _member()
    calls.lock_user.return_value = locked
    return locked


async def test_change_password_limit_checked_first(
    auth: AuthService, redis: MagicMock, calls: Calls
) -> None:
    calls.attempt_count.return_value = 6

    with pytest.raises(RateLimited) as caught:
        await _change_password(auth, password="short", password_confirm="other")

    assert caught.value.retry_after == timedelta(minutes=5)
    calls.attempt_count.assert_awaited_once_with(redis, REAUTH_KEY)
    calls.retry_after.assert_awaited_once_with(redis, REAUTH_KEY)
    calls.authenticate.assert_not_awaited()
    calls.hash_secret.assert_not_awaited()


async def test_change_password_below_limit_allowed(
    auth: AuthService, calls: Calls, changing: User
) -> None:
    calls.attempt_count.return_value = 5

    assert await _change_password(auth) == "new-token"


async def test_change_password_invalid_before_authenticate(auth: AuthService, calls: Calls) -> None:
    with pytest.raises(PasswordChangeInvalid) as caught:
        await _change_password(auth, password="short", password_confirm="other")

    assert set(caught.value.errors) == {"password", "password_confirm"}
    assert caught.value.errors["password_confirm"] == PASSWORDS_DIFFER
    calls.authenticate.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()


async def test_change_password_confirm_normalized(
    auth: AuthService, calls: Calls, changing: User
) -> None:
    # U+FB01 LATIN SMALL LIGATURE FI normalizes to "fi" under NFKC
    await _change_password(auth, password="mai fine waifu", password_confirm="mai \ufb01ne waifu")

    calls.hash_secret.assert_awaited_once_with("mai fine waifu")


async def test_change_password_wrong_current_counts_failure(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: Calls
) -> None:
    with pytest.raises(PasswordChangeInvalid) as caught:
        await _change_password(auth, current_password="wrong")

    assert caught.value.errors == {"current_password": WRONG_PASSWORD}
    calls.authenticate.assert_awaited_once_with(session, username="MyUser", password="wrong")
    calls.count_attempt.assert_awaited_once_with(redis, REAUTH_KEY)
    calls.hash_secret.assert_not_awaited()
    session.commit.assert_not_awaited()
    calls.delete_login_session.assert_not_awaited()
    calls.create_login_session.assert_not_awaited()


async def test_change_password_same_as_current_allowed(
    auth: AuthService, calls: Calls, changing: User
) -> None:
    assert await _change_password(auth, password=PASSWORD) == "new-token"
    calls.hash_secret.assert_awaited_once_with(PASSWORD)


async def test_change_password_success_order(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: Calls, changing: User
) -> None:
    order = MagicMock()
    order.attach_mock(calls.hash_secret, "hash")
    order.attach_mock(calls.lock_user, "lock")
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")
    order.attach_mock(calls.delete_login_session, "delete_session")
    order.attach_mock(calls.create_login_session, "create_session")
    order.attach_mock(calls.clear_attempts, "clear")
    order.attach_mock(calls.cancel_password_reset, "cancel_reset")
    order.attach_mock(calls.cancel_email_confirmation, "cancel_email")

    token = await _change_password(auth)

    assert token == "new-token"
    assert changing.password_hash == "new-hash"
    assert order.mock_calls == [
        call.hash(NEW_PASSWORD),
        call.lock(session, 7),
        call.record(
            session,
            action=AuditAction.PASSWORD_CHANGED,
            origin=ORIGIN,
            actor_id=7,
            details={"other_sessions_ended": False},
        ),
        call.commit(),
        call.delete_session(redis, "old-token"),
        call.create_session(redis, 7),
        call.clear(
            redis,
            rate_limit_key("login-failure-username", "myuser"),
            rate_limit_key("login-failure", f"{CLIENT_NETWORK}\nmyuser"),
        ),
        call.cancel_reset(redis, 7),
        call.cancel_email(redis, 7),
    ]
    calls.end_other_login_sessions.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()


async def test_change_password_ends_others_keeping_new_token(
    auth: AuthService, redis: MagicMock, calls: Calls, changing: User
) -> None:
    order = MagicMock()
    order.attach_mock(calls.delete_login_session, "delete_session")
    order.attach_mock(calls.create_login_session, "create_session")
    order.attach_mock(calls.end_other_login_sessions, "end_others")

    token = await _change_password(auth, end_other_sessions=True)

    assert order.mock_calls == [
        call.delete_session(redis, "old-token"),
        call.create_session(redis, 7),
        call.end_others(redis, 7, keep_token=token),
    ]
    assert calls.record_audit_event.call_args.kwargs["details"] == {"other_sessions_ended": True}


async def test_change_password_without_old_token(
    auth: AuthService, calls: Calls, changing: User
) -> None:
    await _change_password(auth, old_token=None)

    calls.delete_login_session.assert_not_awaited()
    calls.create_login_session.assert_awaited_once()


async def test_change_password_deleted_user(
    auth: AuthService, session: MagicMock, calls: Calls, changing: User
) -> None:
    changing.deleted_at = datetime.now(UTC)

    with pytest.raises(PasswordChangeInvalid) as caught:
        await _change_password(auth)

    assert caught.value.errors == {"current_password": WRONG_PASSWORD}
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()
    calls.delete_login_session.assert_not_awaited()
    calls.create_login_session.assert_not_awaited()
    calls.cancel_password_reset.assert_not_awaited()
