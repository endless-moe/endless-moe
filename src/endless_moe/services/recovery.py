"""
Recovery email and password reset: the operations the account recovery settings, the confirm
link, and the password reset pages perform.

The typed address is hashed and passed to the mailer, and never stored, logged, or put in an
exception.
"""

import logging
from dataclasses import dataclass

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.connectors.mail import Mailer, MailFailed
from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.email_confirmations import (
    PendingEmail,
    cancel_email_confirmation,
    create_email_confirmation,
    email_confirmation_pending,
    peek_email_confirmation,
    take_email_confirmation,
)
from endless_moe.data.login_sessions import (
    create_login_session,
    delete_login_session,
    end_other_login_sessions,
)
from endless_moe.data.password_resets import (
    cancel_password_reset,
    create_password_reset,
    peek_password_reset,
    take_password_reset,
)
from endless_moe.data.rate_limits import (
    RateLimited,
    attempt_count,
    clear_attempts,
    count_attempt,
    rate_limit_key,
    retry_after,
)
from endless_moe.data.users import (
    authenticate,
    find_user_by_email,
    get_user,
    get_user_by_username,
    has_email,
    lock_user,
    validate_password,
)
from endless_moe.lib.emails import is_valid_email, normalize_email
from endless_moe.lib.hashing import hash_secret, normalize_secret
from endless_moe.lib.network import client_network
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.user import validate_email_note
from endless_moe.models.viewer import Viewer
from endless_moe.services.users import WRONG_PASSWORD

logger = logging.getLogger(__name__)

INVALID_EMAIL = "Enter a valid email address."
PASSWORDS_DIFFER = "Passwords don't match."


class EmailChangeInvalid(Exception):
    """Email change refused; `errors` maps form field names to messages."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__(f"email change invalid: {', '.join(errors)}")
        self.errors = errors


class PasswordResetInvalid(Exception):
    """New password refused; `errors` maps form field names to messages."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__(f"password reset invalid: {', '.join(errors)}")
        self.errors = errors


class PasswordResetExpired(Exception):
    """The reset link expired, was used or replaced, or its user is deleted."""


@dataclass(frozen=True)
class OutgoingMail:
    """A mail to send after the response; its repr leaves out the recipient."""

    to: str
    subject: str
    body: str

    def __repr__(self) -> str:
        return f"OutgoingMail(to=<redacted>, subject={self.subject!r}, body={self.body!r})"


@dataclass(frozen=True)
class EmailStatus:
    """What the account recovery section shows its owner."""

    is_set: bool
    note: str | None
    # a confirm link is out for a new address
    pending: bool


async def send_email_confirmation(
    redis: Redis,
    mailer: Mailer,
    settings: Settings,
    *,
    user_id: int,
    username: str,
    email: str,
    note: str | None,
) -> None:
    """
    Store `email`'s hash as user `user_id`'s pending email and mail them its confirm link.

    Replaces any earlier pending email. Raises `MailFailed` if the mail isn't sent, after
    deleting the pending email the link would have confirmed.
    """
    email_hash = await hash_secret(normalize_email(email))
    token = await create_email_confirmation(redis, PendingEmail(user_id, email_hash, note))
    body = (
        f"Someone set this address as the recovery email for {username} "
        f"on {settings.site_name}.\n\n"
        f"Confirm it here:\n{settings.site_url}/settings/email/confirm/{token}\n\n"
        "The link expires in 24 hours. "
        "If you didn't ask for this, ignore this email.\n"
    )
    try:
        await mailer.send(
            to=email.strip(), subject=f"Confirm your {settings.site_name} recovery email", body=body
        )
    except MailFailed:
        await cancel_email_confirmation(redis, user_id)
        raise


class RecoveryService:
    def __init__(
        self, session: AsyncSession, redis: Redis, settings: Settings, mailer: Mailer
    ) -> None:
        self.session = session
        self.redis = redis
        self.settings = settings
        self.mailer = mailer

    async def email_status(self, viewer: Viewer) -> EmailStatus:
        row = await get_user(self.session, viewer.id)
        # the row the Viewer was built from earlier in this request
        assert row is not None
        return EmailStatus(
            is_set=await has_email(self.session, viewer.id),
            note=row.email_note,
            pending=await email_confirmation_pending(self.redis, viewer.id),
        )

    async def request_email_change(
        self, *, actor: Viewer, email: str, note: str, password: str
    ) -> None:
        """
        Mail a confirm link for `email` to it; the address takes effect when the link is used.

        Raises `RateLimited`, checking nothing, once the user has failed `reauth_failure_limit`
        password checks in the window, a count shared with the other settings forms that check
        the current password; `EmailChangeInvalid` with
        the email and note errors, or else for a wrong password; `RateLimited` once
        `email_confirm_send_limit` links were sent in the window; `MailFailed` if the mail
        isn't sent.
        """
        failures = rate_limit_key("reauth-failure", str(actor.id))
        if await attempt_count(self.redis, failures) >= self.settings.reauth_failure_limit:
            raise RateLimited(await retry_after(self.redis, failures))

        errors = {}
        if not is_valid_email(normalize_email(email)):
            errors["email"] = INVALID_EMAIL
        validated_note = None
        try:
            validated_note = validate_email_note(note)
        except ValueError as error:
            errors["note"] = str(error)
        if errors:
            raise EmailChangeInvalid(errors)

        # a logged-in user always has a username
        if (
            await authenticate(self.session, username=actor.username or "", password=password)
            is None
        ):
            await count_attempt(self.redis, failures)
            raise EmailChangeInvalid({"password": WRONG_PASSWORD})

        sends = rate_limit_key("email-confirm-send", str(actor.id))
        if await attempt_count(self.redis, sends) >= self.settings.email_confirm_send_limit:
            raise RateLimited(await retry_after(self.redis, sends))
        await count_attempt(self.redis, sends)
        await send_email_confirmation(
            self.redis,
            self.mailer,
            self.settings,
            user_id=actor.id,
            username=actor.username or "",
            email=email,
            note=validated_note,
        )

    async def remove_email(self, *, actor: Viewer, password: str, origin: Origin) -> None:
        """
        Clear `actor`'s recovery email and note, and commit.

        Password checks and their limit as in `request_email_change`. Records an `email_set`
        audit event with the old hash when an email was set. Cancels any pending email and any
        live password reset either way.
        """
        failures = rate_limit_key("reauth-failure", str(actor.id))
        if await attempt_count(self.redis, failures) >= self.settings.reauth_failure_limit:
            raise RateLimited(await retry_after(self.redis, failures))
        # as in request_email_change
        if (
            await authenticate(self.session, username=actor.username or "", password=password)
            is None
        ):
            await count_attempt(self.redis, failures)
            raise EmailChangeInvalid({"password": WRONG_PASSWORD})

        locked = await lock_user(self.session, actor.id, with_email_hash=True)
        if locked.email_hash is not None:
            record_audit_event(
                self.session,
                action=AuditAction.EMAIL_SET,
                origin=origin,
                actor_id=locked.id,
                details={"old_hash": locked.email_hash},
            )
            locked.email_hash = None
            locked.email_note = None
            await self.session.commit()
        await cancel_email_confirmation(self.redis, actor.id)
        await cancel_password_reset(self.redis, actor.id)

    async def email_confirmation_live(self, token: str) -> bool:
        """Return whether `token` would confirm a pending email, without using it."""
        return await peek_email_confirmation(self.redis, token) is not None

    async def confirm_email(self, *, token: str, origin: Origin) -> bool:
        """
        Make the pending email `token` confirms the user's recovery email, and commit.

        Returns False, changing nothing, if the link expired, was used or replaced, or the user
        is deleted; the link is used up either way. Records an `email_set` audit event with the
        old hash, and cancels any live password reset.
        """
        pending = await take_email_confirmation(self.redis, token)
        if pending is None:
            return False
        locked = await lock_user(self.session, pending.user_id, with_email_hash=True)
        if locked.deleted_at is not None:
            return False
        record_audit_event(
            self.session,
            action=AuditAction.EMAIL_SET,
            origin=origin,
            actor_id=locked.id,
            details={"old_hash": locked.email_hash},
        )
        locked.email_hash = pending.email_hash
        locked.email_note = pending.note
        await self.session.commit()
        await cancel_password_reset(self.redis, locked.id)
        return True

    async def request_password_reset(
        self, *, username: str, email: str, origin: Origin
    ) -> OutgoingMail | None:
        """
        Create a reset link for the user `username` names if `email` is their recovery email,
        and commit; return the mail carrying it, or `None`.

        Every outcome costs one hash verify and records a `password_reset_requested` audit
        event, so the caller can show the same page for all of them. Raises `RateLimited`,
        before any hashing, past the client network's or the username's attempt limit.
        """
        username = username.strip()
        network_key = rate_limit_key("reset", client_network(origin.ip or ""))
        if await count_attempt(self.redis, network_key) > self.settings.reset_ip_limit:
            raise RateLimited(await retry_after(self.redis, network_key))
        # usernames are case-insensitive, so every case variant shares a count
        username_key = rate_limit_key("reset-username", username.lower())
        if await count_attempt(self.redis, username_key) > self.settings.reset_username_limit:
            raise RateLimited(await retry_after(self.redis, username_key))

        # a malformed address is passed on too: it fails to verify after the same work
        user = await find_user_by_email(self.session, username=username, email=email)
        # looked up on every path, so a match takes no fewer queries than a miss
        named = await get_user_by_username(self.session, username)
        record_audit_event(
            self.session,
            action=AuditAction.PASSWORD_RESET_REQUESTED,
            origin=origin,
            actor_id=named.id if named is not None else None,
            attempted_username=username,
        )
        await self.session.commit()
        if user is None:
            return None

        token = await create_password_reset(self.redis, user.id)
        body = (
            f"Someone asked to reset the password for {user.username} "
            f"on {self.settings.site_name}.\n\n"
            f"Choose a new password here:\n{self.settings.site_url}/password-reset/{token}\n\n"
            "The link expires in 1 hour. "
            "If you didn't ask for this, ignore this email; your password hasn't changed.\n"
        )
        return OutgoingMail(
            to=email.strip(), subject=f"Reset your {self.settings.site_name} password", body=body
        )

    async def send_reset_mail(self, mail: OutgoingMail) -> None:
        """Send `mail`; a failure is logged, not raised, as the response has already gone."""
        try:
            await self.mailer.send(to=mail.to, subject=mail.subject, body=mail.body)
        except MailFailed:
            logger.warning("password reset mail not sent")

    async def reset_token_live(self, token: str) -> bool:
        """Return whether `token` would reset a password, without using it."""
        return await peek_password_reset(self.redis, token) is not None

    async def reset_password(
        self,
        *,
        token: str,
        password: str,
        password_confirm: str,
        end_other_sessions: bool,
        old_login_token: str | None,
        origin: Origin,
    ) -> str:
        """
        Set the password of the user `token` resets, commit, and return a new login session
        token for them.

        Raises `PasswordResetExpired` if the link expired, was used or replaced, or the user is
        deleted; `PasswordResetInvalid` for a refused password, leaving the link usable. Records
        a `password_reset` audit event, cancels any pending recovery email, clears the
        username's login failure counts from every client and from this client's network, and
        ends the session `old_login_token` names. With `end_other_sessions`, also ends every
        other session of the user.
        """
        if await peek_password_reset(self.redis, token) is None:
            raise PasswordResetExpired
        password = normalize_secret(password)
        errors = {}
        try:
            validate_password(password)
        except ValueError as error:
            errors["password"] = str(error)
        if password != normalize_secret(password_confirm):
            errors["password_confirm"] = PASSWORDS_DIFFER
        if errors:
            raise PasswordResetInvalid(errors)

        # another request can take the token between the peek and here
        user_id = await take_password_reset(self.redis, token)
        if user_id is None:
            raise PasswordResetExpired
        # hashed before the lock, so the lock isn't held through the hash
        password_hash = await hash_secret(password)
        user = await lock_user(self.session, user_id)
        if user.deleted_at is not None:
            raise PasswordResetExpired
        user.password_hash = password_hash
        record_audit_event(
            self.session,
            action=AuditAction.PASSWORD_RESET,
            origin=origin,
            actor_id=user.id,
            details={"other_sessions_ended": end_other_sessions},
        )
        await self.session.commit()
        await cancel_email_confirmation(self.redis, user.id)

        # only a deleted user has no username
        username = (user.username or "").lower()
        network = client_network(origin.ip or "")
        await clear_attempts(
            self.redis,
            rate_limit_key("login-failure-username", username),
            rate_limit_key("login-failure", f"{network}\n{username}"),
        )
        if old_login_token is not None:
            await delete_login_session(self.redis, old_login_token)
        login_token = await create_login_session(self.redis, user.id)
        if end_other_sessions:
            await end_other_login_sessions(self.redis, user.id, keep_token=login_token)
        return login_token
