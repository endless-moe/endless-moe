from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.models import Group
from endless_moe.services.groups import GroupNotFound, get_group, list_group_paths, list_groups


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(statement.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))


async def test_list_groups_ordered_by_path(session: MagicMock) -> None:
    groups = [Group(path="anime"), Group(path="games")]
    session.scalars.return_value = groups

    assert await list_groups(cast(AsyncSession, session)) == groups
    assert session.scalars.await_args is not None
    assert "ORDER BY groups.path" in _sql(session.scalars.await_args.args[0])


async def test_list_group_paths(session: MagicMock) -> None:
    session.scalars.return_value = ["anime", "games"]

    assert await list_group_paths(cast(AsyncSession, session)) == {"anime", "games"}
    assert session.scalars.await_args is not None
    assert _sql(session.scalars.await_args.args[0]) == "SELECT groups.path \nFROM groups"


async def test_get_group_lowercases_path(session: MagicMock) -> None:
    group = Group(path="anime")
    session.scalar.return_value = group

    assert await get_group(cast(AsyncSession, session), "Anime") is group
    assert session.scalar.await_args is not None
    assert "WHERE groups.path = 'anime'" in _sql(session.scalar.await_args.args[0])


async def test_get_group_missing(session: MagicMock) -> None:
    session.scalar.return_value = None

    assert await get_group(cast(AsyncSession, session), "nope") is None


@pytest.mark.parametrize("path", ["", "an\x00ime", "anime.", "a" * 65])
async def test_get_group_not_a_path(session: MagicMock, path: str) -> None:
    assert await get_group(cast(AsyncSession, session), path) is None
    session.scalar.assert_not_awaited()


def test_group_not_found_keeps_path() -> None:
    assert GroupNotFound("nope").path == "nope"
