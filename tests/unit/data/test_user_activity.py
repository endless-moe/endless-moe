from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec

from sqlalchemy import Result
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.user_activity import UserItemPage, list_user_items
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post

AT = datetime(2026, 12, 20, 12, tzinfo=UTC)


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(statement.compile(dialect=dialect))


def _params(statement: Any) -> dict[str, Any]:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    params: dict[str, Any] = statement.compile(dialect=dialect).params
    return params


def _union_rows(*rows: tuple[str, int, datetime]) -> MagicMock:
    result: MagicMock = create_autospec(Result, instance=True)
    result.all.return_value = list(rows)
    return result


def _statements(session: MagicMock) -> list[Any]:
    statements = [session.execute.await_args.args[0]]
    return statements + [call.args[0] for call in session.scalars.await_args_list]


async def _list(
    session: MagicMock,
    *,
    limit: int = 25,
    after: TimeCursor | None = None,
    before: TimeCursor | None = None,
    include_hidden_posts: bool = False,
    include_hidden_comments: bool = False,
) -> UserItemPage:
    return await list_user_items(
        cast(AsyncSession, session),
        user_id=7,
        limit=limit,
        after=after,
        before=before,
        include_hidden_posts=include_hidden_posts,
        include_hidden_comments=include_hidden_comments,
    )


async def test_list_user_items(session: MagicMock) -> None:
    rows = [
        ("comment", 12, datetime(2026, 12, 20, 12, 3, tzinfo=UTC)),
        ("post", 5, datetime(2026, 12, 20, 12, 2, tzinfo=UTC)),
        ("comment", 11, datetime(2026, 12, 20, 12, 1, tzinfo=UTC)),
    ]
    session.execute.return_value = _union_rows(*rows)
    post = Post(id=5, slug="p5")
    comments = [Comment(id=11, slug="c11xxx"), Comment(id=12, slug="c12xxx")]
    # loaded in an order of the database's choosing
    session.scalars.side_effect = [[post], comments]

    page = await _list(session, limit=3)

    assert page == UserItemPage([comments[1], post, comments[0]], None)
    union, posts, loaded_comments = _statements(session)
    assert _sql(union) == (
        "SELECT 'post' AS kind, posts.id AS id, posts.created_at \n"
        "FROM posts \n"
        "WHERE posts.user_id = %(user_id_1)s::BIGINT"
        " AND posts.deleted_at IS NULL AND posts.removed_at IS NULL UNION ALL "
        "SELECT 'comment' AS kind, comments.id AS id, comments.created_at \n"
        "FROM comments \n"
        "WHERE comments.user_id = %(user_id_2)s::BIGINT"
        " AND comments.deleted_at IS NULL AND comments.removed_at IS NULL "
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
    assert "JOIN users AS users_3 ON users_3.id = comments.user_id" in comment_sql
    assert "LEFT OUTER JOIN users AS users_4 ON users_4.id = comments.removed_by_id" in comment_sql
    assert [12, 11] in _params(loaded_comments).values()


async def test_list_user_items_extra_row_means_next_page(session: MagicMock) -> None:
    rows = [("post", n, datetime(2026, 12, 20, 12, n, tzinfo=UTC)) for n in range(1, 27)]
    session.execute.return_value = _union_rows(*rows)
    posts = [Post(id=n, slug=f"p{n}") for n in range(1, 26)]
    session.scalars.return_value = posts

    page = await _list(session)

    assert page.items == posts
    assert page.next_after == TimeCursor(datetime(2026, 12, 20, 12, 25, tzinfo=UTC))
    union, loaded = _statements(session)
    assert _params(union)["param_1"] == 26
    # only posts are on the page, so comments aren't loaded
    assert list(range(1, 26)) in _params(loaded).values()


async def test_list_user_items_only_comments(session: MagicMock) -> None:
    session.execute.return_value = _union_rows(("comment", 12, AT))
    comment = Comment(id=12, slug="c12xxx")
    session.scalars.return_value = [comment]

    page = await _list(session)

    assert page == UserItemPage([comment], None)
    _, loaded = _statements(session)
    assert "FROM comments" in _sql(loaded)


async def test_list_user_items_skips_vanished(session: MagicMock) -> None:
    session.execute.return_value = _union_rows(("post", 5, AT), ("post", 4, AT))
    post = Post(id=4, slug="p4")
    # post 5 was deleted between the two queries
    session.scalars.return_value = [post]

    assert await _list(session) == UserItemPage([post], None)


async def test_list_user_items_after(session: MagicMock) -> None:
    at = datetime(2026, 12, 20, 12, 0, 0, 5, tzinfo=UTC)
    session.execute.return_value = _union_rows()

    assert await _list(session, after=TimeCursor(at)) == UserItemPage([], None)

    (union,) = _statements(session)
    sql = _sql(union)
    assert " AND posts.created_at < %(created_at_1)s::TIMESTAMP WITH TIME ZONE UNION ALL" in sql
    assert " AND comments.created_at < %(created_at_2)s::TIMESTAMP WITH TIME ZONE ORDER BY" in sql
    params = _params(union)
    assert params["created_at_1"] == params["created_at_2"] == at


def _at(minute: int) -> datetime:
    return datetime(2026, 12, 20, 12, minute, tzinfo=UTC)


async def test_list_user_items_before(session: MagicMock) -> None:
    # read backwards from the cursor: nearest first
    session.execute.return_value = _union_rows(
        ("post", 3, _at(3)), ("comment", 14, _at(4)), ("post", 5, _at(5))
    )
    post = Post(id=3, slug="p3")
    comment = Comment(id=14, slug="c14xxx")
    session.scalars.side_effect = [[post], [comment]]

    page = await _list(session, limit=2, before=TimeCursor(_at(2)))

    assert page == UserItemPage([comment, post], TimeCursor(_at(3)), TimeCursor(_at(4)))
    union, _, _ = _statements(session)
    sql = _sql(union)
    assert " AND posts.created_at > %(created_at_1)s::TIMESTAMP WITH TIME ZONE UNION ALL" in sql
    assert " AND comments.created_at > %(created_at_2)s::TIMESTAMP WITH TIME ZONE ORDER BY" in sql
    assert "ORDER BY created_at ASC, kind ASC, id ASC" in sql
    params = _params(union)
    assert params["created_at_1"] == params["created_at_2"] == _at(2)


async def test_list_user_items_before_reaches_start(session: MagicMock) -> None:
    first_page = [("post", 3, _at(3)), ("post", 2, _at(2)), ("post", 1, _at(1))]
    session.execute.side_effect = [_union_rows(("post", 3, _at(3))), _union_rows(*first_page)]
    posts: list[Post | Comment] = [Post(id=3, slug="p3"), Post(id=2, slug="p2")]
    session.scalars.return_value = posts

    page = await _list(session, limit=2, before=TimeCursor(_at(2)), include_hidden_comments=True)

    assert page == UserItemPage(posts, TimeCursor(_at(2)))
    rerun = _sql(session.execute.await_args_list[1].args[0])
    assert "created_at >" not in rerun
    assert "created_at <" not in rerun
    assert "ORDER BY created_at DESC, kind DESC, id DESC" in rerun
    assert "comments.admin_deleted" in rerun
    # only the first page's items are loaded
    session.scalars.assert_awaited_once()


async def test_list_user_items_after_sets_prev(session: MagicMock) -> None:
    session.execute.return_value = _union_rows(("post", 5, _at(5)), ("comment", 14, _at(4)))
    post = Post(id=5, slug="p5")
    comment = Comment(id=14, slug="c14xxx")
    session.scalars.side_effect = [[post], [comment]]

    page = await _list(session, after=TimeCursor(_at(6)))

    assert page == UserItemPage([post, comment], None, TimeCursor(_at(5)))


async def test_list_user_items_include_hidden_comments_only(session: MagicMock) -> None:
    session.execute.return_value = _union_rows()

    await _list(session, include_hidden_comments=True)

    (union,) = _statements(session)
    sql = _sql(union)
    assert (
        "WHERE posts.user_id = %(user_id_1)s::BIGINT"
        " AND posts.deleted_at IS NULL AND posts.removed_at IS NULL UNION ALL"
    ) in sql
    # removed and admin-deleted comments are included; comments their author deleted stay out
    assert (
        "WHERE comments.user_id = %(user_id_2)s::BIGINT"
        " AND (comments.deleted_at IS NULL OR comments.admin_deleted) ORDER BY"
    ) in sql


async def test_list_user_items_include_hidden_posts_only(session: MagicMock) -> None:
    session.execute.return_value = _union_rows()

    await _list(session, include_hidden_posts=True)

    (union,) = _statements(session)
    sql = _sql(union)
    assert (
        "WHERE posts.user_id = %(user_id_1)s::BIGINT"
        " AND (posts.deleted_at IS NULL OR posts.admin_deleted) UNION ALL"
    ) in sql
    assert (
        "WHERE comments.user_id = %(user_id_2)s::BIGINT"
        " AND comments.deleted_at IS NULL AND comments.removed_at IS NULL ORDER BY"
    ) in sql


async def test_list_user_items_empty(session: MagicMock) -> None:
    session.execute.return_value = _union_rows()

    assert await _list(session) == UserItemPage([], None)
    session.scalars.assert_not_awaited()
