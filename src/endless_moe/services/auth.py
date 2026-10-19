"""
Registration, login, and logout: the operations the auth routes perform.

Each operation commits its own work; the user and session primitives it calls don't.

Login and registration are rate limited per client network (`client_network`). Failed logins
are also limited per client network and username, and per username from every client. Counts
are checked before any password hashing: each hash or verify costs an Argon2 pass.
"""

from datetime import timedelta

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.lib.hashing import hash_secret, normalize_secret
from endless_moe.lib.network import client_network
from endless_moe.models.user import User, validate_username
from endless_moe.services.login_sessions import (
    create_login_session,
    delete_login_session,
    login_session_user_id,
)
from endless_moe.services.rate_limits import (
    RateLimited,
    attempt_count,
    count_attempt,
    extend_window,
    rate_limit_key,
    retry_after,
)
from endless_moe.services.users import (
    UsernameTaken,
    authenticate,
    create_user,
    get_user,
    username_is_taken,
    validate_password,
)


class RegistrationInvalid(Exception):
    """Registration refused; `errors` maps form field names to messages."""

    def __init__(self, username: str, errors: dict[str, str]) -> None:
        super().__init__(f"registration invalid: {', '.join(errors)}")
        self.username = username
        self.errors = errors


def _validate(username: str, password: str, password_confirm: str) -> dict[str, str]:
    errors = {}
    try:
        validate_username(username)
    except ValueError as error:
        errors["username"] = str(error)
    try:
        validate_password(password)
    except ValueError as error:
        errors["password"] = str(error)
    if password != password_confirm:
        errors["password_confirm"] = "Passwords don't match."
    return errors


class AuthService:
    def __init__(self, session: AsyncSession, redis: Redis, settings: Settings) -> None:
        self.session = session
        self.redis = redis
        self.settings = settings

    async def _count_client_attempt(self, action: str, network: str, limit: int) -> None:
        key = rate_limit_key(action, network)
        if await count_attempt(self.redis, key) > limit:
            raise RateLimited(await retry_after(self.redis, key))

    async def _check_failures(self, key: str, limit: int) -> None:
        if await attempt_count(self.redis, key) >= limit:
            raise RateLimited(await retry_after(self.redis, key))

    async def register(
        self, *, username: str, password: str, password_confirm: str, client_host: str
    ) -> User:
        """
        Create and commit a user, raising `RegistrationInvalid` with every field error.

        Every attempt counts toward the client's limit, refused ones included; past it, raises
        `RateLimited` without checking the fields.
        """
        await self._count_client_attempt(
            "register", client_network(client_host), self.settings.register_ip_limit
        )
        # strip the username only; passwords are normalized, never stripped
        username = username.strip()
        password = normalize_secret(password)
        errors = _validate(username, password, normalize_secret(password_confirm))
        # taken name will return before trying to hash password
        if not errors and await username_is_taken(self.session, username):
            errors["username"] = str(UsernameTaken(username))
        if errors:
            raise RegistrationInvalid(username, errors)

        try:
            user = await create_user(
                self.session, username=username, password_hash=await hash_secret(password)
            )
        except UsernameTaken as error:
            raise RegistrationInvalid(username, {"username": str(error)}) from error
        await self.session.commit()
        return user

    async def log_in(
        self, *, username: str, password: str, old_token: str | None, client_host: str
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
        """
        network = client_network(client_host)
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
            return None
        # persists a rehash from authenticate
        await self.session.commit()

        if old_token is not None:
            await delete_login_session(self.redis, old_token)
        return await create_login_session(self.redis, user.id)

    async def log_out(self, token: str | None) -> None:
        if token is not None:
            await delete_login_session(self.redis, token)

    async def current_user(self, token: str | None) -> User | None:
        """Return the user `token` logs in as; a session whose user is gone counts as none."""
        if token is None:
            return None
        user_id = await login_session_user_id(self.redis, token)
        if user_id is None:
            return None
        return await get_user(self.session, user_id)
