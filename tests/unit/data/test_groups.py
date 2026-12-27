from unittest.mock import MagicMock

import pytest

from endless_moe.data.groups import (
    GroupNotFound,
    get_group,
    group_has_subgroups,
    list_group_paths,
    list_groups,
    list_subtree_group_ids,
)
from endless_moe.models import Group
from tests.unit.data.statements import sql


async def test_list_groups_ordered_by_path(session: MagicMock) -> None:
    groups = [Group(path="anime"), Group(path="games")]
    session.scalars.return_value = groups

    assert await list_groups(session) == groups
    assert "ORDER BY groups.path" in sql(session.scalars.await_args.args[0])


async def test_list_group_paths(session: MagicMock) -> None:
    session.scalars.return_value = ["anime", "games"]

    assert await list_group_paths(session) == {"anime", "games"}
    assert sql(session.scalars.await_args.args[0]) == "SELECT groups.path FROM groups"


async def test_get_group_lowercases_path(session: MagicMock) -> None:
    group = Group(path="anime")
    session.scalar.return_value = group

    assert await get_group(session, "Anime") is group
    assert "WHERE groups.path = 'anime'" in sql(
        session.scalar.await_args.args[0], literal_binds=True
    )


async def test_get_group_missing(session: MagicMock) -> None:
    session.scalar.return_value = None

    assert await get_group(session, "nope") is None


@pytest.mark.parametrize("path", ["", "an\x00ime", "anime.", "a" * 65])
async def test_get_group_not_a_path(session: MagicMock, path: str) -> None:
    assert await get_group(session, path) is None
    session.scalar.assert_not_awaited()


async def test_list_subtree_group_ids(session: MagicMock) -> None:
    session.scalars.return_value = [4, 6]

    ids = await list_subtree_group_ids(session, path="light_novels", subscribed_by=None)

    assert ids == [4, 6]
    # "_" is a LIKE wildcard; escaped, it only matches a literal underscore. The trailing
    # "." keeps "anime" from matching "animation".
    assert sql(session.scalars.await_args.args[0], literal_binds=True) == (
        "SELECT groups.id FROM groups "
        "WHERE groups.path = 'light_novels' "
        "OR (groups.path LIKE 'light/_novels.' || '%%' ESCAPE '/')"
    )


async def test_list_subtree_group_ids_subscribed_by(session: MagicMock) -> None:
    session.scalars.return_value = [4]

    ids = await list_subtree_group_ids(session, path="a", subscribed_by=7)

    assert ids == [4]
    # each descendant is matched against its own subscription, so ~a.b.c counts without ~a.b
    assert sql(session.scalars.await_args.args[0], literal_binds=True) == (
        "SELECT groups.id FROM groups "
        "WHERE groups.path = 'a' "
        "OR (groups.path LIKE 'a.' || '%%' ESCAPE '/') AND (EXISTS (SELECT * "
        "FROM group_subscriptions "
        "WHERE group_subscriptions.user_id = 7 AND group_subscriptions.group_id = groups.id))"
    )


@pytest.mark.parametrize("found", [True, False])
async def test_group_has_subgroups(session: MagicMock, found: bool) -> None:
    session.scalar.return_value = found

    assert await group_has_subgroups(session, path="a_b") is found
    compiled = sql(session.scalar.await_args.args[0], literal_binds=True)
    assert "EXISTS (SELECT * FROM groups WHERE (groups.path LIKE 'a/_b.' || '%%'" in compiled


def test_group_not_found_keeps_path() -> None:
    assert GroupNotFound("nope").path == "nope"
