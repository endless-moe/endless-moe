from datetime import timedelta
from functools import lru_cache
from typing import Literal, cast
from urllib.parse import urlsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str
    redis_url: str
    # canonical origin of this deployment, e.g. https://endless.moe, stored without a trailing
    # "/". Every absolute URL is built from it, never from the request's Host; its hostname is
    # the only one TrustedHostMiddleware allows
    site_url: str
    # defaults to production so a missing variable keeps every protection on
    environment: Literal["local", "production"] = "production"
    # attempts allowed per rate-limit window (an hour); see data/rate_limits.py
    login_ip_limit: int = 20
    # failed logins per client network and username; reaching it locks that pair out for
    # `login_failure_lockout_minutes`
    login_failure_limit: int = 6
    login_failure_lockout_minutes: int = 60
    # failed logins per username from every client, against guessing spread over many
    login_username_failure_limit: int = 100
    register_ip_limit: int = 10
    # failed account deletions per user: each is a password check
    delete_account_failure_limit: int = 6
    # posts created per user; refused submissions don't count
    post_user_limit: int = 10
    # Markdown previews per user per minute, not per hour; see services/previews.py
    preview_user_limit: int = 60
    # days an unused invite code stays valid
    invite_expiry_days: int = 10
    # seconds after creation in which an edit overwrites in place: the post or comment isn't
    # marked edited and the earlier version isn't saved. Also how long a post's title stays
    # editable
    edit_grace_seconds: int = 300
    # seconds a deleted post or comment, and a version an edit replaced, are kept before the
    # purge erases them: 30 days
    purge_retention_seconds: int = 30 * 24 * 60 * 60
    # audit log retention, the periods the privacy policy states: IP, user agent and attempted
    # username are blanked on every row after 90 days; login, failed login and logout rows are
    # deleted after a year
    audit_scrub_seconds: int = 90 * 24 * 60 * 60
    audit_delete_seconds: int = 365 * 24 * 60 * 60
    # commit the image was built from, set at build time in docker/api.Dockerfile, not in .env
    git_commit: str | None = None

    @field_validator("site_url")
    @classmethod
    def _check_site_url(cls, value: str) -> str:
        parts = urlsplit(value)
        _ = parts.port  # raises ValueError on a non-numeric or out-of-range port
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.path not in ("", "/")
            # a bare "?" or "#" parses as an empty query or fragment
            or "?" in value
            or "#" in value
            or parts.username is not None
            or parts.password is not None
        ):
            raise ValueError("must be an http(s) origin: scheme, host and optional port only")
        return value.removesuffix("/")

    @property
    def site_host(self) -> str:
        """Lowercased hostname of `site_url`, without the port."""
        # set: the validator rejects a URL without one
        return cast(str, urlsplit(self.site_url).hostname)

    @property
    def edit_grace(self) -> timedelta:
        return timedelta(seconds=self.edit_grace_seconds)

    @property
    def purge_retention(self) -> timedelta:
        return timedelta(seconds=self.purge_retention_seconds)

    @property
    def audit_scrub_after(self) -> timedelta:
        return timedelta(seconds=self.audit_scrub_seconds)

    @property
    def audit_delete_after(self) -> timedelta:
        return timedelta(seconds=self.audit_delete_seconds)

    @property
    def is_local(self) -> bool:
        """Whether this is local development over plain HTTP, without the HTTPS-only protections."""
        return self.environment == "local"


@lru_cache
def get_settings() -> Settings:
    return Settings()
