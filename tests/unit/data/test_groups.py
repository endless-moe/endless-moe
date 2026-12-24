from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.groups import (
    GroupNotFound,
    get_group,
    group_has_subgroups,
    list_group_paths,
    list_groups,
    list_subtree_group_ids,
)
from endless_moe.models import Group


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


async def test_list_subtree_group_ids(session: MagicMock) -> None:
    session.scalars.return_value = [4, 6]

    ids = await list_subtree_group_ids(
        cast(AsyncSession, session), path="light_novels", subscribed_by=None
    )

    assert ids == [4, 6]
    assert session.scalars.await_args is not None
    # "_" is a LIKE wildcard; escaped, it only matches a literal underscore. The trailing
    # "." keeps "anime" from matching "animation".
    assert _sql(session.scalars.await_args.args[0]) == (
        "SELECT groups.id \nFROM groups \n"
        "WHERE groups.path = 'light_novels' "
        "OR (groups.path LIKE 'light/_novels.' || '%%' ESCAPE '/')"
    )


async def test_list_subtree_group_ids_subscribed_by(session: MagicMock) -> None:
    session.scalars.return_value = [4]

    ids = await list_subtree_group_ids(cast(AsyncSession, session), path="a", subscribed_by=7)

    assert ids == [4]
    assert session.scalars.await_args is not None
    # each descendant is matched against its own subscription, so ~a.b.c counts without ~a.b
    assert _sql(session.scalars.await_args.args[0]) == (
        "SELECT groups.id \nFROM groups \n"
        "WHERE groups.path = 'a' "
        "OR (groups.path LIKE 'a.' || '%%' ESCAPE '/') AND (EXISTS (SELECT * \n"
        "FROM group_subscriptions \n"
        "WHERE group_subscriptions.user_id = 7 AND group_subscriptions.group_id = groups.id))"
    )


@pytest.mark.parametrize("found", [True, False])
async def test_group_has_subgroups(session: MagicMock, found: bool) -> None:
    session.scalar.return_value = found

    assert await group_has_subgroups(cast(AsyncSession, session), path="a_b") is found
    assert session.scalar.await_args is not None
    sql = _sql(session.scalar.await_args.args[0])
    assert "EXISTS (SELECT * \nFROM groups \nWHERE (groups.path LIKE 'a/_b.' || '%%'" in sql


def test_group_not_found_keeps_path() -> None:
    assert GroupNotFound("nope").path == "nope"
