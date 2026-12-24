from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import MagicMock

from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.group_subscriptions import (
    add_group_subscription,
    delete_group_subscription,
    delete_user_group_subscriptions,
    list_subscribed_group_ids,
    list_subscribed_group_paths,
    subscribe_to_all_groups,
)

AT = datetime(2026, 12, 22, 12, tzinfo=UTC)


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(statement.compile(dialect=dialect))


def _params(statement: Any) -> dict[str, Any]:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    params: dict[str, Any] = statement.compile(dialect=dialect).params
    return params


def _executed(session: MagicMock) -> Any:
    session.execute.assert_awaited_once()
    return session.execute.await_args.args[0]


def _selected(session: MagicMock) -> Any:
    session.scalars.assert_awaited_once()
    return session.scalars.await_args.args[0]


async def test_add_group_subscription(session: MagicMock) -> None:
    await add_group_subscription(cast(AsyncSession, session), user_id=7, group_id=3, at=AT)

    statement = _executed(session)
    assert _sql(statement) == (
        "INSERT INTO group_subscriptions (user_id, group_id, created_at) "
        "VALUES (%(user_id)s::BIGINT, %(group_id)s::BIGINT, "
        "%(created_at)s::TIMESTAMP WITH TIME ZONE) "
        "ON CONFLICT (user_id, group_id) DO NOTHING"
    )
    assert _params(statement) == {"user_id": 7, "group_id": 3, "created_at": AT}
    session.commit.assert_not_awaited()


async def test_delete_group_subscription(session: MagicMock) -> None:
    await delete_group_subscription(cast(AsyncSession, session), user_id=7, group_id=3)

    statement = _executed(session)
    assert _sql(statement) == (
        "DELETE FROM group_subscriptions "
        "WHERE group_subscriptions.user_id = %(user_id_1)s::BIGINT "
        "AND group_subscriptions.group_id = %(group_id_1)s::BIGINT"
    )
    assert _params(statement) == {"user_id_1": 7, "group_id_1": 3}
    session.commit.assert_not_awaited()


async def test_subscribe_to_all_groups(session: MagicMock) -> None:
    await subscribe_to_all_groups(cast(AsyncSession, session), user_id=7, at=AT)

    statement = _executed(session)
    assert _sql(statement) == (
        "INSERT INTO group_subscriptions (user_id, group_id, created_at) "
        "SELECT %(param_1)s::BIGINT AS anon_1, groups.id, "
        "%(param_2)s::TIMESTAMP WITH TIME ZONE AS anon_2 \n"
        "FROM groups ON CONFLICT (user_id, group_id) DO NOTHING"
    )
    assert _params(statement) == {"param_1": 7, "param_2": AT}
    session.commit.assert_not_awaited()


async def test_list_subscribed_group_ids(session: MagicMock) -> None:
    session.scalars.return_value = [3, 5]

    ids = await list_subscribed_group_ids(cast(AsyncSession, session), user_id=7)

    assert ids == {3, 5}
    statement = _selected(session)
    assert _sql(statement) == (
        "SELECT group_subscriptions.group_id \n"
        "FROM group_subscriptions \n"
        "WHERE group_subscriptions.user_id = %(user_id_1)s::BIGINT"
    )
    assert _params(statement) == {"user_id_1": 7}


async def test_list_subscribed_group_paths(session: MagicMock) -> None:
    session.scalars.return_value = ["anime", "anime.episodes"]

    paths = await list_subscribed_group_paths(cast(AsyncSession, session), user_id=7)

    assert paths == {"anime", "anime.episodes"}
    statement = _selected(session)
    assert _sql(statement) == (
        "SELECT groups.path \n"
        "FROM groups JOIN group_subscriptions ON group_subscriptions.group_id = groups.id \n"
        "WHERE group_subscriptions.user_id = %(user_id_1)s::BIGINT"
    )
    assert _params(statement) == {"user_id_1": 7}


async def test_delete_user_group_subscriptions(session: MagicMock) -> None:
    await delete_user_group_subscriptions(cast(AsyncSession, session), user_id=7)

    statement = _executed(session)
    assert _sql(statement) == (
        "DELETE FROM group_subscriptions WHERE group_subscriptions.user_id = %(user_id_1)s::BIGINT"
    )
    assert _params(statement) == {"user_id_1": 7}
    session.commit.assert_not_awaited()
