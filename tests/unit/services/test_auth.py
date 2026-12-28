from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, call

import pytest
from redis.asyncio import Redis

from endless_moe.config import Settings
from endless_moe.connectors.mail import Mailer, MailFailed
from endless_moe.data.rate_limits import RateLimited, rate_limit_key
from endless_moe.data.users import UsernameTaken
from endless_moe.models import InviteCode, User
from endless_moe.models.audit_event import AuditAction, Origin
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
from tests.unit.builders import make_user, make_viewer
from tests.unit.mocks import patch_calls

PASSWORD = "mai waifu"
INVITE_CODE = "ABCDE-FGHJK-MNPQR"
ORIGIN = Origin("2001:db8::7", "UA")
CLIENT_NETWORK = "2001:db8::/64"
EMAIL = "Me@Example.com"


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        auth_service,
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
    # autospec returns a MagicMock by default; each test sees a plain "nothing found" world
    calls.username_is_taken.return_value = False
    calls.hash_secret.return_value = "hashed"
    calls.create_user.return_value = make_user(id=7, username="MyUser", password_hash="hashed")
    calls.subscribe_to_all_groups.return_value = None
    calls.invite_code_is_live.return_value = True
    calls.lock_live_invite_code.return_value = InviteCode(id=1, code="ABCDEFGHJKMNPQR", user_id=3)
    calls.mark_invite_code_used.return_value = None
    calls.lock_user.return_value = make_user(id=3, invites_available=2)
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
    return AuthService(session, redis, settings, mailer)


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


async def test_register(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: SimpleNamespace
) -> None:
    creator = make_user(id=3, invites_available=2)
    calls.lock_user.return_value = creator

    user = (await _register(auth)).user

    assert user is calls.create_user.return_value
    calls.count_attempt.assert_awaited_once_with(redis, rate_limit_key("register", CLIENT_NETWORK))
    calls.invite_code_is_live.assert_awaited_once_with(
        session, code="ABCDEFGHJKMNPQR", expiry=timedelta(days=10)
    )
    calls.hash_secret.assert_awaited_once_with(PASSWORD)
    calls.lock_live_invite_code.assert_awaited_once_with(
        session, code="ABCDEFGHJKMNPQR", expiry=timedelta(days=10)
    )
    calls.create_user.assert_awaited_once_with(session, username="MyUser", password_hash="hashed")
    calls.mark_invite_code_used.assert_called_once_with(
        calls.lock_live_invite_code.return_value, user=user
    )
    calls.lock_user.assert_awaited_once_with(session, 3)
    assert creator.invites_available == 1
    session.commit.assert_awaited_once()


async def test_register_order(
    auth: AuthService, session: MagicMock, calls: SimpleNamespace
) -> None:
    order = MagicMock()
    order.attach_mock(calls.invite_code_is_live, "is_live")
    order.attach_mock(calls.hash_secret, "hash")
    order.attach_mock(calls.lock_live_invite_code, "lock")
    order.attach_mock(calls.create_user, "create")
    order.attach_mock(calls.subscribe_to_all_groups, "subscribe")
    order.attach_mock(calls.mark_invite_code_used, "mark_used")
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    user = (await _register(auth)).user

    expiry = timedelta(days=10)
    # the code is locked after hashing, so the lock isn't held through the hash
    assert order.mock_calls == [
        call.is_live(session, code="ABCDEFGHJKMNPQR", expiry=expiry),
        call.hash(PASSWORD),
        call.lock(session, code="ABCDEFGHJKMNPQR", expiry=expiry),
        call.create(session, username="MyUser", password_hash="hashed"),
        call.subscribe(session, user_id=7, at=ANY),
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
    assert calls.subscribe_to_all_groups.await_args is not None
    assert calls.subscribe_to_all_groups.await_args.kwargs["at"].tzinfo is not None


async def test_register_strips_username_not_password(
    auth: AuthService, calls: SimpleNamespace
) -> None:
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
    ("password", "password_confirm", "hashed"),
    [
        (_UNNORMALIZED, _NORMALIZED, _NORMALIZED),
        (_NORMALIZED, _UNNORMALIZED, _NORMALIZED),
        ("pass\x00word", "pass\x00word", "pass\x00word"),
    ],
    ids=["password_unnormalized", "confirm_unnormalized", "control_character"],
)
async def test_register_password_hashed(
    auth: AuthService,
    calls: SimpleNamespace,
    password: str,
    password_confirm: str,
    hashed: str,
) -> None:
    await _register(auth, password=password, password_confirm=password_confirm)

    calls.hash_secret.assert_awaited_once_with(hashed)


@pytest.mark.parametrize(
    ("fields", "messages"),
    [
        ({"username": "my user"}, {"username": "Usernames must be"}),
        (
            {"password": "short", "password_confirm": "short"},
            {"password": "at least 8 characters"},
        ),
        (
            {"password_confirm": "something else"},
            {"password_confirm": "Passwords don't match."},
        ),
        ({"email": "not-an-email"}, {"email": INVALID_EMAIL}),
        ({"email": EMAIL, "email_note": "a" * 101}, {"email_note": "at most 100 characters"}),
        ({"email": EMAIL, "email_note": "work\x00"}, {"email_note": "control characters"}),
        (
            {
                "username": "my user",
                "password": "short",
                "password_confirm": "other",
                "email": "nope",
                "email_note": "a" * 101,
            },
            {
                "username": "Usernames must be",
                "password": "at least 8 characters",
                "password_confirm": "Passwords don't match.",
                "email": INVALID_EMAIL,
                "email_note": "at most 100 characters",
            },
        ),
    ],
    ids=[
        "username",
        "password",
        "password_confirm",
        "email",
        "email_note_too_long",
        "email_note_control_character",
        "every_field",
    ],
)
async def test_register_invalid(
    auth: AuthService,
    session: MagicMock,
    calls: SimpleNamespace,
    fields: dict[str, str],
    messages: dict[str, str],
) -> None:
    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth, **fields)

    assert set(raised.value.errors) == set(messages)
    for field, message in messages.items():
        assert message in raised.value.errors[field]
    # refused attempts count toward the client's limit
    calls.count_attempt.assert_awaited_once()
    calls.username_is_taken.assert_not_awaited()
    calls.hash_secret.assert_not_awaited()
    calls.create_user.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    calls.send_email_confirmation.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_register_taken_username(
    auth: AuthService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.username_is_taken.return_value = True

    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth)

    assert raised.value.errors == {"username": "The username MyUser is already taken."}
    calls.invite_code_is_live.assert_awaited_once()
    calls.username_is_taken.assert_awaited_once_with(session, "MyUser")
    calls.hash_secret.assert_not_awaited()
    calls.lock_live_invite_code.assert_not_awaited()
    calls.mark_invite_code_used.assert_not_called()
    session.commit.assert_not_awaited()


async def test_register_taken_username_race(
    auth: AuthService, session: MagicMock, calls: SimpleNamespace
) -> None:
    # pre-check passed, then the unique index refused the insert
    calls.create_user.side_effect = UsernameTaken("MyUser")

    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth)

    assert raised.value.errors == {"username": "The username MyUser is already taken."}
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_register_at_limit_allowed(auth: AuthService, calls: SimpleNamespace) -> None:
    calls.count_attempt.return_value = 5

    await _register(auth)

    calls.create_user.assert_awaited_once()


@pytest.mark.parametrize(
    ("is_admin", "invites_available"), [(True, 2), (False, 0)], ids=["admin", "used_up"]
)
async def test_register_allowance_unchanged(
    auth: AuthService, calls: SimpleNamespace, is_admin: bool, invites_available: int
) -> None:
    creator = make_user(id=3, is_admin=is_admin, invites_available=invites_available)
    calls.lock_user.return_value = creator

    await _register(auth)

    assert creator.invites_available == invites_available


async def test_register_invalid_code(
    auth: AuthService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.invite_code_is_live.return_value = False

    with pytest.raises(RegistrationInvalid) as raised:
        await _register(
            auth,
            invite_code=f" {INVITE_CODE} ",
            username="x",
            password="short",
            password_confirm="other",
            email="nope",
            email_note=" work gmail ",
        )

    # the other fields' errors aren't reported
    assert raised.value.errors == {"invite_code": INVITE_CODE_INVALID}
    assert raised.value.invite_code == INVITE_CODE
    assert raised.value.email_note == "work gmail"
    calls.username_is_taken.assert_not_awaited()
    calls.hash_secret.assert_not_awaited()
    calls.lock_live_invite_code.assert_not_awaited()
    calls.create_user.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("invite_code", "echoed"),
    [("", ""), ("nope", "nope"), (" bad ", "bad"), ("ABCDE\x00FGHJK", "ABCDE\x00FGHJK")],
)
async def test_register_malformed_code_skips_query(
    auth: AuthService, calls: SimpleNamespace, invite_code: str, echoed: str
) -> None:
    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth, invite_code=invite_code)

    assert raised.value.errors == {"invite_code": INVITE_CODE_INVALID}
    assert raised.value.invite_code == echoed
    calls.invite_code_is_live.assert_not_awaited()
    calls.lock_live_invite_code.assert_not_awaited()


async def test_register_rate_limited(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: SimpleNamespace
) -> None:
    calls.count_attempt.return_value = 6

    with pytest.raises(RateLimited) as raised:
        await _register(auth)

    assert raised.value.retry_after == timedelta(minutes=5)
    calls.retry_after.assert_awaited_once_with(redis, rate_limit_key("register", CLIENT_NETWORK))
    calls.invite_code_is_live.assert_not_awaited()
    calls.username_is_taken.assert_not_awaited()
    calls.hash_secret.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_register_code_gone_by_lock(
    auth: AuthService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.lock_live_invite_code.return_value = None

    with pytest.raises(RegistrationInvalid) as raised:
        await _register(auth)

    assert raised.value.errors == {"invite_code": INVITE_CODE_INVALID}
    assert raised.value.username == "MyUser"
    calls.create_user.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_register_with_email(
    auth: AuthService,
    session: MagicMock,
    redis: MagicMock,
    settings: Settings,
    mailer: MagicMock,
    calls: SimpleNamespace,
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
    # the email stays out of the audit event
    assert calls.record_audit_event.call_args is not None
    assert calls.record_audit_event.call_args.kwargs["details"] == {
        "invite_code": "ABCDEFGHJKMNPQR"
    }


async def test_register_without_email(auth: AuthService, calls: SimpleNamespace) -> None:
    registration = await _register(auth, email="  ", email_note="work gmail")

    assert registration == Registration(calls.create_user.return_value, None)
    calls.send_email_confirmation.assert_not_awaited()


async def test_register_invalid_carries_fields_not_email(
    auth: AuthService, calls: SimpleNamespace
) -> None:
    with pytest.raises(RegistrationInvalid) as raised:
        await _register(
            auth,
            username=" my user ",
            invite_code=f" {INVITE_CODE} ",
            email=EMAIL,
            email_note=" work gmail ",
        )

    assert raised.value.username == "my user"
    assert raised.value.invite_code == INVITE_CODE
    assert raised.value.email_note == "work gmail"
    assert EMAIL not in repr(vars(raised.value))
    assert EMAIL not in str(raised.value)


async def test_register_mail_failed_still_registers(
    auth: AuthService, session: MagicMock, calls: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    calls.send_email_confirmation.side_effect = MailFailed()

    registration = await _register(auth, email=EMAIL)

    assert registration == Registration(calls.create_user.return_value, False)
    session.commit.assert_awaited_once()
    assert "confirm mail not sent" in caplog.text
    assert EMAIL.lower() not in caplog.text.lower()


@pytest.fixture
def account(calls: SimpleNamespace) -> User:
    user = make_user(id=7, username="MyUser", password_hash="x")
    calls.authenticate.return_value = user
    return user


_LOGIN_KEY = rate_limit_key("login", CLIENT_NETWORK)
_CLIENT_FAILURES = rate_limit_key("login-failure", f"{CLIENT_NETWORK}\nmyuser")
_USERNAME_FAILURES = rate_limit_key("login-failure-username", "myuser")


async def _log_in(
    auth: AuthService,
    username: str = "MyUser",
    password: str = PASSWORD,
    old_token: str | None = None,
) -> str | None:
    return await auth.log_in(
        username=username, password=password, old_token=old_token, origin=ORIGIN
    )


async def test_log_in(
    auth: AuthService,
    session: MagicMock,
    redis: MagicMock,
    calls: SimpleNamespace,
    account: User,
) -> None:
    token = await _log_in(auth, username="  MYUSER ")

    assert token == "new-token"
    assert calls.attempt_count.await_args_list == [
        call(redis, _CLIENT_FAILURES),
        call(redis, _USERNAME_FAILURES),
    ]
    calls.authenticate.assert_awaited_once_with(session, username="MYUSER", password=PASSWORD)
    # counted as an attempt, not as a failure
    calls.count_attempt.assert_awaited_once_with(redis, _LOGIN_KEY)
    calls.extend_window.assert_not_awaited()
    calls.create_login_session.assert_awaited_once_with(redis, 7)
    calls.delete_login_session.assert_not_awaited()
    # the audit row, and any rehash from authenticate
    session.commit.assert_awaited_once()


async def test_log_in_ends_old_session(
    auth: AuthService, redis: MagicMock, calls: SimpleNamespace, account: User
) -> None:
    await _log_in(auth, old_token="old-token")

    calls.delete_login_session.assert_awaited_once_with(redis, "old-token")


async def test_log_in_failure_reaching_limit_locks_out(
    auth: AuthService, redis: MagicMock, calls: SimpleNamespace
) -> None:
    calls.count_attempt.return_value = 6

    await _log_in(auth, password="wrong")

    calls.extend_window.assert_awaited_once_with(redis, _CLIENT_FAILURES, timedelta(hours=6))


async def test_log_in_client_over_limit_refused(
    auth: AuthService,
    session: MagicMock,
    redis: MagicMock,
    calls: SimpleNamespace,
    account: User,
) -> None:
    calls.count_attempt.return_value = 21

    with pytest.raises(RateLimited) as raised:
        await _log_in(auth)

    assert raised.value.retry_after == timedelta(minutes=5)
    calls.retry_after.assert_awaited_once_with(redis, _LOGIN_KEY)
    calls.authenticate.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_log_in_client_at_limit_allowed(
    auth: AuthService, calls: SimpleNamespace, account: User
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
    calls: SimpleNamespace,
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
    auth: AuthService, calls: SimpleNamespace, account: User
) -> None:
    calls.attempt_count.side_effect = [5, 99]

    await _log_in(auth)

    calls.authenticate.assert_awaited_once()


async def test_log_in_records_event(
    auth: AuthService, session: MagicMock, calls: SimpleNamespace, account: User
) -> None:
    order = MagicMock()
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    await _log_in(auth)

    assert order.mock_calls == [
        call.record(session, action=AuditAction.LOGIN, origin=ORIGIN, actor_id=7),
        call.commit(),
    ]


async def test_log_in_failure(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_user_by_username.return_value = make_user(id=7, username="MyUser")
    order = MagicMock()
    order.attach_mock(calls.count_attempt, "count_attempt")
    order.attach_mock(calls.get_user_by_username, "lookup")
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    token = await _log_in(auth, username="  MYUSER ", password="wrong", old_token="old-token")

    assert token is None
    assert order.mock_calls == [
        call.count_attempt(redis, _LOGIN_KEY),
        call.count_attempt(redis, _CLIENT_FAILURES),
        call.count_attempt(redis, _USERNAME_FAILURES),
        call.lookup(session, "MYUSER"),
        call.record(
            session,
            action=AuditAction.LOGIN_FAILED,
            origin=ORIGIN,
            actor_id=7,
            attempted_username="MYUSER",
        ),
        call.commit(),
    ]
    calls.extend_window.assert_not_awaited()
    calls.delete_login_session.assert_not_awaited()
    calls.create_login_session.assert_not_awaited()


async def test_log_in_failure_unknown_username(
    auth: AuthService, session: MagicMock, calls: SimpleNamespace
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


async def test_log_out_without_token(
    auth: AuthService, session: MagicMock, calls: SimpleNamespace
) -> None:
    await auth.log_out(None, ORIGIN)

    calls.login_session_user_id.assert_not_awaited()
    calls.delete_login_session.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_log_out_records_event(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: SimpleNamespace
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
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: SimpleNamespace
) -> None:
    await auth.log_out("token", ORIGIN)

    calls.delete_login_session.assert_awaited_once_with(redis, "token")
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_current_user(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: SimpleNamespace
) -> None:
    # read per request, so a grant or ban change applies to an existing login
    viewer = make_viewer(id=7, username="MyUser")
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


async def test_current_user_without_token(auth: AuthService, calls: SimpleNamespace) -> None:
    assert await auth.current_user(None) is None
    calls.login_session_user_id.assert_not_awaited()


async def test_current_user_unknown_token(auth: AuthService, calls: SimpleNamespace) -> None:
    assert await auth.current_user("not-a-real-token") is None
    calls.load_viewer.assert_not_awaited()


async def test_current_user_deleted(auth: AuthService, calls: SimpleNamespace) -> None:
    # session outlived its user
    calls.login_session_user_id.return_value = 7

    assert await auth.current_user("token") is None


NEW_PASSWORD = "mai new waifu"
REAUTH_KEY = rate_limit_key("reauth-failure", "7")


async def _change_password(
    auth: AuthService,
    *,
    current_password: str = PASSWORD,
    password: str = NEW_PASSWORD,
    password_confirm: str | None = None,
    end_other_sessions: bool = False,
    old_token: str | None = "old-token",
) -> str:
    return await auth.change_password(
        actor=make_viewer(id=7, username="MyUser"),
        current_password=current_password,
        password=password,
        password_confirm=password if password_confirm is None else password_confirm,
        end_other_sessions=end_other_sessions,
        old_token=old_token,
        origin=ORIGIN,
    )


@pytest.fixture
def changing(calls: SimpleNamespace) -> User:
    """Set up a successful password change; return the user `lock_user` returns."""
    calls.authenticate.return_value = make_user(id=7, username="MyUser", password_hash="hashed")
    calls.hash_secret.return_value = "new-hash"
    locked = make_user(id=7, username="MyUser", password_hash="hashed")
    calls.lock_user.return_value = locked
    return locked


async def test_change_password_limit_checked_first(
    auth: AuthService, redis: MagicMock, calls: SimpleNamespace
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
    auth: AuthService, calls: SimpleNamespace, changing: User
) -> None:
    calls.attempt_count.return_value = 5

    assert await _change_password(auth) == "new-token"


async def test_change_password_invalid_before_authenticate(
    auth: AuthService, calls: SimpleNamespace
) -> None:
    with pytest.raises(PasswordChangeInvalid) as caught:
        await _change_password(auth, password="short", password_confirm="other")

    assert set(caught.value.errors) == {"password", "password_confirm"}
    assert caught.value.errors["password_confirm"] == PASSWORDS_DIFFER
    calls.authenticate.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()


@pytest.mark.parametrize(
    ("password", "password_confirm"),
    [
        # U+FB01 LATIN SMALL LIGATURE FI normalizes to "fi" under NFKC
        ("mai fine waifu", "mai \ufb01ne waifu"),
        (PASSWORD, PASSWORD),
    ],
    ids=["confirm_normalized", "same_as_current"],
)
async def test_change_password_allowed(
    auth: AuthService,
    calls: SimpleNamespace,
    changing: User,
    password: str,
    password_confirm: str,
) -> None:
    token = await _change_password(auth, password=password, password_confirm=password_confirm)

    assert token == "new-token"
    calls.hash_secret.assert_awaited_once_with(password)


async def test_change_password_wrong_current_counts_failure(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: SimpleNamespace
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


async def test_change_password_success_order(
    auth: AuthService, session: MagicMock, redis: MagicMock, calls: SimpleNamespace, changing: User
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
    auth: AuthService, redis: MagicMock, calls: SimpleNamespace, changing: User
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
    auth: AuthService, calls: SimpleNamespace, changing: User
) -> None:
    await _change_password(auth, old_token=None)

    calls.delete_login_session.assert_not_awaited()
    calls.create_login_session.assert_awaited_once()


async def test_change_password_deleted_user(
    auth: AuthService, session: MagicMock, calls: SimpleNamespace, changing: User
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
