"""
Recovery emails and password resets.

The typed address is only hashed and passed to the mailer. It's never stored, logged or put in an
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
    """`errors` maps form fields to messages."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__(f"email change invalid: {', '.join(errors)}")
        self.errors = errors


class PasswordResetInvalid(Exception):
    """`errors` maps form fields to messages."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__(f"password reset invalid: {', '.join(errors)}")
        self.errors = errors


class PasswordResetExpired(Exception):
    """The reset link expired, was used or replaced, or its user is deleted."""


@dataclass(frozen=True)
class OutgoingMail:
    """
    A mail to send after the response.

    The repr hides the address and the body to keep them out of logs. The body can have a live
    password reset link.
    """

    to: str
    subject: str
    body: str

    def __repr__(self) -> str:
        return f"OutgoingMail(to=<redacted>, subject={self.subject!r}, body=<redacted>)"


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
    Mail a confirm link for a new recovery email. It replaces any earlier pending one.

    Nothing stays pending if the mail can't be sent.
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
        # the viewer was loaded from this row earlier in the request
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
        Mail a confirm link to a new recovery email. It takes effect when the link is used.

        Wrong passwords share a limit with the other settings forms that ask for the current
        password. Links have their own limit.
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
        Remove the user's recovery email and its note.

        Any pending email or password reset is cancelled even if no email was set. Wrong passwords
        share a limit with the other settings forms that ask for the current password.
        """
        failures = rate_limit_key("reauth-failure", str(actor.id))
        if await attempt_count(self.redis, failures) >= self.settings.reauth_failure_limit:
            raise RateLimited(await retry_after(self.redis, failures))
        # a logged-in user always has a username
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
        """Check a confirm link without using it up."""
        return await peek_email_confirmation(self.redis, token) is not None

    async def confirm_email(self, *, token: str, origin: Origin) -> bool:
        """
        Use a confirm link to set the user's recovery email.

        Returns False if the link expired, was used or replaced, or its user is deleted.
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
        Create a reset link and return the mail to send.

        Returns None if `email` isn't the user's recovery email. The caller has to show the same
        page either way and send the mail after the response. Otherwise the page or its timing would
        reveal whether the username and email match. Every outcome verifies one hash for the same
        reason.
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
        """Send `mail`. Failures are only logged because the response has already been sent."""
        try:
            await self.mailer.send(to=mail.to, subject=mail.subject, body=mail.body)
        except MailFailed:
            logger.warning("password reset mail not sent")

    async def reset_token_live(self, token: str) -> bool:
        """Check a reset link without using it up."""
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
        Set a new password with a reset link and return a new login session token.

        The link still works after an invalid password.

        Clears the username's failed login counts overall and for this network. Lockouts on other
        networks stay.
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
