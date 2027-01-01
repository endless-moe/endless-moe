from typing import NamedTuple
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.engine import Result

from endless_moe.data.group_listing_defaults import (
    delete_group_listing_default,
    delete_user_group_listing_defaults,
    get_group_listing_default,
    set_group_listing_default,
)
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from tests.unit.data.statements import executed, params, sql


class _DefaultRow(NamedTuple):
    sort: str
    period: str


async def test_set_group_listing_default(session: MagicMock) -> None:
    await set_group_listing_default(
        session,
        user_id=7,
        group_id=3,
        view=ListingView(PostSort.NEW, ListingPeriod.WEEK),
    )

    session.execute.assert_awaited_once()
    statement = executed(session)
    assert sql(statement) == (
        "INSERT INTO group_listing_defaults (user_id, group_id, sort, period) "
        "VALUES (%(user_id)s::BIGINT, %(group_id)s::BIGINT, "
        "%(sort)s::VARCHAR, %(period)s::VARCHAR) "
        "ON CONFLICT (user_id, group_id) DO UPDATE "
        "SET sort = %(param_1)s::VARCHAR, period = %(param_2)s::VARCHAR"
    )
    assert params(statement) == {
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
        (_DefaultRow("votes", "7d"), ListingView(PostSort.VOTES, ListingPeriod.WEEK)),
        (None, None),
        # values that aren't offered anymore
        (_DefaultRow("best", "7d"), None),
        (_DefaultRow("new", "1y"), None),
    ],
)
async def test_get_group_listing_default(
    session: MagicMock, row: _DefaultRow | None, expected: ListingView | None
) -> None:
    result = create_autospec(Result, instance=True)
    result.one_or_none.return_value = row
    session.execute.return_value = result

    view = await get_group_listing_default(session, user_id=7, group_id=3)

    assert view == expected
    session.execute.assert_awaited_once()
    statement = executed(session)
    assert sql(statement) == (
        "SELECT group_listing_defaults.sort, group_listing_defaults.period "
        "FROM group_listing_defaults "
        "WHERE group_listing_defaults.user_id = %(user_id_1)s::BIGINT "
        "AND group_listing_defaults.group_id = %(group_id_1)s::BIGINT"
    )
    assert params(statement) == {"user_id_1": 7, "group_id_1": 3}
    session.commit.assert_not_awaited()


async def test_delete_group_listing_default(session: MagicMock) -> None:
    await delete_group_listing_default(session, user_id=7, group_id=3)

    session.execute.assert_awaited_once()
    statement = executed(session)
    assert sql(statement) == (
        "DELETE FROM group_listing_defaults "
        "WHERE group_listing_defaults.user_id = %(user_id_1)s::BIGINT "
        "AND group_listing_defaults.group_id = %(group_id_1)s::BIGINT"
    )
    assert params(statement) == {"user_id_1": 7, "group_id_1": 3}
    session.commit.assert_not_awaited()


async def test_delete_user_group_listing_defaults(session: MagicMock) -> None:
    await delete_user_group_listing_defaults(session, user_id=7)

    session.execute.assert_awaited_once()
    statement = executed(session)
    assert sql(statement) == (
        "DELETE FROM group_listing_defaults "
        "WHERE group_listing_defaults.user_id = %(user_id_1)s::BIGINT"
    )
    assert params(statement) == {"user_id_1": 7}
    session.commit.assert_not_awaited()
