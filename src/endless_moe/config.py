from datetime import timedelta
from email.utils import formataddr
from functools import lru_cache
from typing import Literal, cast
from urllib.parse import urlsplit

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str
    redis_url: str
    # canonical origin of this deployment, e.g. https://endless.moe, stored without a trailing
    # "/". Every absolute URL is built from it, never from the request's Host; its hostname is
    # the only one TrustedHostMiddleware allows
    site_url: str
    # the site's name in page titles, the header, and mail
    site_name: str = "endless.moe"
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
    # failed current-password checks per user, counted together across password change, the
    # recovery email forms, and account deletion
    reauth_failure_limit: int = 6
    # posts created per user; refused submissions don't count
    post_user_limit: int = 10
    # conversations started per user; refused starts don't count, replies aren't limited
    conversation_user_limit: int = 10
    # reports submitted per user; refused reports don't count. High on purpose: it stops scripted
    # floods, never a person reporting by hand
    report_user_limit: int = 100
    # Markdown previews per user per minute, not per hour; see services/previews.py
    preview_user_limit: int = 60
    # recovery email confirm links sent per user
    email_confirm_send_limit: int = 5
    # password reset requests per client network
    reset_ip_limit: int = 10
    # password reset requests per username, lowercased, from every client; also caps the reset
    # emails one account's owner can be sent
    reset_username_limit: int = 3
    # "none" refuses every message (see connectors/mail.py); "console" prints messages with
    # their live links, so only a local environment may use it; "resend" sends through Resend
    # and needs `resend_api_key`
    mail_backend: Literal["none", "console", "resend"] = "none"
    # Resend API key, sending access only; see docs/deploy.md
    resend_api_key: SecretStr | None = None
    # From header of sent mail; unset, `mail_sender` builds one from site_name and site_url's
    # host. Its domain must be verified in Resend
    mail_from: str | None = None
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
    # seconds a post visit row is kept after the visit, the period the privacy policy states:
    # 90 days
    post_visit_retention_seconds: int = 90 * 24 * 60 * 60
    # seconds before the page view a post visit is recorded at. A comment's created_at is its
    # transaction's start, so a comment committing just after a view can carry an earlier time;
    # this keeps it new on the next visit
    visit_lookback_seconds: int = 5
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

    @model_validator(mode="after")
    def _check_mail_backend(self) -> Settings:
        if self.mail_backend == "console" and self.environment != "local":
            raise ValueError('mail_backend "console" is only allowed when environment is "local"')
        if self.mail_backend == "resend" and self.resend_api_key is None:
            raise ValueError('mail_backend "resend" needs resend_api_key')
        return self

    @property
    def site_host(self) -> str:
        """Lowercased hostname of `site_url`, without the port."""
        # set: the validator rejects a URL without one
        return cast(str, urlsplit(self.site_url).hostname)

    @property
    def mail_sender(self) -> str:
        """`mail_from`, or `"<site_name>" <noreply@<site_host>>` when it's unset or empty."""
        return self.mail_from or formataddr((self.site_name, f"noreply@{self.site_host}"))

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
    def post_visit_retention(self) -> timedelta:
        return timedelta(seconds=self.post_visit_retention_seconds)

    @property
    def visit_lookback(self) -> timedelta:
        return timedelta(seconds=self.visit_lookback_seconds)

    @property
    def is_local(self) -> bool:
        """Whether this is local development over plain HTTP, without the HTTPS-only protections."""
        return self.environment == "local"


@lru_cache
def get_settings() -> Settings:
    return Settings()
