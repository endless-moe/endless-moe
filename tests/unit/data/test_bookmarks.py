from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec

from sqlalchemy import Result
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.bookmarks import (
    BookmarkedCommentPage,
    BookmarkedItemPage,
    BookmarkedPostPage,
    add_comment_bookmark,
    add_post_bookmark,
    delete_comment_bookmark,
    delete_post_bookmark,
    delete_user_bookmarks,
    list_bookmarked_comment_ids,
    list_bookmarked_comments,
    list_bookmarked_items,
    list_bookmarked_post_ids,
    list_bookmarked_posts,
)
from endless_moe.lib.cursors import TimeCursor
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

    page = await list_bookmarked_posts(
        cast(AsyncSession, session), user_id=7, limit=3, after=None, before=None
    )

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

    page = await list_bookmarked_posts(
        cast(AsyncSession, session), user_id=7, limit=25, after=None, before=None
    )

    assert page.posts == [post for post, _ in rows[:25]]
    assert page.next_after == TimeCursor(datetime(2026, 12, 19, 12, 25, tzinfo=UTC))
    assert _params(_listed_bookmarks(session))["param_1"] == 26


async def test_list_bookmarked_posts_after(session: MagicMock) -> None:
    at = datetime(2026, 12, 19, 12, 0, 0, 5, tzinfo=UTC)
    session.execute.return_value = _rows()

    page = await list_bookmarked_posts(
        cast(AsyncSession, session), user_id=7, limit=25, after=TimeCursor(at), before=None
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
        cast(AsyncSession, session), user_id=7, limit=3, after=None, before=None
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
        cast(AsyncSession, session), user_id=7, limit=25, after=None, before=None
    )

    assert page.comments == [comment for comment, _ in rows[:25]]
    assert page.next_after == TimeCursor(datetime(2026, 12, 19, 12, 25, tzinfo=UTC))
    assert _params(_listed_bookmarks(session))["param_1"] == 26


async def test_list_bookmarked_comments_after(session: MagicMock) -> None:
    at = datetime(2026, 12, 19, 12, 0, 0, 5, tzinfo=UTC)
    session.execute.return_value = _rows()

    page = await list_bookmarked_comments(
        cast(AsyncSession, session), user_id=7, limit=25, after=TimeCursor(at), before=None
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


def _union_rows(*rows: tuple[str, int, datetime]) -> MagicMock:
    result: MagicMock = create_autospec(Result, instance=True)
    result.all.return_value = list(rows)
    return result


def _statements(session: MagicMock) -> list[Any]:
    statements = [session.execute.await_args.args[0]]
    return statements + [call.args[0] for call in session.scalars.await_args_list]


async def test_list_bookmarked_items(session: MagicMock) -> None:
    rows = [
        ("comment", 12, datetime(2026, 12, 19, 12, 3, tzinfo=UTC)),
        ("post", 5, datetime(2026, 12, 19, 12, 2, tzinfo=UTC)),
        ("comment", 11, datetime(2026, 12, 19, 12, 1, tzinfo=UTC)),
    ]
    session.execute.return_value = _union_rows(*rows)
    post = Post(id=5, slug="p5")
    comments = [Comment(id=11, slug="c11xxx"), Comment(id=12, slug="c12xxx")]
    # loaded in an order of the database's choosing
    session.scalars.side_effect = [[post], comments]

    page = await list_bookmarked_items(
        cast(AsyncSession, session), user_id=7, limit=3, after=None, before=None
    )

    assert page == BookmarkedItemPage([comments[1], post, comments[0]], None)
    union, posts, loaded_comments = _statements(session)
    sql = _sql(union)
    assert sql.startswith(
        "SELECT 'post' AS kind, post_bookmarks.post_id AS id, post_bookmarks.created_at \n"
        "FROM post_bookmarks \n"
        "WHERE post_bookmarks.user_id = %(user_id_1)s::BIGINT UNION ALL "
        "SELECT 'comment' AS kind, comment_bookmarks.comment_id AS id,"
        " comment_bookmarks.created_at \n"
        "FROM comment_bookmarks \n"
        "WHERE comment_bookmarks.user_id = %(user_id_2)s::BIGINT "
        "ORDER BY created_at DESC, kind DESC, id DESC \n"
        " LIMIT %(param_1)s::INTEGER"
    )
    params = _params(union)
    assert params["user_id_1"] == params["user_id_2"] == 7
    assert params["param_1"] == 4
    post_sql = _sql(posts)
    assert "WHERE posts.id IN (__[POSTCOMPILE_" in post_sql
    assert "JOIN groups AS groups_1" in post_sql
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = posts.removed_by_id" in post_sql
    assert [5] in _params(posts).values()
    comment_sql = _sql(loaded_comments)
    assert "WHERE comments.id IN (__[POSTCOMPILE_" in comment_sql
    assert "JOIN posts AS posts_1 ON posts_1.id = comments.post_id" in comment_sql
    assert "JOIN groups AS groups_1 ON groups_1.id = posts_1.group_id" in comment_sql
    assert "JOIN users AS users_3 ON users_3.id = comments.user_id" in comment_sql
    assert "LEFT OUTER JOIN users AS users_4 ON users_4.id = comments.removed_by_id" in comment_sql
    assert [12, 11] in _params(loaded_comments).values()


async def test_list_bookmarked_items_extra_row_means_next_page(session: MagicMock) -> None:
    rows = [("post", n, datetime(2026, 12, 19, 12, n, tzinfo=UTC)) for n in range(1, 27)]
    session.execute.return_value = _union_rows(*rows)
    posts = [Post(id=n, slug=f"p{n}") for n in range(1, 26)]
    session.scalars.return_value = posts

    page = await list_bookmarked_items(
        cast(AsyncSession, session), user_id=7, limit=25, after=None, before=None
    )

    assert page.items == posts
    assert page.next_after == TimeCursor(datetime(2026, 12, 19, 12, 25, tzinfo=UTC))
    union, loaded = _statements(session)
    assert _params(union)["param_1"] == 26
    # only posts are on the page, so comments aren't loaded
    assert list(range(1, 26)) in _params(loaded).values()


async def test_list_bookmarked_items_only_comments(session: MagicMock) -> None:
    session.execute.return_value = _union_rows(("comment", 12, AT))
    comment = Comment(id=12, slug="c12xxx")
    session.scalars.return_value = [comment]

    page = await list_bookmarked_items(
        cast(AsyncSession, session), user_id=7, limit=25, after=None, before=None
    )

    assert page == BookmarkedItemPage([comment], None)
    _, loaded = _statements(session)
    assert "FROM comments" in _sql(loaded)


async def test_list_bookmarked_items_skips_vanished(session: MagicMock) -> None:
    session.execute.return_value = _union_rows(("post", 5, AT), ("post", 4, AT))
    post = Post(id=4, slug="p4")
    # post 5 was deleted between the two queries
    session.scalars.return_value = [post]

    page = await list_bookmarked_items(
        cast(AsyncSession, session), user_id=7, limit=25, after=None, before=None
    )

    assert page == BookmarkedItemPage([post], None)


async def test_list_bookmarked_items_after(session: MagicMock) -> None:
    at = datetime(2026, 12, 19, 12, 0, 0, 5, tzinfo=UTC)
    session.execute.return_value = _union_rows()

    page = await list_bookmarked_items(
        cast(AsyncSession, session), user_id=7, limit=25, after=TimeCursor(at), before=None
    )

    assert page == BookmarkedItemPage([], None)
    sql = _sql(_listed_bookmarks(session))
    assert (
        "WHERE post_bookmarks.user_id = %(user_id_1)s::BIGINT"
        " AND post_bookmarks.created_at < %(created_at_1)s::TIMESTAMP WITH TIME ZONE UNION ALL"
        in sql
    )
    assert (
        "WHERE comment_bookmarks.user_id = %(user_id_2)s::BIGINT"
        " AND comment_bookmarks.created_at < %(created_at_2)s::TIMESTAMP WITH TIME ZONE ORDER BY"
        in sql
    )
    params = _params(_listed_bookmarks(session))
    assert params["created_at_1"] == params["created_at_2"] == at


async def test_list_bookmarked_items_empty(session: MagicMock) -> None:
    session.execute.return_value = _union_rows()

    page = await list_bookmarked_items(
        cast(AsyncSession, session), user_id=7, limit=25, after=None, before=None
    )

    assert page == BookmarkedItemPage([], None)
    session.scalars.assert_not_awaited()


def _at(minute: int) -> datetime:
    return datetime(2026, 12, 19, 12, minute, tzinfo=UTC)


async def test_list_bookmarked_posts_before(session: MagicMock) -> None:
    # read backwards from the cursor: nearest first
    posts = [Post(slug=f"p{n}") for n in range(3, 6)]
    session.execute.return_value = _rows(*[(post, _at(n)) for n, post in enumerate(posts, 3)])

    page = await list_bookmarked_posts(
        cast(AsyncSession, session), user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == BookmarkedPostPage([posts[1], posts[0]], TimeCursor(_at(3)), TimeCursor(_at(4)))
    statement = _listed_bookmarks(session)
    sql = _sql(statement)
    assert " AND post_bookmarks.created_at > " in sql
    assert "ORDER BY post_bookmarks.created_at ASC, post_bookmarks.post_id ASC" in sql
    assert _at(2) in _params(statement).values()


async def test_list_bookmarked_posts_before_reaches_start(session: MagicMock) -> None:
    first_page = [(Post(slug=f"p{n}"), _at(n)) for n in (3, 2, 1)]
    session.execute.side_effect = [_rows(first_page[0]), _rows(*first_page)]

    page = await list_bookmarked_posts(
        cast(AsyncSession, session), user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == BookmarkedPostPage([first_page[0][0], first_page[1][0]], TimeCursor(_at(2)))
    rerun = _sql(_listed_bookmarks(session))
    assert "post_bookmarks.created_at >" not in rerun
    assert "post_bookmarks.created_at <" not in rerun
    assert "ORDER BY post_bookmarks.created_at DESC, post_bookmarks.post_id DESC" in rerun


async def test_list_bookmarked_posts_after_sets_prev(session: MagicMock) -> None:
    post = Post(slug="p5")
    session.execute.return_value = _rows((post, _at(5)))

    page = await list_bookmarked_posts(
        cast(AsyncSession, session), user_id=7, limit=25, after=TimeCursor(_at(6)), before=None
    )

    assert page == BookmarkedPostPage([post], None, TimeCursor(_at(5)))


async def test_list_bookmarked_comments_before(session: MagicMock) -> None:
    comments = [Comment(slug=f"c{n}xxxx") for n in range(3, 6)]
    session.execute.return_value = _rows(
        *[(comment, _at(n)) for n, comment in enumerate(comments, 3)]
    )

    page = await list_bookmarked_comments(
        cast(AsyncSession, session), user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == BookmarkedCommentPage(
        [comments[1], comments[0]], TimeCursor(_at(3)), TimeCursor(_at(4))
    )
    statement = _listed_bookmarks(session)
    sql = _sql(statement)
    assert " AND comment_bookmarks.created_at > " in sql
    assert "ORDER BY comment_bookmarks.created_at ASC, comment_bookmarks.comment_id ASC" in sql
    assert _at(2) in _params(statement).values()


async def test_list_bookmarked_comments_before_reaches_start(session: MagicMock) -> None:
    first_page = [(Comment(slug=f"c{n}xxxx"), _at(n)) for n in (3, 2, 1)]
    session.execute.side_effect = [_rows(first_page[0]), _rows(*first_page)]

    page = await list_bookmarked_comments(
        cast(AsyncSession, session), user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == BookmarkedCommentPage([first_page[0][0], first_page[1][0]], TimeCursor(_at(2)))
    rerun = _sql(_listed_bookmarks(session))
    assert "comment_bookmarks.created_at >" not in rerun
    assert "comment_bookmarks.created_at <" not in rerun
    assert "ORDER BY comment_bookmarks.created_at DESC, comment_bookmarks.comment_id DESC" in rerun


async def test_list_bookmarked_comments_after_sets_prev(session: MagicMock) -> None:
    comment = Comment(slug="c5xxxx")
    session.execute.return_value = _rows((comment, _at(5)))

    page = await list_bookmarked_comments(
        cast(AsyncSession, session), user_id=7, limit=25, after=TimeCursor(_at(6)), before=None
    )

    assert page == BookmarkedCommentPage([comment], None, TimeCursor(_at(5)))


async def test_list_bookmarked_items_before(session: MagicMock) -> None:
    # read backwards from the cursor: nearest first
    session.execute.return_value = _union_rows(
        ("post", 3, _at(3)), ("comment", 14, _at(4)), ("post", 5, _at(5))
    )
    post = Post(id=3, slug="p3")
    comment = Comment(id=14, slug="c14xxx")
    session.scalars.side_effect = [[post], [comment]]

    page = await list_bookmarked_items(
        cast(AsyncSession, session), user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == BookmarkedItemPage([comment, post], TimeCursor(_at(3)), TimeCursor(_at(4)))
    union, _, _ = _statements(session)
    sql = _sql(union)
    assert (
        " AND post_bookmarks.created_at > %(created_at_1)s::TIMESTAMP WITH TIME ZONE UNION ALL"
        in sql
    )
    assert (
        " AND comment_bookmarks.created_at > %(created_at_2)s::TIMESTAMP WITH TIME ZONE ORDER BY"
        in sql
    )
    assert "ORDER BY created_at ASC, kind ASC, id ASC" in sql
    params = _params(union)
    assert params["created_at_1"] == params["created_at_2"] == _at(2)


async def test_list_bookmarked_items_before_reaches_start(session: MagicMock) -> None:
    first_page = [("post", 3, _at(3)), ("post", 2, _at(2)), ("post", 1, _at(1))]
    session.execute.side_effect = [_union_rows(("post", 3, _at(3))), _union_rows(*first_page)]
    posts: list[Post | Comment] = [Post(id=3, slug="p3"), Post(id=2, slug="p2")]
    session.scalars.return_value = posts

    page = await list_bookmarked_items(
        cast(AsyncSession, session), user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == BookmarkedItemPage(posts, TimeCursor(_at(2)))
    rerun = _sql(session.execute.await_args_list[1].args[0])
    assert "created_at >" not in rerun
    assert "created_at <" not in rerun
    assert "ORDER BY created_at DESC, kind DESC, id DESC" in rerun
    # only the first page's items are loaded
    session.scalars.assert_awaited_once()


async def test_list_bookmarked_items_after_sets_prev(session: MagicMock) -> None:
    session.execute.return_value = _union_rows(("post", 5, _at(5)), ("comment", 14, _at(4)))
    post = Post(id=5, slug="p5")
    comment = Comment(id=14, slug="c14xxx")
    session.scalars.side_effect = [[post], [comment]]

    page = await list_bookmarked_items(
        cast(AsyncSession, session), user_id=7, limit=25, after=TimeCursor(_at(6)), before=None
    )

    assert page == BookmarkedItemPage([post, comment], None, TimeCursor(_at(5)))
