from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str
    redis_url: str
    # defaults to production so a missing variable keeps every protection on
    environment: Literal["local", "production"] = "production"
    # attempts allowed per rate-limit window (an hour); see services/rate_limits.py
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
    # days an unused invite code stays valid
    invite_expiry_days: int = 10
    # commit the image was built from, set at build time in docker/api.Dockerfile, not in .env
    git_commit: str | None = None

    @property
    def is_local(self) -> bool:
        """Whether this is local development over plain HTTP, without the HTTPS-only protections."""
        return self.environment == "local"


@lru_cache
def get_settings() -> Settings:
    return Settings()
