from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec

from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import CursorResult, Result
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.post_visits import (
    count_new_comments,
    delete_old_post_visits,
    delete_user_post_visits,
    get_previous_post_visit,
    record_post_visit,
)

AT = datetime(2026, 12, 14, 12, tzinfo=UTC)
PREVIOUS = datetime(2026, 12, 10, 9, tzinfo=UTC)
BEFORE = datetime(2026, 9, 15, tzinfo=UTC)


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(statement.compile(dialect=dialect))


def _params(statement: Any) -> dict[str, Any]:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    params: dict[str, Any] = statement.compile(dialect=dialect).params
    return params


async def test_record_post_visit_upserts_and_returns_previous(session: MagicMock) -> None:
    session.scalar.return_value = PREVIOUS

    previous = await record_post_visit(cast(AsyncSession, session), user_id=7, post_id=3, at=AT)

    assert previous == PREVIOUS
    session.scalar.assert_awaited_once()
    assert session.scalar.await_args is not None
    upsert = session.scalar.await_args.args[0]
    assert _sql(upsert) == (
        "INSERT INTO post_visits (user_id, post_id, visited_at) "
        "VALUES (%(user_id)s::BIGINT, %(post_id)s::BIGINT, "
        "%(visited_at)s::TIMESTAMP WITH TIME ZONE) "
        "ON CONFLICT (user_id, post_id) DO UPDATE SET "
        "visited_at = %(param_1)s::TIMESTAMP WITH TIME ZONE, "
        "previous_visited_at = post_visits.visited_at "
        "RETURNING post_visits.previous_visited_at"
    )
    assert _params(upsert) == {"user_id": 7, "post_id": 3, "visited_at": AT, "param_1": AT}
    session.commit.assert_not_awaited()


async def test_get_previous_post_visit(session: MagicMock) -> None:
    session.scalar.return_value = PREVIOUS

    previous = await get_previous_post_visit(cast(AsyncSession, session), user_id=7, post_id=3)

    assert previous == PREVIOUS
    assert session.scalar.await_args is not None
    statement = session.scalar.await_args.args[0]
    assert _sql(statement) == (
        "SELECT post_visits.previous_visited_at \n"
        "FROM post_visits \n"
        "WHERE post_visits.user_id = %(user_id_1)s::BIGINT "
        "AND post_visits.post_id = %(post_id_1)s::BIGINT"
    )
    assert _params(statement) == {"user_id_1": 7, "post_id_1": 3}


async def test_count_new_comments(session: MagicMock) -> None:
    result = create_autospec(Result, instance=True)
    result.all.return_value = [(3, 2), (5, 1)]
    session.execute.return_value = result

    counts = await count_new_comments(cast(AsyncSession, session), user_id=7, post_ids=[3, 5, 8])

    assert counts == {3: 2, 5: 1}
    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    assert _sql(statement) == (
        "SELECT comments.post_id, count(*) AS count_1 \n"
        "FROM comments JOIN post_visits ON post_visits.post_id = comments.post_id "
        "AND post_visits.user_id = %(user_id_1)s::BIGINT \n"
        "WHERE comments.post_id IN (__[POSTCOMPILE_post_id_1]) "
        "AND comments.created_at > post_visits.visited_at "
        "AND comments.user_id != %(user_id_2)s::BIGINT "
        "AND comments.deleted_at IS NULL AND comments.removed_at IS NULL "
        "GROUP BY comments.post_id"
    )
    assert _params(statement) == {"user_id_1": 7, "post_id_1": [3, 5, 8], "user_id_2": 7}


async def test_count_new_comments_no_posts(session: MagicMock) -> None:
    assert await count_new_comments(cast(AsyncSession, session), user_id=7, post_ids=[]) == {}

    session.execute.assert_not_awaited()


async def test_delete_user_post_visits(session: MagicMock) -> None:
    await delete_user_post_visits(cast(AsyncSession, session), user_id=7)

    assert session.execute.await_args is not None
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    statement = session.execute.await_args.args[0]
    sql = str(statement.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))
    assert sql == "DELETE FROM post_visits WHERE post_visits.user_id = 7"
    session.commit.assert_not_awaited()


async def test_delete_old_post_visits(session: MagicMock) -> None:
    result = create_autospec(CursorResult, instance=True)
    result.rowcount = 4
    session.execute.return_value = result

    assert await delete_old_post_visits(cast(AsyncSession, session), before=BEFORE) == 4

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    assert _sql(statement) == (
        "DELETE FROM post_visits "
        "WHERE post_visits.visited_at < %(visited_at_1)s::TIMESTAMP WITH TIME ZONE"
    )
    assert _params(statement) == {"visited_at_1": BEFORE}
    session.commit.assert_not_awaited()
