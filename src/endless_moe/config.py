from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str
    redis_url: str
    # defaults to production so a missing variable keeps every protection on
    environment: Literal["local", "production"] = "production"

    @property
    def is_local(self) -> bool:
        """Whether this is local development over plain HTTP, without the HTTPS-only protections."""
        return self.environment == "local"


@lru_cache
def get_settings() -> Settings:
    return Settings()
