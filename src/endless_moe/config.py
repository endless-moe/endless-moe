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
    # origin of this deployment like https://endless.moe, saved without a trailing "/". absolute
    # URLs are built from it and never from the request's Host, which the client controls.
    # TrustedHostMiddleware only allows its hostname
    site_url: str
    # the site's name in page titles, the header, and mail
    site_name: str = "endless.moe"
    # defaults to production so a missing variable keeps every protection on
    environment: Literal["local", "production"] = "production"
    # login attempts per client network. this and the limits below are per hour unless noted
    login_ip_limit: int = 20
    # failed logins per client network and username. reaching it locks that network out of the
    # username for `login_failure_lockout_minutes`
    login_failure_limit: int = 6
    login_failure_lockout_minutes: int = 60
    # failed logins per username from all clients. stops guessing spread over many clients
    login_username_failure_limit: int = 100
    register_ip_limit: int = 10
    # failed current-password checks per user, counted together across every form that asks for it
    reauth_failure_limit: int = 6
    # posts created per user. rejected submissions don't count
    post_user_limit: int = 10
    # conversations started per user. rejected ones don't count and replies aren't limited
    conversation_user_limit: int = 10
    # reports submitted per user. rejected ones don't count. high enough that only scripted floods
    # reach it
    report_user_limit: int = 100
    # Markdown previews per user per minute, not per hour
    preview_user_limit: int = 60
    # tag suggestions fetched per user per minute, not per hour
    tag_suggest_user_limit: int = 120
    # recovery email confirm links sent per user
    email_confirm_send_limit: int = 5
    # password reset requests per client network
    reset_ip_limit: int = 10
    # password reset requests per username from all clients. also caps how many reset emails an
    # account's owner can be sent
    reset_username_limit: int = 3
    # "none" refuses every message. "console" prints messages with their live links, so it's only
    # allowed locally. "resend" sends through Resend and needs `resend_api_key`
    mail_backend: Literal["none", "console", "resend"] = "none"
    # needs sending access only. see docs/deploy.md
    resend_api_key: SecretStr | None = None
    # From header of sent mail. its domain has to be verified in Resend. `mail_sender` builds one if
    # this is unset
    mail_from: str | None = None
    # days an unused invite code stays valid
    invite_expiry_days: int = 10
    # how long after creation an edit isn't marked and doesn't save the earlier version. changing a
    # post's title after this needs a grant
    edit_grace_seconds: int = 300
    # how long deleted content and replaced versions are kept before the purge erases them
    purge_retention_seconds: int = 30 * 24 * 60 * 60
    # audit log retention. the privacy policy states both periods. scrubbing blanks the IP, user
    # agent, attempted username and old email hashes. only routine events like logins are deleted
    audit_scrub_seconds: int = 90 * 24 * 60 * 60
    audit_delete_seconds: int = 365 * 24 * 60 * 60
    # how long a post visit is kept after the visit. the privacy policy states this period
    post_visit_retention_seconds: int = 90 * 24 * 60 * 60
    # how long after creation a post or comment can be voted on. a daily job then deletes who voted
    # and keeps the total. the privacy policy states this period
    voting_period_seconds: int = 30 * 24 * 60 * 60
    # visits are recorded this long before the page view. a comment's created_at is when its
    # transaction started, so one that commits just after a view can have an earlier time. without
    # this it wouldn't show as new on the next visit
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
        # the validator rejects a URL without one
        return cast(str, urlsplit(self.site_url).hostname)

    @property
    def mail_sender(self) -> str:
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
    def voting_period(self) -> timedelta:
        return timedelta(seconds=self.voting_period_seconds)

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
