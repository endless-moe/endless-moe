from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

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
from tests.unit.builders import make_comment, make_post
from tests.unit.data.statements import executed, params, result_rows, sql

AT = datetime(2026, 12, 19, 12, tzinfo=UTC)


async def test_add_post_bookmark(session: MagicMock) -> None:
    await add_post_bookmark(session, user_id=7, post_id=3, at=AT)

    statement = executed(session)
    assert sql(statement) == (
        "INSERT INTO post_bookmarks (user_id, post_id, created_at) "
        "VALUES (%(user_id)s::BIGINT, %(post_id)s::BIGINT, "
        "%(created_at)s::TIMESTAMP WITH TIME ZONE) "
        "ON CONFLICT (user_id, post_id) DO NOTHING"
    )
    assert params(statement) == {"user_id": 7, "post_id": 3, "created_at": AT}
    session.commit.assert_not_awaited()


async def test_delete_post_bookmark(session: MagicMock) -> None:
    await delete_post_bookmark(session, user_id=7, post_id=3)

    statement = executed(session)
    assert sql(statement) == (
        "DELETE FROM post_bookmarks WHERE post_bookmarks.user_id = %(user_id_1)s::BIGINT "
        "AND post_bookmarks.post_id = %(post_id_1)s::BIGINT"
    )
    assert params(statement) == {"user_id_1": 7, "post_id_1": 3}
    session.commit.assert_not_awaited()


async def test_add_comment_bookmark(session: MagicMock) -> None:
    await add_comment_bookmark(session, user_id=7, comment_id=12, at=AT)

    statement = executed(session)
    assert sql(statement) == (
        "INSERT INTO comment_bookmarks (user_id, comment_id, created_at) "
        "VALUES (%(user_id)s::BIGINT, %(comment_id)s::BIGINT, "
        "%(created_at)s::TIMESTAMP WITH TIME ZONE) "
        "ON CONFLICT (user_id, comment_id) DO NOTHING"
    )
    assert params(statement) == {"user_id": 7, "comment_id": 12, "created_at": AT}
    session.commit.assert_not_awaited()


async def test_delete_comment_bookmark(session: MagicMock) -> None:
    await delete_comment_bookmark(session, user_id=7, comment_id=12)

    statement = executed(session)
    assert sql(statement) == (
        "DELETE FROM comment_bookmarks WHERE comment_bookmarks.user_id = %(user_id_1)s::BIGINT "
        "AND comment_bookmarks.comment_id = %(comment_id_1)s::BIGINT"
    )
    assert params(statement) == {"user_id_1": 7, "comment_id_1": 12}
    session.commit.assert_not_awaited()


async def test_list_bookmarked_post_ids(session: MagicMock) -> None:
    session.scalars.return_value = [3, 5]

    ids = await list_bookmarked_post_ids(session, user_id=7, post_ids=[3, 5, 8])

    assert ids == {3, 5}
    statement = session.scalars.await_args.args[0]
    assert sql(statement) == (
        "SELECT post_bookmarks.post_id "
        "FROM post_bookmarks "
        "WHERE post_bookmarks.user_id = %(user_id_1)s::BIGINT "
        "AND post_bookmarks.post_id IN (__[POSTCOMPILE_post_id_1])"
    )
    assert params(statement) == {"user_id_1": 7, "post_id_1": [3, 5, 8]}


async def test_list_bookmarked_post_ids_empty(session: MagicMock) -> None:
    assert await list_bookmarked_post_ids(session, user_id=7, post_ids=[]) == set()

    session.scalars.assert_not_awaited()
    session.execute.assert_not_awaited()


async def test_list_bookmarked_comment_ids(session: MagicMock) -> None:
    session.scalars.return_value = [12]

    ids = await list_bookmarked_comment_ids(session, user_id=7, comment_ids=[12, 14])

    assert ids == {12}
    statement = session.scalars.await_args.args[0]
    assert sql(statement) == (
        "SELECT comment_bookmarks.comment_id "
        "FROM comment_bookmarks "
        "WHERE comment_bookmarks.user_id = %(user_id_1)s::BIGINT "
        "AND comment_bookmarks.comment_id IN (__[POSTCOMPILE_comment_id_1])"
    )
    assert params(statement) == {"user_id_1": 7, "comment_id_1": [12, 14]}


async def test_list_bookmarked_comment_ids_empty(session: MagicMock) -> None:
    assert await list_bookmarked_comment_ids(session, user_id=7, comment_ids=[]) == set()

    session.scalars.assert_not_awaited()
    session.execute.assert_not_awaited()


async def test_delete_user_bookmarks(session: MagicMock) -> None:
    await delete_user_bookmarks(session, user_id=7)

    assert [
        sql(awaited.args[0], literal_binds=True) for awaited in session.execute.await_args_list
    ] == [
        "DELETE FROM post_bookmarks WHERE post_bookmarks.user_id = 7",
        "DELETE FROM comment_bookmarks WHERE comment_bookmarks.user_id = 7",
    ]
    session.commit.assert_not_awaited()


async def test_list_bookmarked_posts_first_page(session: MagicMock) -> None:
    rows = [
        (make_post(slug=f"p{n}"), datetime(2026, 12, 19, 12, n, tzinfo=UTC)) for n in range(1, 4)
    ]
    session.execute.return_value = result_rows(*rows)

    page = await list_bookmarked_posts(session, user_id=7, limit=3, after=None, before=None)

    assert page == BookmarkedPostPage([post for post, _ in rows], None)
    statement = executed(session)
    compiled = sql(statement)
    assert "JOIN post_bookmarks ON post_bookmarks.post_id = posts.id" in compiled
    assert "WHERE post_bookmarks.user_id = %(user_id_1)s::BIGINT ORDER BY" in compiled
    assert compiled.endswith(
        "ORDER BY post_bookmarks.created_at DESC, post_bookmarks.post_id DESC "
        "LIMIT %(param_1)s::INTEGER"
    )
    # removed and deleted posts stay listed
    assert "removed_at IS NULL" not in compiled
    assert "deleted_at IS NULL" not in compiled
    # group, author and remover are loaded
    assert "JOIN groups AS groups_1" in compiled
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = posts.removed_by_id" in compiled
    assert params(statement)["user_id_1"] == 7
    assert params(statement)["param_1"] == 4
    session.scalar.assert_not_awaited()


async def test_list_bookmarked_posts_extra_row_means_next_page(session: MagicMock) -> None:
    rows = [
        (make_post(slug=f"p{n}"), datetime(2026, 12, 19, 12, n, tzinfo=UTC)) for n in range(1, 27)
    ]
    session.execute.return_value = result_rows(*rows)

    page = await list_bookmarked_posts(session, user_id=7, limit=25, after=None, before=None)

    assert page.posts == [post for post, _ in rows[:25]]
    assert page.next_after == TimeCursor(datetime(2026, 12, 19, 12, 25, tzinfo=UTC))
    assert params(executed(session))["param_1"] == 26


async def test_list_bookmarked_posts_after(session: MagicMock) -> None:
    at = datetime(2026, 12, 19, 12, 0, 0, 5, tzinfo=UTC)
    session.execute.return_value = result_rows()

    page = await list_bookmarked_posts(
        session, user_id=7, limit=25, after=TimeCursor(at), before=None
    )

    assert page == BookmarkedPostPage([], None)
    statement = executed(session)
    # the position is the time alone, so it holds after the entry there is unbookmarked
    compiled = sql(statement)
    assert (
        "WHERE post_bookmarks.user_id = %(user_id_1)s::BIGINT AND post_bookmarks.created_at < "
        in compiled
    )
    assert "::TIMESTAMP WITH TIME ZONE ORDER BY post_bookmarks.created_at DESC" in compiled
    assert at in params(statement).values()
    session.scalar.assert_not_awaited()


async def test_list_bookmarked_comments_first_page(session: MagicMock) -> None:
    rows = [
        (make_comment(slug=f"c{n}xxxx"), datetime(2026, 12, 19, 12, n, tzinfo=UTC))
        for n in range(1, 4)
    ]
    session.execute.return_value = result_rows(*rows)

    page = await list_bookmarked_comments(session, user_id=7, limit=3, after=None, before=None)

    assert page == BookmarkedCommentPage([comment for comment, _ in rows], None)
    statement = executed(session)
    compiled = sql(statement)
    assert "JOIN comment_bookmarks ON comment_bookmarks.comment_id = comments.id" in compiled
    assert "WHERE comment_bookmarks.user_id = %(user_id_2)s::BIGINT ORDER BY" in compiled
    assert compiled.endswith(
        "ORDER BY comment_bookmarks.created_at DESC, comment_bookmarks.comment_id DESC "
        "LIMIT %(param_1)s::INTEGER"
    )
    # removed and deleted comments stay listed
    assert "removed_at IS NULL" not in compiled
    assert "deleted_at IS NULL" not in compiled
    # author, remover, and the post with its group, author and remover are loaded
    assert "JOIN posts AS posts_1 ON posts_1.id = comments.post_id" in compiled
    assert "JOIN groups AS groups_1 ON groups_1.id = posts_1.group_id" in compiled
    assert "JOIN users AS users_1 ON users_1.id = posts_1.user_id" in compiled
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = posts_1.removed_by_id" in compiled
    assert "JOIN users AS users_3 ON users_3.id = comments.user_id" in compiled
    assert "LEFT OUTER JOIN users AS users_4 ON users_4.id = comments.removed_by_id" in compiled
    assert params(statement)["user_id_2"] == 7
    assert params(statement)["param_1"] == 4
    session.scalar.assert_not_awaited()


async def test_list_bookmarked_comments_extra_row_means_next_page(session: MagicMock) -> None:
    rows = [
        (make_comment(slug=f"c{n}xxxx"), datetime(2026, 12, 19, 12, n, tzinfo=UTC))
        for n in range(1, 27)
    ]
    session.execute.return_value = result_rows(*rows)

    page = await list_bookmarked_comments(session, user_id=7, limit=25, after=None, before=None)

    assert page.comments == [comment for comment, _ in rows[:25]]
    assert page.next_after == TimeCursor(datetime(2026, 12, 19, 12, 25, tzinfo=UTC))
    assert params(executed(session))["param_1"] == 26


async def test_list_bookmarked_comments_after(session: MagicMock) -> None:
    at = datetime(2026, 12, 19, 12, 0, 0, 5, tzinfo=UTC)
    session.execute.return_value = result_rows()

    page = await list_bookmarked_comments(
        session, user_id=7, limit=25, after=TimeCursor(at), before=None
    )

    assert page == BookmarkedCommentPage([], None)
    statement = executed(session)
    compiled = sql(statement)
    assert (
        "WHERE comment_bookmarks.user_id = %(user_id_2)s::BIGINT"
        " AND comment_bookmarks.created_at < " in compiled
    )
    assert "::TIMESTAMP WITH TIME ZONE ORDER BY comment_bookmarks.created_at DESC" in compiled
    assert at in params(statement).values()
    session.scalar.assert_not_awaited()


def _statements(session: MagicMock) -> list[Any]:
    return [executed(session)] + [call.args[0] for call in session.scalars.await_args_list]


async def test_list_bookmarked_items(session: MagicMock) -> None:
    rows = [
        ("comment", 12, datetime(2026, 12, 19, 12, 3, tzinfo=UTC)),
        ("post", 5, datetime(2026, 12, 19, 12, 2, tzinfo=UTC)),
        ("comment", 11, datetime(2026, 12, 19, 12, 1, tzinfo=UTC)),
    ]
    session.execute.return_value = result_rows(*rows)
    post = make_post(id=5, slug="p5")
    comments = [make_comment(id=11, slug="c11xxx"), make_comment(id=12, slug="c12xxx")]
    # loaded in an order of the database's choosing
    session.scalars.side_effect = [[post], comments]

    page = await list_bookmarked_items(session, user_id=7, limit=3, after=None, before=None)

    assert page == BookmarkedItemPage([comments[1], post, comments[0]], None)
    union, posts, loaded_comments = _statements(session)
    compiled = sql(union)
    assert compiled.startswith(
        "SELECT 'post' AS kind, post_bookmarks.post_id AS id, post_bookmarks.created_at "
        "FROM post_bookmarks "
        "WHERE post_bookmarks.user_id = %(user_id_1)s::BIGINT UNION ALL "
        "SELECT 'comment' AS kind, comment_bookmarks.comment_id AS id,"
        " comment_bookmarks.created_at "
        "FROM comment_bookmarks "
        "WHERE comment_bookmarks.user_id = %(user_id_2)s::BIGINT "
        "ORDER BY created_at DESC, kind DESC, id DESC "
        "LIMIT %(param_1)s::INTEGER"
    )
    bound = params(union)
    assert bound["user_id_1"] == bound["user_id_2"] == 7
    assert bound["param_1"] == 4
    post_sql = sql(posts)
    assert "WHERE posts.id IN (__[POSTCOMPILE_" in post_sql
    assert "JOIN groups AS groups_1" in post_sql
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = posts.removed_by_id" in post_sql
    assert [5] in params(posts).values()
    comment_sql = sql(loaded_comments)
    assert "WHERE comments.id IN (__[POSTCOMPILE_" in comment_sql
    assert "JOIN posts AS posts_1 ON posts_1.id = comments.post_id" in comment_sql
    assert "JOIN groups AS groups_1 ON groups_1.id = posts_1.group_id" in comment_sql
    assert "JOIN users AS users_3 ON users_3.id = comments.user_id" in comment_sql
    assert "LEFT OUTER JOIN users AS users_4 ON users_4.id = comments.removed_by_id" in comment_sql
    assert [12, 11] in params(loaded_comments).values()


async def test_list_bookmarked_items_extra_row_means_next_page(session: MagicMock) -> None:
    rows = [("post", n, datetime(2026, 12, 19, 12, n, tzinfo=UTC)) for n in range(1, 27)]
    session.execute.return_value = result_rows(*rows)
    posts = [make_post(id=n, slug=f"p{n}") for n in range(1, 26)]
    session.scalars.return_value = posts

    page = await list_bookmarked_items(session, user_id=7, limit=25, after=None, before=None)

    assert page.items == posts
    assert page.next_after == TimeCursor(datetime(2026, 12, 19, 12, 25, tzinfo=UTC))
    union, loaded = _statements(session)
    assert params(union)["param_1"] == 26
    # only posts are on the page, so comments aren't loaded
    assert list(range(1, 26)) in params(loaded).values()


async def test_list_bookmarked_items_only_comments(session: MagicMock) -> None:
    session.execute.return_value = result_rows(("comment", 12, AT))
    comment = make_comment(id=12, slug="c12xxx")
    session.scalars.return_value = [comment]

    page = await list_bookmarked_items(session, user_id=7, limit=25, after=None, before=None)

    assert page == BookmarkedItemPage([comment], None)
    _, loaded = _statements(session)
    assert "FROM comments" in sql(loaded)


async def test_list_bookmarked_items_skips_vanished(session: MagicMock) -> None:
    session.execute.return_value = result_rows(("post", 5, AT), ("post", 4, AT))
    post = make_post(id=4, slug="p4")
    # post 5 was deleted between the two queries
    session.scalars.return_value = [post]

    page = await list_bookmarked_items(session, user_id=7, limit=25, after=None, before=None)

    assert page == BookmarkedItemPage([post], None)


async def test_list_bookmarked_items_after(session: MagicMock) -> None:
    at = datetime(2026, 12, 19, 12, 0, 0, 5, tzinfo=UTC)
    session.execute.return_value = result_rows()

    page = await list_bookmarked_items(
        session, user_id=7, limit=25, after=TimeCursor(at), before=None
    )

    assert page == BookmarkedItemPage([], None)
    compiled = sql(executed(session))
    assert (
        "WHERE post_bookmarks.user_id = %(user_id_1)s::BIGINT"
        " AND post_bookmarks.created_at < %(created_at_1)s::TIMESTAMP WITH TIME ZONE UNION ALL"
        in compiled
    )
    assert (
        "WHERE comment_bookmarks.user_id = %(user_id_2)s::BIGINT"
        " AND comment_bookmarks.created_at < %(created_at_2)s::TIMESTAMP WITH TIME ZONE ORDER BY"
        in compiled
    )
    bound = params(executed(session))
    assert bound["created_at_1"] == bound["created_at_2"] == at


async def test_list_bookmarked_items_empty(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    page = await list_bookmarked_items(session, user_id=7, limit=25, after=None, before=None)

    assert page == BookmarkedItemPage([], None)
    session.scalars.assert_not_awaited()


def _at(minute: int) -> datetime:
    return datetime(2026, 12, 19, 12, minute, tzinfo=UTC)


async def test_list_bookmarked_posts_before(session: MagicMock) -> None:
    # read backwards from the cursor: nearest first
    posts = [make_post(slug=f"p{n}") for n in range(3, 6)]
    session.execute.return_value = result_rows(*[(post, _at(n)) for n, post in enumerate(posts, 3)])

    page = await list_bookmarked_posts(
        session, user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == BookmarkedPostPage([posts[1], posts[0]], TimeCursor(_at(3)), TimeCursor(_at(4)))
    statement = executed(session)
    compiled = sql(statement)
    assert " AND post_bookmarks.created_at > " in compiled
    assert "ORDER BY post_bookmarks.created_at ASC, post_bookmarks.post_id ASC" in compiled
    assert _at(2) in params(statement).values()


async def test_list_bookmarked_posts_before_reaches_start(session: MagicMock) -> None:
    first_page = [(make_post(slug=f"p{n}"), _at(n)) for n in (3, 2, 1)]
    session.execute.side_effect = [result_rows(first_page[0]), result_rows(*first_page)]

    page = await list_bookmarked_posts(
        session, user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == BookmarkedPostPage([first_page[0][0], first_page[1][0]], TimeCursor(_at(2)))
    rerun = sql(executed(session))
    assert "post_bookmarks.created_at >" not in rerun
    assert "post_bookmarks.created_at <" not in rerun
    assert "ORDER BY post_bookmarks.created_at DESC, post_bookmarks.post_id DESC" in rerun


async def test_list_bookmarked_posts_after_sets_prev(session: MagicMock) -> None:
    post = make_post(slug="p5")
    session.execute.return_value = result_rows((post, _at(5)))

    page = await list_bookmarked_posts(
        session, user_id=7, limit=25, after=TimeCursor(_at(6)), before=None
    )

    assert page == BookmarkedPostPage([post], None, TimeCursor(_at(5)))


async def test_list_bookmarked_comments_before(session: MagicMock) -> None:
    comments = [make_comment(slug=f"c{n}xxxx") for n in range(3, 6)]
    session.execute.return_value = result_rows(
        *[(comment, _at(n)) for n, comment in enumerate(comments, 3)]
    )

    page = await list_bookmarked_comments(
        session, user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == BookmarkedCommentPage(
        [comments[1], comments[0]], TimeCursor(_at(3)), TimeCursor(_at(4))
    )
    statement = executed(session)
    compiled = sql(statement)
    assert " AND comment_bookmarks.created_at > " in compiled
    assert "ORDER BY comment_bookmarks.created_at ASC, comment_bookmarks.comment_id ASC" in compiled
    assert _at(2) in params(statement).values()


async def test_list_bookmarked_comments_before_reaches_start(session: MagicMock) -> None:
    first_page = [(make_comment(slug=f"c{n}xxxx"), _at(n)) for n in (3, 2, 1)]
    session.execute.side_effect = [result_rows(first_page[0]), result_rows(*first_page)]

    page = await list_bookmarked_comments(
        session, user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == BookmarkedCommentPage([first_page[0][0], first_page[1][0]], TimeCursor(_at(2)))
    rerun = sql(executed(session))
    assert "comment_bookmarks.created_at >" not in rerun
    assert "comment_bookmarks.created_at <" not in rerun
    assert "ORDER BY comment_bookmarks.created_at DESC, comment_bookmarks.comment_id DESC" in rerun


async def test_list_bookmarked_comments_after_sets_prev(session: MagicMock) -> None:
    comment = make_comment(slug="c5xxxx")
    session.execute.return_value = result_rows((comment, _at(5)))

    page = await list_bookmarked_comments(
        session, user_id=7, limit=25, after=TimeCursor(_at(6)), before=None
    )

    assert page == BookmarkedCommentPage([comment], None, TimeCursor(_at(5)))


async def test_list_bookmarked_items_before(session: MagicMock) -> None:
    # read backwards from the cursor: nearest first
    session.execute.return_value = result_rows(
        ("post", 3, _at(3)), ("comment", 14, _at(4)), ("post", 5, _at(5))
    )
    post = make_post(id=3, slug="p3")
    comment = make_comment(id=14, slug="c14xxx")
    session.scalars.side_effect = [[post], [comment]]

    page = await list_bookmarked_items(
        session, user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == BookmarkedItemPage([comment, post], TimeCursor(_at(3)), TimeCursor(_at(4)))
    union, _, _ = _statements(session)
    compiled = sql(union)
    assert (
        " AND post_bookmarks.created_at > %(created_at_1)s::TIMESTAMP WITH TIME ZONE UNION ALL"
        in compiled
    )
    assert (
        " AND comment_bookmarks.created_at > %(created_at_2)s::TIMESTAMP WITH TIME ZONE ORDER BY"
        in compiled
    )
    assert "ORDER BY created_at ASC, kind ASC, id ASC" in compiled
    bound = params(union)
    assert bound["created_at_1"] == bound["created_at_2"] == _at(2)


async def test_list_bookmarked_items_before_reaches_start(session: MagicMock) -> None:
    first_page = [("post", 3, _at(3)), ("post", 2, _at(2)), ("post", 1, _at(1))]
    session.execute.side_effect = [result_rows(("post", 3, _at(3))), result_rows(*first_page)]
    posts: list[Post | Comment] = [make_post(id=3, slug="p3"), make_post(id=2, slug="p2")]
    session.scalars.return_value = posts

    page = await list_bookmarked_items(
        session, user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == BookmarkedItemPage(posts, TimeCursor(_at(2)))
    rerun = sql(executed(session, 1))
    assert "created_at >" not in rerun
    assert "created_at <" not in rerun
    assert "ORDER BY created_at DESC, kind DESC, id DESC" in rerun
    # only the first page's items are loaded
    session.scalars.assert_awaited_once()


async def test_list_bookmarked_items_after_sets_prev(session: MagicMock) -> None:
    session.execute.return_value = result_rows(("post", 5, _at(5)), ("comment", 14, _at(4)))
    post = make_post(id=5, slug="p5")
    comment = make_comment(id=14, slug="c14xxx")
    session.scalars.side_effect = [[post], [comment]]

    page = await list_bookmarked_items(
        session, user_id=7, limit=25, after=TimeCursor(_at(6)), before=None
    )

    assert page == BookmarkedItemPage([post, comment], None, TimeCursor(_at(5)))
