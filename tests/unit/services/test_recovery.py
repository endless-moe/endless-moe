from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.connectors.mail import Mailer, MailFailed
from endless_moe.data.email_confirmations import PendingEmail
from endless_moe.data.rate_limits import RateLimited, rate_limit_key
from endless_moe.lib.hashing import hash_secret, verify_secret
from endless_moe.models import User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.viewer import Viewer
from endless_moe.services import recovery as recovery_module
from endless_moe.services.recovery import (
    INVALID_EMAIL,
    PASSWORDS_DIFFER,
    EmailChangeInvalid,
    EmailStatus,
    OutgoingMail,
    PasswordResetExpired,
    PasswordResetInvalid,
    RecoveryService,
    send_email_confirmation,
)
from endless_moe.services.users import WRONG_PASSWORD

PASSWORD = "mai waifu"
EMAIL = "Sg-epk@Example.com"
FAILURES_KEY = rate_limit_key("reauth-failure", "7")
SENDS_KEY = rate_limit_key("email-confirm-send", "7")
ORIGIN = Origin("203.0.113.5", "UA")
SETTINGS = Settings(
    database_url="", redis_url="", site_url="https://endless.moe", site_name="Test Site"
)

_PATCHED = (
    "authenticate",
    "get_user",
    "has_email",
    "lock_user",
    "record_audit_event",
    "attempt_count",
    "count_attempt",
    "retry_after",
    "create_email_confirmation",
    "cancel_email_confirmation",
    "email_confirmation_pending",
    "peek_email_confirmation",
    "take_email_confirmation",
    "cancel_password_reset",
    "find_user_by_email",
    "get_user_by_username",
    "create_password_reset",
    "peek_password_reset",
    "take_password_reset",
    "clear_attempts",
    "create_login_session",
    "delete_login_session",
    "end_other_login_sessions",
)


@dataclass
class Calls:
    """The functions `services.recovery` calls, each replaced by an autospecced mock."""

    authenticate: MagicMock
    get_user: MagicMock
    has_email: MagicMock
    lock_user: MagicMock
    record_audit_event: MagicMock
    attempt_count: MagicMock
    count_attempt: MagicMock
    retry_after: MagicMock
    create_email_confirmation: MagicMock
    cancel_email_confirmation: MagicMock
    email_confirmation_pending: MagicMock
    peek_email_confirmation: MagicMock
    take_email_confirmation: MagicMock
    cancel_password_reset: MagicMock
    find_user_by_email: MagicMock
    get_user_by_username: MagicMock
    create_password_reset: MagicMock
    peek_password_reset: MagicMock
    take_password_reset: MagicMock
    clear_attempts: MagicMock
    create_login_session: MagicMock
    delete_login_session: MagicMock
    end_other_login_sessions: MagicMock


@pytest.fixture
def viewer() -> Viewer:
    return Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None)


@pytest.fixture
def locked() -> User:
    return User(id=7, username="MyUser", email_hash="old-email-hash", email_note="work")


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, locked: User) -> Calls:
    mocks = {name: create_autospec(getattr(recovery_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(recovery_module, name, mock)
    calls = Calls(**mocks)
    calls.authenticate.return_value = User(id=7, username="MyUser")
    calls.get_user.return_value = User(id=7, username="MyUser", email_note="work")
    calls.has_email.return_value = True
    calls.lock_user.return_value = locked
    calls.record_audit_event.return_value = None
    calls.attempt_count.return_value = 0
    calls.count_attempt.return_value = 1
    calls.retry_after.return_value = timedelta(minutes=20)
    calls.create_email_confirmation.return_value = "confirm-token"
    calls.cancel_email_confirmation.return_value = None
    calls.email_confirmation_pending.return_value = False
    calls.peek_email_confirmation.return_value = None
    calls.take_email_confirmation.return_value = PendingEmail(7, "new-email-hash", "personal")
    calls.cancel_password_reset.return_value = None
    calls.find_user_by_email.return_value = None
    calls.get_user_by_username.return_value = None
    calls.create_password_reset.return_value = "reset-token"
    calls.peek_password_reset.return_value = 7
    calls.take_password_reset.return_value = 7
    calls.clear_attempts.return_value = None
    calls.create_login_session.return_value = "new-session"
    calls.delete_login_session.return_value = None
    calls.end_other_login_sessions.return_value = None
    return calls


@pytest.fixture
def redis() -> MagicMock:
    # only passed through to the mocked data functions
    return MagicMock(spec=Redis)


@pytest.fixture
def mailer() -> MagicMock:
    mock: MagicMock = create_autospec(Mailer, instance=True)
    return mock


@pytest.fixture
def service(session: MagicMock, redis: MagicMock, mailer: MagicMock) -> RecoveryService:
    return RecoveryService(
        cast(AsyncSession, session), cast(Redis, redis), SETTINGS, cast(Mailer, mailer)
    )


async def _request(
    service: RecoveryService,
    viewer: Viewer,
    *,
    email: str = EMAIL,
    note: str = " work ",
    password: str = PASSWORD,
) -> None:
    await service.request_email_change(actor=viewer, email=email, note=note, password=password)


def _pending(calls: Calls) -> PendingEmail:
    calls.create_email_confirmation.assert_awaited_once()
    assert calls.create_email_confirmation.await_args is not None
    pending = calls.create_email_confirmation.await_args.args[1]
    assert isinstance(pending, PendingEmail)
    return pending


async def test_send_email_confirmation(redis: MagicMock, mailer: MagicMock, calls: Calls) -> None:
    await send_email_confirmation(
        cast(Redis, redis),
        cast(Mailer, mailer),
        SETTINGS,
        user_id=7,
        username="MyUser",
        email=f" {EMAIL} ",
        note="work",
    )

    pending = _pending(calls)
    assert calls.create_email_confirmation.await_args is not None
    assert calls.create_email_confirmation.await_args.args[0] is redis
    assert pending.user_id == 7
    assert pending.note == "work"
    assert await verify_secret(secret="sg-epk@example.com", hashed=pending.email_hash)
    assert EMAIL not in pending.email_hash
    mailer.send.assert_awaited_once()
    assert mailer.send.await_args is not None
    kwargs = mailer.send.await_args.kwargs
    assert kwargs["to"] == EMAIL
    assert kwargs["subject"] == "Confirm your Test Site recovery email"
    body = kwargs["body"]
    assert "recovery email for MyUser on Test Site." in body
    assert "https://endless.moe/settings/email/confirm/confirm-token" in body
    assert "expires in 24 hours" in body
    assert "If you didn't ask for this, ignore this email." in body
    calls.cancel_email_confirmation.assert_not_awaited()


async def test_request_email_change(
    service: RecoveryService,
    session: MagicMock,
    redis: MagicMock,
    mailer: MagicMock,
    calls: Calls,
    viewer: Viewer,
) -> None:
    await _request(service, viewer)

    calls.authenticate.assert_awaited_once_with(session, username="MyUser", password=PASSWORD)
    calls.count_attempt.assert_awaited_once_with(redis, SENDS_KEY)
    pending = _pending(calls)
    assert pending.user_id == 7
    assert pending.note == "work"
    assert mailer.send.await_args is not None
    assert mailer.send.await_args.kwargs["to"] == EMAIL
    session.commit.assert_not_awaited()


async def test_request_email_change_mail_failed_cancels(
    service: RecoveryService, redis: MagicMock, mailer: MagicMock, calls: Calls, viewer: Viewer
) -> None:
    mailer.send.side_effect = MailFailed()

    with pytest.raises(MailFailed) as raised:
        await _request(service, viewer)

    assert EMAIL not in str(raised.value)
    assert EMAIL.lower() not in str(raised.value.args)
    calls.cancel_email_confirmation.assert_awaited_once_with(redis, 7)


@pytest.mark.parametrize(
    ("fields", "errors"),
    [
        ({"email": "not an email"}, {"email": INVALID_EMAIL}),
        ({"note": "a" * 101}, {"note": "Notes may be at most 100 characters."}),
        ({"note": "work\x00"}, {"note": "Notes may not contain control characters."}),
        (
            {"email": "", "note": "a" * 101},
            {"email": INVALID_EMAIL, "note": "Notes may be at most 100 characters."},
        ),
    ],
    ids=["invalid_email", "note_too_long", "note_control_chars", "both"],
)
async def test_request_email_change_invalid(
    service: RecoveryService,
    mailer: MagicMock,
    calls: Calls,
    viewer: Viewer,
    fields: dict[str, str],
    errors: dict[str, str],
) -> None:
    with pytest.raises(EmailChangeInvalid) as raised:
        await _request(service, viewer, **fields)

    assert raised.value.errors == errors
    calls.authenticate.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()
    calls.create_email_confirmation.assert_not_awaited()
    mailer.send.assert_not_awaited()


async def test_request_email_change_wrong_password(
    service: RecoveryService, redis: MagicMock, mailer: MagicMock, calls: Calls, viewer: Viewer
) -> None:
    calls.authenticate.return_value = None

    with pytest.raises(EmailChangeInvalid) as raised:
        await _request(service, viewer, password="wrong")

    assert raised.value.errors == {"password": WRONG_PASSWORD}
    calls.count_attempt.assert_awaited_once_with(redis, FAILURES_KEY)
    calls.create_email_confirmation.assert_not_awaited()
    mailer.send.assert_not_awaited()


async def test_request_email_change_failure_limited(
    service: RecoveryService, redis: MagicMock, mailer: MagicMock, calls: Calls, viewer: Viewer
) -> None:
    calls.attempt_count.return_value = 6

    with pytest.raises(RateLimited) as raised:
        await _request(service, viewer, email="not an email")

    assert raised.value.retry_after == timedelta(minutes=20)
    calls.attempt_count.assert_awaited_once_with(redis, FAILURES_KEY)
    calls.retry_after.assert_awaited_once_with(redis, FAILURES_KEY)
    calls.authenticate.assert_not_awaited()
    calls.create_email_confirmation.assert_not_awaited()
    mailer.send.assert_not_awaited()


async def test_request_email_change_send_limited(
    service: RecoveryService, redis: MagicMock, mailer: MagicMock, calls: Calls, viewer: Viewer
) -> None:
    calls.attempt_count.side_effect = [0, 5]

    with pytest.raises(RateLimited):
        await _request(service, viewer)

    assert calls.attempt_count.await_args_list == [
        call(redis, FAILURES_KEY),
        call(redis, SENDS_KEY),
    ]
    calls.retry_after.assert_awaited_once_with(redis, SENDS_KEY)
    calls.count_attempt.assert_not_awaited()
    calls.create_email_confirmation.assert_not_awaited()
    mailer.send.assert_not_awaited()


async def test_remove_email(
    service: RecoveryService,
    session: MagicMock,
    redis: MagicMock,
    calls: Calls,
    viewer: Viewer,
    locked: User,
) -> None:
    order = MagicMock()
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")
    order.attach_mock(calls.cancel_email_confirmation, "cancel_email_confirmation")
    order.attach_mock(calls.cancel_password_reset, "cancel_password_reset")

    await service.remove_email(actor=viewer, password=PASSWORD, origin=ORIGIN)

    calls.authenticate.assert_awaited_once_with(session, username="MyUser", password=PASSWORD)
    calls.lock_user.assert_awaited_once_with(session, 7, with_email_hash=True)
    assert locked.email_hash is None
    assert locked.email_note is None
    assert order.mock_calls == [
        call.record(
            session,
            action=AuditAction.EMAIL_SET,
            origin=ORIGIN,
            actor_id=7,
            details={"old_hash": "old-email-hash"},
        ),
        call.commit(),
        call.cancel_email_confirmation(redis, 7),
        call.cancel_password_reset(redis, 7),
    ]


async def test_remove_email_cancels_reset(
    service: RecoveryService, redis: MagicMock, calls: Calls, viewer: Viewer
) -> None:
    await service.remove_email(actor=viewer, password=PASSWORD, origin=ORIGIN)

    calls.cancel_password_reset.assert_awaited_once_with(redis, 7)


async def test_remove_email_none_set(
    service: RecoveryService,
    session: MagicMock,
    redis: MagicMock,
    calls: Calls,
    viewer: Viewer,
    locked: User,
) -> None:
    locked.email_hash = None
    locked.email_note = None

    await service.remove_email(actor=viewer, password=PASSWORD, origin=ORIGIN)

    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()
    calls.cancel_email_confirmation.assert_awaited_once_with(redis, 7)
    calls.cancel_password_reset.assert_awaited_once_with(redis, 7)


async def test_remove_email_wrong_password(
    service: RecoveryService, session: MagicMock, redis: MagicMock, calls: Calls, viewer: Viewer
) -> None:
    calls.authenticate.return_value = None

    with pytest.raises(EmailChangeInvalid) as raised:
        await service.remove_email(actor=viewer, password="wrong", origin=ORIGIN)

    assert raised.value.errors == {"password": WRONG_PASSWORD}
    calls.count_attempt.assert_awaited_once_with(redis, FAILURES_KEY)
    calls.lock_user.assert_not_awaited()
    session.commit.assert_not_awaited()
    calls.cancel_email_confirmation.assert_not_awaited()


async def test_remove_email_failure_limited(
    service: RecoveryService, session: MagicMock, redis: MagicMock, calls: Calls, viewer: Viewer
) -> None:
    calls.attempt_count.return_value = 6

    with pytest.raises(RateLimited):
        await service.remove_email(actor=viewer, password=PASSWORD, origin=ORIGIN)

    calls.attempt_count.assert_awaited_once_with(redis, FAILURES_KEY)
    calls.authenticate.assert_not_awaited()
    calls.lock_user.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_confirm_email(
    service: RecoveryService,
    session: MagicMock,
    redis: MagicMock,
    calls: Calls,
    locked: User,
) -> None:
    locked.email_hash = None
    locked.email_note = None
    order = MagicMock()
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    assert await service.confirm_email(token="confirm-token", origin=ORIGIN) is True

    calls.take_email_confirmation.assert_awaited_once_with(redis, "confirm-token")
    calls.lock_user.assert_awaited_once_with(session, 7, with_email_hash=True)
    assert locked.email_hash == "new-email-hash"
    assert locked.email_note == "personal"
    assert order.mock_calls == [
        call.record(
            session,
            action=AuditAction.EMAIL_SET,
            origin=ORIGIN,
            actor_id=7,
            details={"old_hash": None},
        ),
        call.commit(),
    ]


async def test_confirm_email_replaces(
    service: RecoveryService, session: MagicMock, calls: Calls, locked: User
) -> None:
    assert await service.confirm_email(token="confirm-token", origin=ORIGIN) is True

    calls.record_audit_event.assert_called_once_with(
        session,
        action=AuditAction.EMAIL_SET,
        origin=ORIGIN,
        actor_id=7,
        details={"old_hash": "old-email-hash"},
    )
    assert locked.email_hash == "new-email-hash"
    assert locked.email_note == "personal"


async def test_confirm_email_cancels_reset(
    service: RecoveryService, session: MagicMock, redis: MagicMock, calls: Calls
) -> None:
    order = MagicMock()
    order.attach_mock(session.commit, "commit")
    order.attach_mock(calls.cancel_password_reset, "cancel_password_reset")

    await service.confirm_email(token="confirm-token", origin=ORIGIN)

    assert order.mock_calls == [call.commit(), call.cancel_password_reset(redis, 7)]


async def test_confirm_email_expired(
    service: RecoveryService, session: MagicMock, calls: Calls
) -> None:
    calls.take_email_confirmation.return_value = None

    assert await service.confirm_email(token="confirm-token", origin=ORIGIN) is False

    calls.lock_user.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_confirm_email_deleted_user(
    service: RecoveryService, session: MagicMock, calls: Calls, locked: User
) -> None:
    locked.username = None
    locked.email_hash = None
    locked.deleted_at = datetime(2026, 11, 1, tzinfo=UTC)

    assert await service.confirm_email(token="confirm-token", origin=ORIGIN) is False

    assert locked.email_hash is None
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()
    calls.cancel_password_reset.assert_not_awaited()


async def test_email_confirmation_live(
    service: RecoveryService, redis: MagicMock, calls: Calls
) -> None:
    assert await service.email_confirmation_live("confirm-token") is False
    calls.peek_email_confirmation.return_value = PendingEmail(7, "new-email-hash", None)
    assert await service.email_confirmation_live("confirm-token") is True

    calls.peek_email_confirmation.assert_awaited_with(redis, "confirm-token")


@pytest.mark.parametrize(("has_email", "pending"), [(True, False), (False, True)])
async def test_email_status(
    service: RecoveryService,
    session: MagicMock,
    redis: MagicMock,
    calls: Calls,
    viewer: Viewer,
    has_email: bool,
    pending: bool,
) -> None:
    calls.has_email.return_value = has_email
    calls.email_confirmation_pending.return_value = pending

    assert await service.email_status(viewer) == EmailStatus(
        is_set=has_email, note="work", pending=pending
    )
    calls.get_user.assert_awaited_once_with(session, 7)
    calls.has_email.assert_awaited_once_with(session, 7)
    calls.email_confirmation_pending.assert_awaited_once_with(redis, 7)


RESET_ORIGIN = Origin("2001:db8::7", "UA")
RESET_NETWORK = "2001:db8::/64"
RESET_IP_KEY = rate_limit_key("reset", RESET_NETWORK)
RESET_USERNAME_KEY = rate_limit_key("reset-username", "myuser")
NEW_PASSWORD = "new waifu"


async def _request_reset(
    service: RecoveryService, *, username: str = " MyUser ", email: str = EMAIL
) -> OutgoingMail | None:
    return await service.request_password_reset(username=username, email=email, origin=RESET_ORIGIN)


@pytest.mark.parametrize(
    ("outcome", "email", "named"),
    [
        ("unknown user", EMAIL, None),
        ("deleted user", EMAIL, None),
        ("no email", EMAIL, User(id=7, username="MyUser")),
        ("malformed email", "not an email", User(id=7, username="MyUser")),
        ("wrong email", "other@example.com", User(id=7, username="MyUser")),
        ("match", EMAIL, User(id=7, username="MyUser")),
    ],
)
async def test_request_reset_outcomes_identical(
    service: RecoveryService,
    session: MagicMock,
    redis: MagicMock,
    mailer: MagicMock,
    calls: Calls,
    outcome: str,
    email: str,
    named: User | None,
) -> None:
    calls.get_user_by_username.return_value = named
    if outcome == "match":
        calls.find_user_by_email.return_value = named

    mail = await _request_reset(service, email=email)

    calls.find_user_by_email.assert_awaited_once_with(session, username="MyUser", email=email)
    calls.record_audit_event.assert_called_once()
    session.commit.assert_awaited_once()
    mailer.send.assert_not_awaited()
    if outcome == "match":
        assert mail is not None
        calls.create_password_reset.assert_awaited_once_with(redis, 7)
    else:
        assert mail is None
        calls.create_password_reset.assert_not_awaited()


async def test_request_reset_mail(service: RecoveryService, calls: Calls, locked: User) -> None:
    calls.find_user_by_email.return_value = locked

    mail = await _request_reset(service, username=" myuser ", email=f" {EMAIL} ")

    assert mail is not None
    assert mail.to == EMAIL
    assert mail.subject == "Reset your Test Site password"
    assert "password for MyUser on Test Site." in mail.body
    assert "https://endless.moe/password-reset/reset-token" in mail.body
    assert "expires in 1 hour" in mail.body
    assert "If you didn't ask for this, ignore this email; your password hasn't changed." in (
        mail.body
    )


async def test_request_reset_counts_before_lookup(
    service: RecoveryService, redis: MagicMock, calls: Calls
) -> None:
    order = MagicMock()
    order.attach_mock(calls.count_attempt, "count_attempt")
    order.attach_mock(calls.find_user_by_email, "find")

    await _request_reset(service)

    assert order.mock_calls[:2] == [
        call.count_attempt(redis, RESET_IP_KEY),
        call.count_attempt(redis, RESET_USERNAME_KEY),
    ]
    assert order.mock_calls[2][0] == "find"


async def test_request_reset_rate_limited_ip(
    service: RecoveryService, session: MagicMock, redis: MagicMock, calls: Calls
) -> None:
    calls.count_attempt.return_value = 11

    with pytest.raises(RateLimited) as raised:
        await _request_reset(service)

    assert raised.value.retry_after == timedelta(minutes=20)
    calls.retry_after.assert_awaited_once_with(redis, RESET_IP_KEY)
    calls.count_attempt.assert_awaited_once()
    calls.find_user_by_email.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_request_reset_rate_limited_username(
    service: RecoveryService, session: MagicMock, redis: MagicMock, calls: Calls
) -> None:
    calls.count_attempt.side_effect = [10, 4]

    with pytest.raises(RateLimited):
        await _request_reset(service)

    calls.retry_after.assert_awaited_once_with(redis, RESET_USERNAME_KEY)
    calls.find_user_by_email.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(("named", "actor_id"), [(User(id=7, username="MyUser"), 7), (None, None)])
async def test_request_reset_audit(
    service: RecoveryService,
    session: MagicMock,
    calls: Calls,
    named: User | None,
    actor_id: int | None,
) -> None:
    calls.get_user_by_username.return_value = named
    order = MagicMock()
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    await _request_reset(service)

    calls.get_user_by_username.assert_awaited_once_with(session, "MyUser")
    assert order.mock_calls == [
        call.record(
            session,
            action=AuditAction.PASSWORD_RESET_REQUESTED,
            origin=RESET_ORIGIN,
            actor_id=actor_id,
            attempted_username="MyUser",
        ),
        call.commit(),
    ]


def test_outgoing_mail_repr_redacts() -> None:
    mail = OutgoingMail(to=EMAIL, subject="Subject", body="Body")

    assert EMAIL not in repr(mail)
    assert "<redacted>" in repr(mail)
    assert "Subject" in repr(mail)


async def test_send_reset_mail(service: RecoveryService, mailer: MagicMock) -> None:
    await service.send_reset_mail(OutgoingMail(to=EMAIL, subject="Subject", body="Body"))

    mailer.send.assert_awaited_once_with(to=EMAIL, subject="Subject", body="Body")


async def test_send_reset_mail_failure_logged(
    service: RecoveryService, mailer: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    mailer.send.side_effect = MailFailed()

    await service.send_reset_mail(OutgoingMail(to=EMAIL, subject="Subject", body="Body"))

    assert "password reset mail not sent" in caplog.text
    assert EMAIL.lower() not in caplog.text.lower()


@pytest.mark.parametrize(("user_id", "live"), [(7, True), (None, False)])
async def test_reset_token_live(
    service: RecoveryService, redis: MagicMock, calls: Calls, user_id: int | None, live: bool
) -> None:
    calls.peek_password_reset.return_value = user_id

    assert await service.reset_token_live("reset-token") is live
    calls.peek_password_reset.assert_awaited_once_with(redis, "reset-token")
    calls.take_password_reset.assert_not_awaited()


@pytest.fixture
def hashed(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = create_autospec(hash_secret, return_value="new-password-hash")
    monkeypatch.setattr(recovery_module, "hash_secret", mock)
    return mock


async def _reset(
    service: RecoveryService,
    *,
    password: str = NEW_PASSWORD,
    password_confirm: str | None = None,
    old_login_token: str | None = "old-session",
    end_other_sessions: bool = False,
) -> str:
    return await service.reset_password(
        token="reset-token",
        password=password,
        password_confirm=password if password_confirm is None else password_confirm,
        end_other_sessions=end_other_sessions,
        old_login_token=old_login_token,
        origin=RESET_ORIGIN,
    )


async def test_reset_password(
    service: RecoveryService,
    session: MagicMock,
    redis: MagicMock,
    calls: Calls,
    hashed: MagicMock,
    locked: User,
) -> None:
    order = MagicMock()
    order.attach_mock(calls.take_password_reset, "take")
    order.attach_mock(hashed, "hash")
    order.attach_mock(calls.lock_user, "lock")
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")
    order.attach_mock(calls.cancel_email_confirmation, "cancel_email")
    order.attach_mock(calls.clear_attempts, "clear")
    order.attach_mock(calls.delete_login_session, "delete_session")
    order.attach_mock(calls.create_login_session, "create_session")

    token = await _reset(service)

    assert token == "new-session"
    assert locked.password_hash == "new-password-hash"
    assert order.mock_calls == [
        call.take(redis, "reset-token"),
        call.hash(NEW_PASSWORD),
        call.lock(session, 7),
        call.record(
            session,
            action=AuditAction.PASSWORD_RESET,
            origin=RESET_ORIGIN,
            actor_id=7,
            details={"other_sessions_ended": False},
        ),
        call.commit(),
        call.cancel_email(redis, 7),
        call.clear(
            redis,
            rate_limit_key("login-failure-username", "myuser"),
            rate_limit_key("login-failure", f"{RESET_NETWORK}\nmyuser"),
        ),
        call.delete_session(redis, "old-session"),
        call.create_session(redis, 7),
    ]
    calls.end_other_login_sessions.assert_not_awaited()


async def test_reset_password_ends_other_sessions(
    service: RecoveryService, redis: MagicMock, calls: Calls, hashed: MagicMock
) -> None:
    order = MagicMock()
    order.attach_mock(calls.create_login_session, "create_session")
    order.attach_mock(calls.end_other_login_sessions, "end_others")

    token = await _reset(service, end_other_sessions=True)

    assert order.mock_calls == [
        call.create_session(redis, 7),
        call.end_others(redis, 7, keep_token=token),
    ]
    assert calls.record_audit_event.call_args.kwargs["details"] == {"other_sessions_ended": True}


async def test_reset_password_without_session(
    service: RecoveryService, calls: Calls, hashed: MagicMock
) -> None:
    await _reset(service, old_login_token=None)

    calls.delete_login_session.assert_not_awaited()
    calls.create_login_session.assert_awaited_once()


async def test_reset_password_normalizes(
    service: RecoveryService, calls: Calls, hashed: MagicMock
) -> None:
    await _reset(service, password="caf\u0065\u0301 pass", password_confirm="caf\u00e9 pass")

    hashed.assert_awaited_once_with("caf\u00e9 pass")


@pytest.mark.parametrize(
    ("password", "password_confirm", "errors"),
    [
        ("short", "short", {"password"}),
        (NEW_PASSWORD, "something else", {"password_confirm"}),
        ("short", "other", {"password", "password_confirm"}),
    ],
)
async def test_reset_password_invalid_keeps_token(
    service: RecoveryService,
    session: MagicMock,
    calls: Calls,
    hashed: MagicMock,
    password: str,
    password_confirm: str,
    errors: set[str],
) -> None:
    with pytest.raises(PasswordResetInvalid) as raised:
        await _reset(service, password=password, password_confirm=password_confirm)

    assert set(raised.value.errors) == errors
    if "password_confirm" in errors:
        assert raised.value.errors["password_confirm"] == PASSWORDS_DIFFER
    calls.take_password_reset.assert_not_awaited()
    hashed.assert_not_awaited()
    session.commit.assert_not_awaited()
    calls.cancel_email_confirmation.assert_not_awaited()


async def test_reset_password_expired(
    service: RecoveryService, session: MagicMock, calls: Calls, hashed: MagicMock
) -> None:
    calls.peek_password_reset.return_value = None

    with pytest.raises(PasswordResetExpired):
        await _reset(service, password="short")

    calls.take_password_reset.assert_not_awaited()
    session.commit.assert_not_awaited()
    calls.cancel_email_confirmation.assert_not_awaited()


async def test_reset_token_single_use(
    service: RecoveryService, session: MagicMock, calls: Calls, hashed: MagicMock
) -> None:
    # live at the peek, taken by another request before this one
    calls.take_password_reset.return_value = None

    with pytest.raises(PasswordResetExpired):
        await _reset(service)

    hashed.assert_not_awaited()
    calls.lock_user.assert_not_awaited()
    session.commit.assert_not_awaited()
    calls.create_login_session.assert_not_awaited()


async def test_reset_password_deleted_user(
    service: RecoveryService, session: MagicMock, calls: Calls, hashed: MagicMock
) -> None:
    calls.lock_user.return_value = User(
        id=7, username=None, password_hash="old", deleted_at=datetime.now(UTC)
    )

    with pytest.raises(PasswordResetExpired):
        await _reset(service)

    assert calls.lock_user.return_value.password_hash == "old"
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()
    calls.cancel_email_confirmation.assert_not_awaited()
    calls.create_login_session.assert_not_awaited()
