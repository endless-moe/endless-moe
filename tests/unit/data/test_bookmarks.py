from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy import Result
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.bookmarks import (
    BookmarkCursor,
    BookmarkedCommentPage,
    BookmarkedPostPage,
    add_comment_bookmark,
    add_post_bookmark,
    delete_comment_bookmark,
    delete_post_bookmark,
    delete_user_bookmarks,
    list_bookmarked_comment_ids,
    list_bookmarked_comments,
    list_bookmarked_post_ids,
    list_bookmarked_posts,
)
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post

AT = datetime(2026, 12, 19, 12, tzinfo=UTC)


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(statement.compile(dialect=dialect))


def _params(statement: Any) -> dict[str, Any]:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    params: dict[str, Any] = statement.compile(dialect=dialect).params
    return params


async def test_add_post_bookmark(session: MagicMock) -> None:
    await add_post_bookmark(cast(AsyncSession, session), user_id=7, post_id=3, at=AT)

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    assert _sql(statement) == (
        "INSERT INTO post_bookmarks (user_id, post_id, created_at) "
        "VALUES (%(user_id)s::BIGINT, %(post_id)s::BIGINT, "
        "%(created_at)s::TIMESTAMP WITH TIME ZONE) "
        "ON CONFLICT (user_id, post_id) DO NOTHING"
    )
    assert _params(statement) == {"user_id": 7, "post_id": 3, "created_at": AT}
    session.commit.assert_not_awaited()


async def test_delete_post_bookmark(session: MagicMock) -> None:
    await delete_post_bookmark(cast(AsyncSession, session), user_id=7, post_id=3)

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    assert _sql(statement) == (
        "DELETE FROM post_bookmarks WHERE post_bookmarks.user_id = %(user_id_1)s::BIGINT "
        "AND post_bookmarks.post_id = %(post_id_1)s::BIGINT"
    )
    assert _params(statement) == {"user_id_1": 7, "post_id_1": 3}
    session.commit.assert_not_awaited()


async def test_add_comment_bookmark(session: MagicMock) -> None:
    await add_comment_bookmark(cast(AsyncSession, session), user_id=7, comment_id=12, at=AT)

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    assert _sql(statement) == (
        "INSERT INTO comment_bookmarks (user_id, comment_id, created_at) "
        "VALUES (%(user_id)s::BIGINT, %(comment_id)s::BIGINT, "
        "%(created_at)s::TIMESTAMP WITH TIME ZONE) "
        "ON CONFLICT (user_id, comment_id) DO NOTHING"
    )
    assert _params(statement) == {"user_id": 7, "comment_id": 12, "created_at": AT}
    session.commit.assert_not_awaited()


async def test_delete_comment_bookmark(session: MagicMock) -> None:
    await delete_comment_bookmark(cast(AsyncSession, session), user_id=7, comment_id=12)

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    assert _sql(statement) == (
        "DELETE FROM comment_bookmarks WHERE comment_bookmarks.user_id = %(user_id_1)s::BIGINT "
        "AND comment_bookmarks.comment_id = %(comment_id_1)s::BIGINT"
    )
    assert _params(statement) == {"user_id_1": 7, "comment_id_1": 12}
    session.commit.assert_not_awaited()


async def test_list_bookmarked_post_ids(session: MagicMock) -> None:
    session.scalars.return_value = [3, 5]

    ids = await list_bookmarked_post_ids(cast(AsyncSession, session), user_id=7, post_ids=[3, 5, 8])

    assert ids == {3, 5}
    assert session.scalars.await_args is not None
    statement = session.scalars.await_args.args[0]
    assert _sql(statement) == (
        "SELECT post_bookmarks.post_id \n"
        "FROM post_bookmarks \n"
        "WHERE post_bookmarks.user_id = %(user_id_1)s::BIGINT "
        "AND post_bookmarks.post_id IN (__[POSTCOMPILE_post_id_1])"
    )
    assert _params(statement) == {"user_id_1": 7, "post_id_1": [3, 5, 8]}


async def test_list_bookmarked_post_ids_empty(session: MagicMock) -> None:
    assert (
        await list_bookmarked_post_ids(cast(AsyncSession, session), user_id=7, post_ids=[]) == set()
    )

    session.scalars.assert_not_awaited()
    session.execute.assert_not_awaited()


async def test_list_bookmarked_comment_ids(session: MagicMock) -> None:
    session.scalars.return_value = [12]

    ids = await list_bookmarked_comment_ids(
        cast(AsyncSession, session), user_id=7, comment_ids=[12, 14]
    )

    assert ids == {12}
    assert session.scalars.await_args is not None
    statement = session.scalars.await_args.args[0]
    assert _sql(statement) == (
        "SELECT comment_bookmarks.comment_id \n"
        "FROM comment_bookmarks \n"
        "WHERE comment_bookmarks.user_id = %(user_id_1)s::BIGINT "
        "AND comment_bookmarks.comment_id IN (__[POSTCOMPILE_comment_id_1])"
    )
    assert _params(statement) == {"user_id_1": 7, "comment_id_1": [12, 14]}


async def test_list_bookmarked_comment_ids_empty(session: MagicMock) -> None:
    assert (
        await list_bookmarked_comment_ids(cast(AsyncSession, session), user_id=7, comment_ids=[])
        == set()
    )

    session.scalars.assert_not_awaited()
    session.execute.assert_not_awaited()


async def test_delete_user_bookmarks(session: MagicMock) -> None:
    await delete_user_bookmarks(cast(AsyncSession, session), user_id=7)

    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    statements = [
        str(awaited.args[0].compile(dialect=dialect, compile_kwargs={"literal_binds": True}))
        for awaited in session.execute.await_args_list
    ]
    assert statements == [
        "DELETE FROM post_bookmarks WHERE post_bookmarks.user_id = 7",
        "DELETE FROM comment_bookmarks WHERE comment_bookmarks.user_id = 7",
    ]
    session.commit.assert_not_awaited()


def test_bookmark_cursor_round_trip() -> None:
    cursor = BookmarkCursor.parse("1734567890123456")

    assert cursor == BookmarkCursor(datetime(2024, 12, 19, 0, 24, 50, 123456, tzinfo=UTC))
    assert str(cursor) == "1734567890123456"


def test_bookmark_cursor_epoch() -> None:
    assert str(BookmarkCursor(datetime(1970, 1, 1, tzinfo=UTC))) == "0"
    assert BookmarkCursor.parse("0") == BookmarkCursor(datetime(1970, 1, 1, tzinfo=UTC))


@pytest.mark.parametrize(
    "value",
    [
        "abc12",
        "-1",
        "1734567890123456-abc12",
        "x12",
        "",
        "+12",
        "1.5",
        "١٢",
        # past datetime's year 9999
        "999999999999999999",
        # past timedelta's range
        "9" * 20,
        # past int()'s digit limit
        "9" * 4301,
    ],
)
def test_bookmark_cursor_parse_rejects(value: str) -> None:
    assert BookmarkCursor.parse(value) is None


def _rows(*rows: tuple[Post | Comment, datetime]) -> MagicMock:
    result: MagicMock = create_autospec(Result, instance=True)
    result.all.return_value = list(rows)
    return result


def _listed_bookmarks(session: MagicMock) -> Any:
    assert session.execute.await_args is not None
    return session.execute.await_args.args[0]


async def test_list_bookmarked_posts_first_page(session: MagicMock) -> None:
    rows = [(Post(slug=f"p{n}"), datetime(2026, 12, 19, 12, n, tzinfo=UTC)) for n in range(1, 4)]
    session.execute.return_value = _rows(*rows)

    page = await list_bookmarked_posts(cast(AsyncSession, session), user_id=7, limit=3, after=None)

    assert page == BookmarkedPostPage([post for post, _ in rows], None)
    statement = _listed_bookmarks(session)
    sql = _sql(statement)
    assert "JOIN post_bookmarks ON post_bookmarks.post_id = posts.id" in sql
    assert "WHERE post_bookmarks.user_id = %(user_id_1)s::BIGINT ORDER BY" in sql
    assert sql.endswith(
        "ORDER BY post_bookmarks.created_at DESC, post_bookmarks.post_id DESC \n"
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
    session.scalar.assert_not_awaited()


async def test_list_bookmarked_posts_extra_row_means_next_page(session: MagicMock) -> None:
    rows = [(Post(slug=f"p{n}"), datetime(2026, 12, 19, 12, n, tzinfo=UTC)) for n in range(1, 27)]
    session.execute.return_value = _rows(*rows)

    page = await list_bookmarked_posts(cast(AsyncSession, session), user_id=7, limit=25, after=None)

    assert page.posts == [post for post, _ in rows[:25]]
    assert page.next_after == BookmarkCursor(datetime(2026, 12, 19, 12, 25, tzinfo=UTC))
    assert _params(_listed_bookmarks(session))["param_1"] == 26


async def test_list_bookmarked_posts_after(session: MagicMock) -> None:
    at = datetime(2026, 12, 19, 12, 0, 0, 5, tzinfo=UTC)
    session.execute.return_value = _rows()

    page = await list_bookmarked_posts(
        cast(AsyncSession, session), user_id=7, limit=25, after=BookmarkCursor(at)
    )

    assert page == BookmarkedPostPage([], None)
    statement = _listed_bookmarks(session)
    # the position is the time alone, so it holds after the entry there is unbookmarked
    sql = _sql(statement)
    assert (
        "WHERE post_bookmarks.user_id = %(user_id_1)s::BIGINT AND post_bookmarks.created_at < "
        in sql
    )
    assert "::TIMESTAMP WITH TIME ZONE ORDER BY post_bookmarks.created_at DESC" in sql
    assert at in _params(statement).values()
    session.scalar.assert_not_awaited()


async def test_list_bookmarked_comments_first_page(session: MagicMock) -> None:
    rows = [
        (Comment(slug=f"c{n}xxxx"), datetime(2026, 12, 19, 12, n, tzinfo=UTC)) for n in range(1, 4)
    ]
    session.execute.return_value = _rows(*rows)

    page = await list_bookmarked_comments(
        cast(AsyncSession, session), user_id=7, limit=3, after=None
    )

    assert page == BookmarkedCommentPage([comment for comment, _ in rows], None)
    statement = _listed_bookmarks(session)
    sql = _sql(statement)
    assert "JOIN comment_bookmarks ON comment_bookmarks.comment_id = comments.id" in sql
    assert "WHERE comment_bookmarks.user_id = %(user_id_2)s::BIGINT ORDER BY" in sql
    assert sql.endswith(
        "ORDER BY comment_bookmarks.created_at DESC, comment_bookmarks.comment_id DESC \n"
        " LIMIT %(param_1)s::INTEGER"
    )
    # removed and deleted comments stay listed
    assert "removed_at IS NULL" not in sql
    assert "deleted_at IS NULL" not in sql
    # author, remover, and the post with its group, author and remover are loaded
    assert "JOIN posts AS posts_1 ON posts_1.id = comments.post_id" in sql
    assert "JOIN groups AS groups_1 ON groups_1.id = posts_1.group_id" in sql
    assert "JOIN users AS users_1 ON users_1.id = posts_1.user_id" in sql
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = posts_1.removed_by_id" in sql
    assert "JOIN users AS users_3 ON users_3.id = comments.user_id" in sql
    assert "LEFT OUTER JOIN users AS users_4 ON users_4.id = comments.removed_by_id" in sql
    assert _params(statement)["user_id_2"] == 7
    assert _params(statement)["param_1"] == 4
    session.scalar.assert_not_awaited()


async def test_list_bookmarked_comments_extra_row_means_next_page(session: MagicMock) -> None:
    rows = [
        (Comment(slug=f"c{n}xxxx"), datetime(2026, 12, 19, 12, n, tzinfo=UTC)) for n in range(1, 27)
    ]
    session.execute.return_value = _rows(*rows)

    page = await list_bookmarked_comments(
        cast(AsyncSession, session), user_id=7, limit=25, after=None
    )

    assert page.comments == [comment for comment, _ in rows[:25]]
    assert page.next_after == BookmarkCursor(datetime(2026, 12, 19, 12, 25, tzinfo=UTC))
    assert _params(_listed_bookmarks(session))["param_1"] == 26


async def test_list_bookmarked_comments_after(session: MagicMock) -> None:
    at = datetime(2026, 12, 19, 12, 0, 0, 5, tzinfo=UTC)
    session.execute.return_value = _rows()

    page = await list_bookmarked_comments(
        cast(AsyncSession, session), user_id=7, limit=25, after=BookmarkCursor(at)
    )

    assert page == BookmarkedCommentPage([], None)
    statement = _listed_bookmarks(session)
    sql = _sql(statement)
    assert (
        "WHERE comment_bookmarks.user_id = %(user_id_2)s::BIGINT"
        " AND comment_bookmarks.created_at < " in sql
    )
    assert "::TIMESTAMP WITH TIME ZONE ORDER BY comment_bookmarks.created_at DESC" in sql
    assert at in _params(statement).values()
    session.scalar.assert_not_awaited()
