from unittest.mock import MagicMock

from endless_moe.data.user_grants import (
    delete_user_grants,
    list_site_grant_holders,
    list_user_grants,
    replace_user_grants,
)
from endless_moe.models import UserGrant
from endless_moe.models.user_grant import Grant
from tests.unit.builders import make_user
from tests.unit.data.statements import executed, sql


def _held(session: MagicMock, *grants: Grant) -> list[UserGrant]:
    rows = [
        UserGrant(id=i, user_id=7, grant=grant, granted_by_id=1) for i, grant in enumerate(grants)
    ]
    session.scalars.return_value = rows
    return rows


async def _replace(session: MagicMock, grants: set[Grant]) -> tuple[list[Grant], list[Grant]]:
    return await replace_user_grants(session, user_id=7, grants=grants, granted_by_id=2)


def _added(session: MagicMock) -> list[UserGrant]:
    return [call.args[0] for call in session.add.call_args_list]


async def test_replace_reads_sitewide_rows(session: MagicMock) -> None:
    _held(session)

    await _replace(session, set())

    compiled = sql(session.scalars.await_args.args[0], literal_binds=True)
    assert "WHERE user_grants.user_id = 7 AND user_grants.group_id IS NULL" in compiled


async def test_replace_adds_and_removes(session: MagicMock) -> None:
    (tags,) = _held(session, Grant.EDIT_TAGS)

    assert await _replace(session, {Grant.EDIT_TITLE}) == ([Grant.EDIT_TITLE], [Grant.EDIT_TAGS])

    session.delete.assert_awaited_once_with(tags)
    (added,) = _added(session)
    assert (added.user_id, added.grant, added.granted_by_id, added.group_id) == (
        7,
        Grant.EDIT_TITLE,
        2,
        None,
    )
    session.commit.assert_not_awaited()


async def test_replace_same_set_writes_nothing(session: MagicMock) -> None:
    (tags,) = _held(session, Grant.EDIT_TAGS)

    assert await _replace(session, {Grant.EDIT_TAGS}) == ([], [])

    session.delete.assert_not_awaited()
    session.add.assert_not_called()
    # the held row keeps who granted it
    assert tags.granted_by_id == 1


async def test_replace_lists_in_label_order(session: MagicMock) -> None:
    _held(session, Grant.EDIT_TITLE, Grant.EDIT_TAGS)

    assert await _replace(session, {Grant.EDIT_TITLE, Grant.ALL}) == (
        [Grant.ALL],
        [Grant.EDIT_TAGS],
    )


async def test_replace_to_empty(session: MagicMock) -> None:
    rows = _held(session, Grant.ALL, Grant.EDIT_TITLE)

    assert await _replace(session, set()) == ([], [Grant.ALL, Grant.EDIT_TITLE])

    assert [call.args[0] for call in session.delete.await_args_list] == rows
    session.add.assert_not_called()


async def test_delete_user_grants(session: MagicMock) -> None:
    await delete_user_grants(session, user_id=7)

    assert sql(executed(session), literal_binds=True) == (
        "DELETE FROM user_grants WHERE user_grants.user_id = 7"
    )
    session.commit.assert_not_awaited()


async def test_list_user_grants(session: MagicMock) -> None:
    session.scalars.return_value = ["post.lock", "all"]

    assert await list_user_grants(session, 7) == frozenset({"post.lock", "all"})

    statement = session.scalars.await_args.args[0]
    assert [d["name"] for d in statement.column_descriptions] == ["grant"]
    assert "WHERE user_grants.user_id = 7 AND user_grants.group_id IS NULL" in sql(
        statement, literal_binds=True
    )


async def test_list_site_grant_holders_query(session: MagicMock) -> None:
    session.execute.return_value = []

    assert await list_site_grant_holders(session) == []

    compiled = sql(executed(session), literal_binds=True)
    assert (
        "LEFT OUTER JOIN user_grants ON user_grants.user_id = users.id"
        " AND user_grants.group_id IS NULL" in compiled
    )
    assert (
        "WHERE users.deleted_at IS NULL AND (users.is_admin OR user_grants.id IS NOT NULL)"
        in compiled
    )


async def test_list_site_grant_holders_groups_grants(session: MagicMock) -> None:
    amy = make_user(id=1, username="Amy", is_admin=False)
    bob = make_user(id=2, username="bob", is_admin=False)
    root = make_user(id=3, username="root", is_admin=True)
    session.execute.return_value = [
        (amy, "all"),
        (bob, "post.edit_tags"),
        (bob, "post.edit_title"),
        (root, None),
    ]

    assert await list_site_grant_holders(session) == [
        (amy, frozenset({"all"})),
        (bob, frozenset({"post.edit_tags", "post.edit_title"})),
        (root, frozenset()),
    ]
