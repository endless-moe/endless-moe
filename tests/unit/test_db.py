from typing import Any, cast

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Insert

from endless_moe.db import (
    MAX_SLUG_ATTEMPTS,
    create_engine,
    create_session_factory,
    insert_with_slug,
)
from endless_moe.models import User


class _Result:
    def __init__(self, row: object | None) -> None:
        self.row = row

    def scalar_one_or_none(self) -> object | None:
        return self.row


class FakeSession:
    """Records insert statements; the first `collisions` of them return no row."""

    def __init__(self, collisions: int) -> None:
        self.collisions = collisions
        self.statements: list[Insert] = []

    async def execute(self, statement: Insert) -> _Result:
        self.statements.append(statement)
        if len(self.statements) <= self.collisions:
            return _Result(None)
        return _Result(User(slug=self.slugs[-1]))

    @property
    def slugs(self) -> list[str]:
        return [str(s.compile().params["slug"]) for s in self.statements]


async def _insert(session: FakeSession, **values: Any) -> User:
    return await insert_with_slug(cast(AsyncSession, session), User, **values)


async def test_inserts_at_base_length() -> None:
    session = FakeSession(collisions=0)

    user = await _insert(session, username="someone", password_hash="x")

    assert [len(s) for s in session.slugs] == [User.slug_length]
    assert user.slug == session.slugs[0]


async def test_grows_one_character_per_collision() -> None:
    session = FakeSession(collisions=2)

    user = await _insert(session, username="someone", password_hash="x")

    base = User.slug_length
    assert [len(s) for s in session.slugs] == [base, base + 1, base + 2]
    assert user.slug == session.slugs[-1]


async def test_retry_draws_fresh_slug() -> None:
    session = FakeSession(collisions=1)

    await _insert(session, username="someone", password_hash="x")

    first, second = session.slugs
    assert not second.startswith(first)


async def test_gives_up_after_max_attempts() -> None:
    session = FakeSession(collisions=MAX_SLUG_ATTEMPTS)

    with pytest.raises(RuntimeError, match="no free slug"):
        await _insert(session, username="someone", password_hash="x")

    assert len(session.statements) == MAX_SLUG_ATTEMPTS


async def test_only_slug_conflicts_are_absorbed() -> None:
    session = FakeSession(collisions=0)

    await _insert(session, username="someone", password_hash="x")

    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    sql = str(session.statements[0].compile(dialect=dialect))
    assert "ON CONFLICT (slug) DO NOTHING" in sql
    assert "RETURNING" in sql


def test_engine_hides_bound_parameters() -> None:
    # creating an engine does not connect
    engine = create_engine("postgresql+asyncpg://user:pass@localhost/db")

    assert engine.sync_engine.hide_parameters is True


def test_session_factory_keeps_objects_after_commit() -> None:
    engine = create_engine("postgresql+asyncpg://user:pass@localhost/db")

    assert create_session_factory(engine).kw["expire_on_commit"] is False
