from typing import Any, NamedTuple, cast
from unittest.mock import MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.group_listing_defaults import (
    delete_group_listing_default,
    delete_user_group_listing_defaults,
    get_group_listing_default,
    set_group_listing_default,
)
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort


class _DefaultRow(NamedTuple):
    """Stands in for the row `get_group_listing_default` reads."""

    sort: str
    period: str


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


async def test_set_group_listing_default(session: MagicMock) -> None:
    await set_group_listing_default(
        cast(AsyncSession, session),
        user_id=7,
        group_id=3,
        view=ListingView(PostSort.NEW, ListingPeriod.WEEK),
    )

    statement = _executed(session)
    assert _sql(statement) == (
        "INSERT INTO group_listing_defaults (user_id, group_id, sort, period) "
        "VALUES (%(user_id)s::BIGINT, %(group_id)s::BIGINT, "
        "%(sort)s::VARCHAR, %(period)s::VARCHAR) "
        "ON CONFLICT (user_id, group_id) DO UPDATE "
        "SET sort = %(param_1)s::VARCHAR, period = %(param_2)s::VARCHAR"
    )
    assert _params(statement) == {
        "user_id": 7,
        "group_id": 3,
        "sort": "new",
        "period": "7d",
        "param_1": "new",
        "param_2": "7d",
    }
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (_DefaultRow("new", "7d"), ListingView(PostSort.NEW, ListingPeriod.WEEK)),
        (None, None),
        # values no longer offered
        (_DefaultRow("votes", "7d"), None),
        (_DefaultRow("new", "1y"), None),
    ],
)
async def test_get_group_listing_default(
    session: MagicMock, row: _DefaultRow | None, expected: ListingView | None
) -> None:
    session.execute.return_value = MagicMock(**{"one_or_none.return_value": row})

    view = await get_group_listing_default(cast(AsyncSession, session), user_id=7, group_id=3)

    assert view == expected
    statement = _executed(session)
    assert _sql(statement) == (
        "SELECT group_listing_defaults.sort, group_listing_defaults.period \n"
        "FROM group_listing_defaults \n"
        "WHERE group_listing_defaults.user_id = %(user_id_1)s::BIGINT "
        "AND group_listing_defaults.group_id = %(group_id_1)s::BIGINT"
    )
    assert _params(statement) == {"user_id_1": 7, "group_id_1": 3}
    session.commit.assert_not_awaited()


async def test_delete_group_listing_default(session: MagicMock) -> None:
    await delete_group_listing_default(cast(AsyncSession, session), user_id=7, group_id=3)

    statement = _executed(session)
    assert _sql(statement) == (
        "DELETE FROM group_listing_defaults "
        "WHERE group_listing_defaults.user_id = %(user_id_1)s::BIGINT "
        "AND group_listing_defaults.group_id = %(group_id_1)s::BIGINT"
    )
    assert _params(statement) == {"user_id_1": 7, "group_id_1": 3}
    session.commit.assert_not_awaited()


async def test_delete_user_group_listing_defaults(session: MagicMock) -> None:
    await delete_user_group_listing_defaults(cast(AsyncSession, session), user_id=7)

    statement = _executed(session)
    assert _sql(statement) == (
        "DELETE FROM group_listing_defaults "
        "WHERE group_listing_defaults.user_id = %(user_id_1)s::BIGINT"
    )
    assert _params(statement) == {"user_id_1": 7}
    session.commit.assert_not_awaited()
