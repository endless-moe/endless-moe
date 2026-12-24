"""
Registration, login, logout, and password change: the operations the auth routes perform.

Each operation commits its own work; the user and session primitives it calls don't.

Login and registration are rate limited per client network (`client_network`). Failed logins
are also limited per client network and username, and per username from every client. Counts
are checked before any password hashing: each hash or verify costs an Argon2 pass.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.connectors.mail import Mailer, MailFailed
from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.email_confirmations import cancel_email_confirmation
from endless_moe.data.group_subscriptions import subscribe_to_all_groups
from endless_moe.data.invites import (
    invite_code_is_live,
    lock_live_invite_code,
    mark_invite_code_used,
)
from endless_moe.data.login_sessions import (
    create_login_session,
    delete_login_session,
    end_other_login_sessions,
    login_session_user_id,
)
from endless_moe.data.password_resets import cancel_password_reset
from endless_moe.data.rate_limits import (
    RateLimited,
    attempt_count,
    clear_attempts,
    count_attempt,
    extend_window,
    rate_limit_key,
    retry_after,
)
from endless_moe.data.users import (
    UsernameTaken,
    authenticate,
    create_user,
    get_user_by_username,
    load_viewer,
    lock_user,
    prepare_credentials,
    username_is_taken,
    validate_password,
)
from endless_moe.lib.emails import is_valid_email, normalize_email
from endless_moe.lib.hashing import hash_secret, normalize_secret
from endless_moe.lib.invite_codes import normalize_invite_code
from endless_moe.lib.network import client_network
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.user import User, validate_email_note
from endless_moe.models.viewer import Viewer
from endless_moe.services.recovery import (
    INVALID_EMAIL,
    PASSWORDS_DIFFER,
    send_email_confirmation,
)
from endless_moe.services.users import WRONG_PASSWORD

logger = logging.getLogger(__name__)

INVITE_CODE_INVALID = "That invite code isn't valid."


class RegistrationInvalid(Exception):
    """
    Registration refused; `errors` maps form field names to messages.

    `username`, `invite_code`, and `email_note` are the submitted values, stripped, for
    re-rendering the form. The email isn't carried: it's never put back into the page.
    """

    def __init__(
        self, username: str, invite_code: str, errors: dict[str, str], email_note: str = ""
    ) -> None:
        super().__init__(f"registration invalid: {', '.join(errors)}")
        self.username = username
        self.invite_code = invite_code
        self.email_note = email_note
        self.errors = errors


class PasswordChangeInvalid(Exception):
    """Password change refused; `errors` maps form field names to messages."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__(f"password change invalid: {', '.join(errors)}")
        self.errors = errors


class Registration(NamedTuple):
    user: User
    # None when no email was given; False when the confirm mail wasn't sent
    confirmation_sent: bool | None


class AuthService:
    def __init__(
        self, session: AsyncSession, redis: Redis, settings: Settings, mailer: Mailer
    ) -> None:
        self.session = session
        self.redis = redis
        self.settings = settings
        self.mailer = mailer

    async def _count_client_attempt(self, action: str, network: str, limit: int) -> None:
        key = rate_limit_key(action, network)
        if await count_attempt(self.redis, key) > limit:
            raise RateLimited(await retry_after(self.redis, key))

    async def _check_failures(self, key: str, limit: int) -> None:
        if await attempt_count(self.redis, key) >= limit:
            raise RateLimited(await retry_after(self.redis, key))

    async def register(
        self,
        *,
        invite_code: str,
        username: str,
        password: str,
        password_confirm: str,
        email: str,
        email_note: str,
        origin: Origin,
    ) -> Registration:
        """
        Create a user subscribed to every group, redeem `invite_code`, and commit both.

        Raises `RegistrationInvalid` with only the invite code error if the code isn't live,
        without checking the other fields; otherwise with every field error. Redeeming takes
        one from the creator's `invites_available`, unless the creator is an admin.

        `email` is optional (blank after stripping means none). When given, its confirm link
        is mailed after the commit; a failed send leaves the registration in place and is
        reported as `confirmation_sent=False`.

        The code is locked only after the password is hashed, so the lock isn't held through
        the hash; a code redeemed or expired in between is refused as invalid.

        Every attempt counts toward the client's limit, refused ones included; past it, raises
        `RateLimited` without checking the code or the fields.

        Records a `register` audit event only when the user is created.
        """
        await self._count_client_attempt(
            "register", client_network(origin.ip or ""), self.settings.register_ip_limit
        )
        invite_code = invite_code.strip()
        email_note = email_note.strip()
        code = normalize_invite_code(invite_code)
        expiry = timedelta(days=self.settings.invite_expiry_days)
        invite_error = {"invite_code": INVITE_CODE_INVALID}
        if code is None or not await invite_code_is_live(self.session, code=code, expiry=expiry):
            raise RegistrationInvalid(username.strip(), invite_code, invite_error, email_note)

        username, password, errors = prepare_credentials(username, password)
        if password != normalize_secret(password_confirm):
            errors["password_confirm"] = "Passwords don't match."
        has_email = bool(email.strip())
        if has_email and not is_valid_email(normalize_email(email)):
            errors["email"] = INVALID_EMAIL
        validated_note = None
        try:
            validated_note = validate_email_note(email_note)
        except ValueError as error:
            errors["email_note"] = str(error)
        # taken name will return before trying to hash password
        if not errors and await username_is_taken(self.session, username):
            errors["username"] = str(UsernameTaken(username))
        if errors:
            raise RegistrationInvalid(username, invite_code, errors, email_note)

        password_hash = await hash_secret(password)
        invite = await lock_live_invite_code(self.session, code=code, expiry=expiry)
        if invite is None:
            raise RegistrationInvalid(username, invite_code, invite_error, email_note)
        try:
            user = await create_user(self.session, username=username, password_hash=password_hash)
        except UsernameTaken as error:
            raise RegistrationInvalid(
                username, invite_code, {"username": str(error)}, email_note
            ) from error
        await subscribe_to_all_groups(self.session, user_id=user.id, at=datetime.now(UTC))
        mark_invite_code_used(invite, user=user)
        creator = await lock_user(self.session, invite.user_id)
        if not creator.is_admin:
            creator.invites_available = max(0, creator.invites_available - 1)
        record_audit_event(
            self.session,
            action=AuditAction.REGISTER,
            origin=origin,
            actor_id=user.id,
            target_user_id=creator.id,
            details={"invite_code": code},
        )
        await self.session.commit()

        if not has_email:
            return Registration(user, None)
        try:
            await send_email_confirmation(
                self.redis,
                self.mailer,
                self.settings,
                user_id=user.id,
                username=username,
                email=email,
                note=validated_note,
            )
        except MailFailed:
            logger.warning("registration confirm mail not sent for user %d", user.id)
            return Registration(user, False)
        return Registration(user, True)

    async def log_in(
        self, *, username: str, password: str, old_token: str | None, origin: Origin
    ) -> str | None:
        """
        Return a new login session token, or `None` if the credentials are wrong.

        Ends the session `old_token` names. Always issuing a new token prevents session
        fixation: a token someone else set in the browser before login never becomes valid.

        Raises `RateLimited`, without verifying the password, past the client's attempt limit
        or either failure limit. The failure that reaches the client's limit for a username
        locks that client out of it for `login_failure_lockout_minutes`. The per-username limit is
        high, so one client can't lock an account's owner out: it reaches its own attempt
        limit first.

        Records a `login` or `login_failed` audit event once the password has been checked.
        """
        network = client_network(origin.ip or "")
        await self._count_client_attempt("login", network, self.settings.login_ip_limit)
        # same handling as registration, so the password verifies as it was hashed
        username = username.strip()
        # usernames are case-insensitive, so every case variant shares a count
        username_lower = username.lower()
        client_failures = rate_limit_key("login-failure", f"{network}\n{username_lower}")
        username_failures = rate_limit_key("login-failure-username", username_lower)
        await self._check_failures(client_failures, self.settings.login_failure_limit)
        await self._check_failures(username_failures, self.settings.login_username_failure_limit)

        user = await authenticate(self.session, username=username, password=password)
        if user is None:
            failures = await count_attempt(self.redis, client_failures)
            if failures >= self.settings.login_failure_limit:
                lockout = timedelta(minutes=self.settings.login_failure_lockout_minutes)
                await extend_window(self.redis, client_failures, lockout)
            await count_attempt(self.redis, username_failures)
            named = await get_user_by_username(self.session, username)
            record_audit_event(
                self.session,
                action=AuditAction.LOGIN_FAILED,
                origin=origin,
                actor_id=named.id if named is not None else None,
                attempted_username=username,
            )
            await self.session.commit()
            return None
        record_audit_event(self.session, action=AuditAction.LOGIN, origin=origin, actor_id=user.id)
        # also persists a rehash from authenticate
        await self.session.commit()

        if old_token is not None:
            await delete_login_session(self.redis, old_token)
        return await create_login_session(self.redis, user.id)

    async def log_out(self, token: str | None, origin: Origin) -> None:
        """End the session `token` names, recording a `logout` event if it named a user."""
        if token is None:
            return
        user_id = await login_session_user_id(self.redis, token)
        await delete_login_session(self.redis, token)
        if user_id is not None:
            record_audit_event(
                self.session, action=AuditAction.LOGOUT, origin=origin, actor_id=user_id
            )
            await self.session.commit()

    async def change_password(
        self,
        *,
        actor: Viewer,
        current_password: str,
        password: str,
        password_confirm: str,
        end_other_sessions: bool,
        old_token: str | None,
        origin: Origin,
    ) -> str:
        """
        Set `actor`'s password, commit, and return a new login session token for them.

        Raises `RateLimited`, checking nothing, once the user has failed `reauth_failure_limit`
        current-password checks in the window, a count shared with the other settings forms
        that check the current password. Raises `PasswordChangeInvalid` with the new password
        errors, or else for a wrong current password, which counts as a failure. The new
        password may equal the current one.

        Records a `password_changed` audit event, ends the session `old_token` names, and with
        `end_other_sessions` every other session of the user. Clears the username's login
        failure counts from every client and from this client's network, and cancels any live
        password reset and any pending recovery email.
        """
        failures = rate_limit_key("reauth-failure", str(actor.id))
        await self._check_failures(failures, self.settings.reauth_failure_limit)

        password = normalize_secret(password)
        errors = {}
        try:
            validate_password(password)
        except ValueError as error:
            errors["password"] = str(error)
        if password != normalize_secret(password_confirm):
            errors["password_confirm"] = PASSWORDS_DIFFER
        if errors:
            raise PasswordChangeInvalid(errors)

        # a logged-in user always has a username
        username = actor.username or ""
        if await authenticate(self.session, username=username, password=current_password) is None:
            await count_attempt(self.redis, failures)
            raise PasswordChangeInvalid({"current_password": WRONG_PASSWORD})

        # hashed before the lock, so the lock isn't held through the hash
        password_hash = await hash_secret(password)
        locked = await lock_user(self.session, actor.id)
        if locked.deleted_at is not None:
            # deleted by a concurrent request since the password check
            raise PasswordChangeInvalid({"current_password": WRONG_PASSWORD})
        locked.password_hash = password_hash
        record_audit_event(
            self.session,
            action=AuditAction.PASSWORD_CHANGED,
            origin=origin,
            actor_id=actor.id,
            details={"other_sessions_ended": end_other_sessions},
        )
        await self.session.commit()

        if old_token is not None:
            await delete_login_session(self.redis, old_token)
        new_token = await create_login_session(self.redis, actor.id)
        if end_other_sessions:
            await end_other_login_sessions(self.redis, actor.id, keep_token=new_token)
        username_lower = username.lower()
        network = client_network(origin.ip or "")
        await clear_attempts(
            self.redis,
            rate_limit_key("login-failure-username", username_lower),
            rate_limit_key("login-failure", f"{network}\n{username_lower}"),
        )
        await cancel_password_reset(self.redis, actor.id)
        await cancel_email_confirmation(self.redis, actor.id)
        return new_token

    async def current_user(self, token: str | None) -> Viewer | None:
        """
        Return the user `token` logs in as.

        A session whose user is gone or deleted counts as none: account deletion ends only the
        deleting request's session.
        """
        if token is None:
            return None
        user_id = await login_session_user_id(self.redis, token)
        if user_id is None:
            return None
        return await load_viewer(self.session, user_id, datetime.now(UTC))
