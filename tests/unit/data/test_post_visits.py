from datetime import UTC, datetime
from unittest.mock import MagicMock, create_autospec

from sqlalchemy.engine import CursorResult

from endless_moe.data.post_visits import (
    count_new_comments,
    delete_old_post_visits,
    delete_user_post_visits,
    get_previous_post_visit,
    record_post_visit,
)
from tests.unit.data.statements import executed, params, result_rows, sql

AT = datetime(2026, 12, 14, 12, tzinfo=UTC)
PREVIOUS = datetime(2026, 12, 10, 9, tzinfo=UTC)
BEFORE = datetime(2026, 9, 15, tzinfo=UTC)


async def test_record_post_visit_upserts_and_returns_previous(session: MagicMock) -> None:
    session.scalar.return_value = PREVIOUS

    previous = await record_post_visit(session, user_id=7, post_id=3, at=AT)

    assert previous == PREVIOUS
    session.scalar.assert_awaited_once()
    upsert = session.scalar.await_args.args[0]
    assert sql(upsert) == (
        "INSERT INTO post_visits (user_id, post_id, visited_at) "
        "VALUES (%(user_id)s::BIGINT, %(post_id)s::BIGINT, "
        "%(visited_at)s::TIMESTAMP WITH TIME ZONE) "
        "ON CONFLICT (user_id, post_id) DO UPDATE SET "
        "visited_at = %(param_1)s::TIMESTAMP WITH TIME ZONE, "
        "previous_visited_at = post_visits.visited_at "
        "RETURNING post_visits.previous_visited_at"
    )
    assert params(upsert) == {"user_id": 7, "post_id": 3, "visited_at": AT, "param_1": AT}
    session.commit.assert_not_awaited()


async def test_get_previous_post_visit(session: MagicMock) -> None:
    session.scalar.return_value = PREVIOUS

    previous = await get_previous_post_visit(session, user_id=7, post_id=3)

    assert previous == PREVIOUS
    statement = session.scalar.await_args.args[0]
    assert sql(statement) == (
        "SELECT post_visits.previous_visited_at "
        "FROM post_visits "
        "WHERE post_visits.user_id = %(user_id_1)s::BIGINT "
        "AND post_visits.post_id = %(post_id_1)s::BIGINT"
    )
    assert params(statement) == {"user_id_1": 7, "post_id_1": 3}


async def test_count_new_comments(session: MagicMock) -> None:
    session.execute.return_value = result_rows((3, 2), (5, 1))

    counts = await count_new_comments(session, user_id=7, post_ids=[3, 5, 8])

    assert counts == {3: 2, 5: 1}
    statement = executed(session)
    assert sql(statement) == (
        "SELECT comments.post_id, count(*) AS count_1 "
        "FROM comments JOIN post_visits ON post_visits.post_id = comments.post_id "
        "AND post_visits.user_id = %(user_id_1)s::BIGINT "
        "WHERE comments.post_id IN (__[POSTCOMPILE_post_id_1]) "
        "AND comments.created_at > post_visits.visited_at "
        "AND comments.user_id != %(user_id_2)s::BIGINT "
        "AND comments.deleted_at IS NULL AND comments.removed_at IS NULL "
        "GROUP BY comments.post_id"
    )
    assert params(statement) == {"user_id_1": 7, "post_id_1": [3, 5, 8], "user_id_2": 7}


async def test_count_new_comments_no_posts(session: MagicMock) -> None:
    assert await count_new_comments(session, user_id=7, post_ids=[]) == {}

    session.execute.assert_not_awaited()


async def test_delete_user_post_visits(session: MagicMock) -> None:
    await delete_user_post_visits(session, user_id=7)

    assert (
        sql(executed(session), literal_binds=True)
        == "DELETE FROM post_visits WHERE post_visits.user_id = 7"
    )
    session.commit.assert_not_awaited()


async def test_delete_old_post_visits(session: MagicMock) -> None:
    session.execute.return_value = create_autospec(CursorResult, instance=True, rowcount=4)

    assert await delete_old_post_visits(session, before=BEFORE) == 4

    statement = executed(session)
    assert sql(statement) == (
        "DELETE FROM post_visits "
        "WHERE post_visits.visited_at < %(visited_at_1)s::TIMESTAMP WITH TIME ZONE"
    )
    assert params(statement) == {"visited_at_1": BEFORE}
    session.commit.assert_not_awaited()
