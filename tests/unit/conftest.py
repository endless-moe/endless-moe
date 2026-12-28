import builtins
import os
from datetime import timedelta
from typing import cast
from unittest.mock import MagicMock

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.models import Comment, Post
from tests.unit.builders import make_comment, make_post
from tests.unit.mocks import reused_autospec

# the app reads settings per request in middleware; unit tests never connect to these
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://unit-tests/unused")
os.environ.setdefault("REDIS_URL", "redis://unit-tests/unused")
os.environ.setdefault("SITE_URL", "http://testserver")  # TestClient's default Host


class FakeRedis:
    """
    Dict-backed stand-in for the Redis commands the app and tests use.

    Records expiry for `ttl` but never applies it. Sets live in `_sets`, apart from string
    values in `_data`; the key commands see both.
    """

    def __init__(self) -> None:
        self._data: dict[str, bytes] = {}
        self._sets: dict[str, set[bytes]] = {}
        self._expiry: dict[str, timedelta] = {}

    def _has(self, key: str) -> bool:
        return key in self._data or key in self._sets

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
        if not self._has(key) or (nx and key in self._expiry):
            return False
        self._expiry[key] = time
        return True

    async def getdel(self, key: str) -> bytes | None:
        value = self._data.pop(key, None)
        self._expiry.pop(key, None)
        return value

    async def exists(self, *keys: str) -> int:
        return sum(self._has(key) for key in keys)

    async def delete(self, *keys: str) -> int:
        deleted = 0
        for key in keys:
            deleted += self._has(key)
            self._data.pop(key, None)
            self._sets.pop(key, None)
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
        if not self._has(key):
            return -2
        expiry = self._expiry.get(key)
        return -1 if expiry is None else int(expiry.total_seconds())

    async def dbsize(self) -> int:
        return len(self._data) + len(self._sets)

    async def sadd(self, key: str, *values: str) -> int:
        members = self._sets.setdefault(key, set())
        added = {value.encode() for value in values} - members
        members |= added
        return len(added)

    async def srem(self, key: str, *values: str) -> int:
        members = self._sets.get(key, set())
        removed = members & {value.encode() for value in values}
        members -= removed
        if not members:
            # Valkey removes a set once it's empty
            await self.delete(key)
        return len(removed)

    async def smembers(self, key: str) -> builtins.set[bytes]:
        return set(self._sets.get(key, set()))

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
    return reused_autospec(AsyncSession)


@pytest.fixture
def post() -> Post:
    """Return `make_post`'s post with every default."""
    return make_post()


@pytest.fixture
def comment() -> Comment:
    """Return `make_comment`'s comment with every default."""
    return make_comment()
