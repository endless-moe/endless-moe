import os
from datetime import timedelta
from typing import cast
from unittest.mock import MagicMock, create_autospec

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

# the app reads settings per request in middleware; unit tests never connect to these
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://unit-tests/unused")
os.environ.setdefault("REDIS_URL", "redis://unit-tests/unused")
os.environ.setdefault("SITE_URL", "http://testserver")  # TestClient's default Host


class FakeRedis:
    """
    Dict-backed stand-in for the Redis commands the app and tests use.

    Records expiry for `ttl` but never applies it.
    """

    def __init__(self) -> None:
        self._data: dict[str, bytes] = {}
        self._expiry: dict[str, timedelta] = {}

    async def set(
        self, key: str, value: str | int, ex: timedelta | None = None, get: bool = False
    ) -> bytes | None:
        previous = self._data.get(key)
        self._data[key] = str(value).encode()
        self._expiry.pop(key, None)
        if ex is not None:
            self._expiry[key] = ex
        return previous if get else None

    async def get(self, key: str) -> bytes | None:
        return self._data.get(key)

    async def incr(self, key: str) -> int:
        # keeps any expiry, as real Redis does
        value = int(self._data.get(key, b"0")) + 1
        self._data[key] = str(value).encode()
        return value

    async def expire(self, key: str, time: timedelta, nx: bool = False) -> bool:
        if key not in self._data or (nx and key in self._expiry):
            return False
        self._expiry[key] = time
        return True

    async def getdel(self, key: str) -> bytes | None:
        value = self._data.pop(key, None)
        self._expiry.pop(key, None)
        return value

    async def exists(self, *keys: str) -> int:
        return sum(key in self._data for key in keys)

    async def delete(self, *keys: str) -> int:
        deleted = 0
        for key in keys:
            deleted += key in self._data
            self._data.pop(key, None)
            self._expiry.pop(key, None)
        return deleted

    async def execute_command(self, *args: str) -> int:
        # only the Valkey commands redis-py has no method for
        match args:
            case ("DELIFEQ", key, value):
                if self._data.get(key) != value.encode():
                    return 0
                return await self.delete(key)
        raise NotImplementedError(args)

    async def ttl(self, key: str) -> int:
        # real Redis: -2 for a missing key, -1 for a key without expiry
        if key not in self._data:
            return -2
        expiry = self._expiry.get(key)
        return -1 if expiry is None else int(expiry.total_seconds())

    async def dbsize(self) -> int:
        return len(self._data)

    async def ping(self) -> bool:
        return True


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def redis() -> Redis:
    """Return a `FakeRedis`, typed as `Redis`; tests check it through Redis commands."""
    return cast(Redis, FakeRedis())


@pytest.fixture
def session() -> MagicMock:
    """Return a mock `AsyncSession`, autospecced so unknown methods and bad calls fail."""
    mock: MagicMock = create_autospec(AsyncSession, instance=True)
    return mock
