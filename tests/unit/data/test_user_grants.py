from typing import Any, cast
from unittest.mock import MagicMock

from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.user_grants import delete_user_grants, list_user_grants, replace_user_grants
from endless_moe.models import UserGrant
from endless_moe.models.user_grant import Grant


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(statement.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))


def _held(session: MagicMock, *grants: Grant) -> list[UserGrant]:
    rows = [
        UserGrant(id=i, user_id=7, grant=grant, granted_by_id=1) for i, grant in enumerate(grants)
    ]
    session.scalars.return_value = rows
    return rows


async def _replace(session: MagicMock, grants: set[Grant]) -> tuple[list[Grant], list[Grant]]:
    return await replace_user_grants(
        cast(AsyncSession, session), user_id=7, grants=grants, granted_by_id=2
    )


def _added(session: MagicMock) -> list[UserGrant]:
    return [call.args[0] for call in session.add.call_args_list]


async def test_replace_reads_sitewide_rows(session: MagicMock) -> None:
    _held(session)

    await _replace(session, set())

    assert session.scalars.await_args is not None
    sql = _sql(session.scalars.await_args.args[0])
    assert "WHERE user_grants.user_id = 7 AND user_grants.group_id IS NULL" in sql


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
    await delete_user_grants(cast(AsyncSession, session), user_id=7)

    assert session.execute.await_args is not None
    assert _sql(session.execute.await_args.args[0]) == (
        "DELETE FROM user_grants WHERE user_grants.user_id = 7"
    )
    session.commit.assert_not_awaited()


async def test_list_user_grants(session: MagicMock) -> None:
    session.scalars.return_value = ["post.lock", "all"]

    assert await list_user_grants(cast(AsyncSession, session), 7) == frozenset({"post.lock", "all"})

    assert session.scalars.await_args is not None
    statement = session.scalars.await_args.args[0]
    assert [d["name"] for d in statement.column_descriptions] == ["grant"]
    assert "WHERE user_grants.user_id = 7 AND user_grants.group_id IS NULL" in _sql(statement)
