from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec

from sqlalchemy import Result
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.ignores import (
    IgnoredPostPage,
    add_post_ignore,
    delete_post_ignore,
    delete_user_ignores,
    list_ignored_post_ids,
    list_ignored_posts,
)
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.post import Post

AT = datetime(2026, 12, 21, 12, tzinfo=UTC)


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(statement.compile(dialect=dialect))


def _params(statement: Any) -> dict[str, Any]:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    params: dict[str, Any] = statement.compile(dialect=dialect).params
    return params


def _at(minute: int) -> datetime:
    return datetime(2026, 12, 21, 12, minute, tzinfo=UTC)


def _rows(*rows: tuple[Post, datetime]) -> MagicMock:
    result: MagicMock = create_autospec(Result, instance=True)
    result.all.return_value = list(rows)
    return result


def _listed(session: MagicMock) -> Any:
    assert session.execute.await_args is not None
    return session.execute.await_args.args[0]


async def test_add_post_ignore(session: MagicMock) -> None:
    await add_post_ignore(cast(AsyncSession, session), user_id=7, post_id=3, at=AT)

    statement = _listed(session)
    assert _sql(statement) == (
        "INSERT INTO post_ignores (user_id, post_id, created_at) "
        "VALUES (%(user_id)s::BIGINT, %(post_id)s::BIGINT, "
        "%(created_at)s::TIMESTAMP WITH TIME ZONE) "
        "ON CONFLICT (user_id, post_id) DO NOTHING"
    )
    assert _params(statement) == {"user_id": 7, "post_id": 3, "created_at": AT}
    session.commit.assert_not_awaited()


async def test_delete_post_ignore(session: MagicMock) -> None:
    await delete_post_ignore(cast(AsyncSession, session), user_id=7, post_id=3)

    statement = _listed(session)
    assert _sql(statement) == (
        "DELETE FROM post_ignores WHERE post_ignores.user_id = %(user_id_1)s::BIGINT "
        "AND post_ignores.post_id = %(post_id_1)s::BIGINT"
    )
    assert _params(statement) == {"user_id_1": 7, "post_id_1": 3}
    session.commit.assert_not_awaited()


async def test_list_ignored_post_ids(session: MagicMock) -> None:
    session.scalars.return_value = [3, 5]

    ids = await list_ignored_post_ids(cast(AsyncSession, session), user_id=7, post_ids=[3, 5, 8])

    assert ids == {3, 5}
    assert session.scalars.await_args is not None
    statement = session.scalars.await_args.args[0]
    assert _sql(statement) == (
        "SELECT post_ignores.post_id \n"
        "FROM post_ignores \n"
        "WHERE post_ignores.user_id = %(user_id_1)s::BIGINT "
        "AND post_ignores.post_id IN (__[POSTCOMPILE_post_id_1])"
    )
    assert _params(statement) == {"user_id_1": 7, "post_id_1": [3, 5, 8]}


async def test_list_ignored_post_ids_empty(session: MagicMock) -> None:
    assert await list_ignored_post_ids(cast(AsyncSession, session), user_id=7, post_ids=[]) == set()

    session.scalars.assert_not_awaited()
    session.execute.assert_not_awaited()


async def test_delete_user_ignores(session: MagicMock) -> None:
    await delete_user_ignores(cast(AsyncSession, session), user_id=7)

    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    statements = [
        str(awaited.args[0].compile(dialect=dialect, compile_kwargs={"literal_binds": True}))
        for awaited in session.execute.await_args_list
    ]
    assert statements == ["DELETE FROM post_ignores WHERE post_ignores.user_id = 7"]
    session.commit.assert_not_awaited()


async def test_list_ignored_posts_first_page(session: MagicMock) -> None:
    rows = [(Post(slug=f"p{n}"), _at(n)) for n in range(1, 4)]
    session.execute.return_value = _rows(*rows)

    page = await list_ignored_posts(
        cast(AsyncSession, session), user_id=7, limit=3, after=None, before=None
    )

    assert page == IgnoredPostPage([post for post, _ in rows], None)
    statement = _listed(session)
    sql = _sql(statement)
    assert "JOIN post_ignores ON post_ignores.post_id = posts.id" in sql
    assert "WHERE post_ignores.user_id = %(user_id_1)s::BIGINT ORDER BY" in sql
    assert sql.endswith(
        "ORDER BY post_ignores.created_at DESC, post_ignores.post_id DESC \n"
        " LIMIT %(param_1)s::INTEGER"
    )
    # removed and deleted posts stay listed
    assert "removed_at IS NULL" not in sql
    assert "deleted_at IS NULL" not in sql
    # group, author and remover are loaded
    assert "JOIN groups AS groups_1" in sql
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = posts.removed_by_id" in sql
    assert _params(statement)["user_id_1"] == 7
    assert _params(statement)["param_1"] == 4
    session.commit.assert_not_awaited()


async def test_list_ignored_posts_extra_row_means_next_page(session: MagicMock) -> None:
    rows = [(Post(slug=f"p{n}"), _at(n)) for n in range(1, 27)]
    session.execute.return_value = _rows(*rows)

    page = await list_ignored_posts(
        cast(AsyncSession, session), user_id=7, limit=25, after=None, before=None
    )

    assert page.posts == [post for post, _ in rows[:25]]
    assert page.next_after == TimeCursor(_at(25))
    assert page.prev_before is None
    assert _params(_listed(session))["param_1"] == 26


async def test_list_ignored_posts_after(session: MagicMock) -> None:
    at = datetime(2026, 12, 21, 12, 0, 0, 5, tzinfo=UTC)
    session.execute.return_value = _rows()

    page = await list_ignored_posts(
        cast(AsyncSession, session), user_id=7, limit=25, after=TimeCursor(at), before=None
    )

    assert page == IgnoredPostPage([], None)
    statement = _listed(session)
    sql = _sql(statement)
    assert (
        "WHERE post_ignores.user_id = %(user_id_1)s::BIGINT AND post_ignores.created_at < " in sql
    )
    assert "::TIMESTAMP WITH TIME ZONE ORDER BY post_ignores.created_at DESC" in sql
    assert at in _params(statement).values()


async def test_list_ignored_posts_after_sets_prev(session: MagicMock) -> None:
    post = Post(slug="p5")
    session.execute.return_value = _rows((post, _at(5)))

    page = await list_ignored_posts(
        cast(AsyncSession, session), user_id=7, limit=25, after=TimeCursor(_at(6)), before=None
    )

    assert page == IgnoredPostPage([post], None, TimeCursor(_at(5)))


async def test_list_ignored_posts_before(session: MagicMock) -> None:
    # read backwards from the cursor: nearest first
    posts = [Post(slug=f"p{n}") for n in range(3, 6)]
    session.execute.return_value = _rows(*[(post, _at(n)) for n, post in enumerate(posts, 3)])

    page = await list_ignored_posts(
        cast(AsyncSession, session), user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == IgnoredPostPage([posts[1], posts[0]], TimeCursor(_at(3)), TimeCursor(_at(4)))
    statement = _listed(session)
    sql = _sql(statement)
    assert " AND post_ignores.created_at > " in sql
    assert "ORDER BY post_ignores.created_at ASC, post_ignores.post_id ASC" in sql
    assert _at(2) in _params(statement).values()


async def test_list_ignored_posts_before_reaches_start(session: MagicMock) -> None:
    first_page = [(Post(slug=f"p{n}"), _at(n)) for n in (3, 2, 1)]
    session.execute.side_effect = [_rows(first_page[0]), _rows(*first_page)]

    page = await list_ignored_posts(
        cast(AsyncSession, session), user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == IgnoredPostPage([first_page[0][0], first_page[1][0]], TimeCursor(_at(2)))
    rerun = _sql(_listed(session))
    assert "post_ignores.created_at >" not in rerun
    assert "post_ignores.created_at <" not in rerun
    assert "ORDER BY post_ignores.created_at DESC, post_ignores.post_id DESC" in rerun
