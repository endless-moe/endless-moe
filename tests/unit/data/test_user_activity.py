from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import pytest

from endless_moe.data.user_activity import UserItemPage, list_user_items, lock_deletion_items
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post
from tests.unit.builders import make_comment, make_post
from tests.unit.data.statements import executed, params, result_rows, sql

AT = datetime(2026, 12, 20, 12, tzinfo=UTC)


def _statements(session: MagicMock) -> list[Any]:
    return [executed(session), *(call.args[0] for call in session.scalars.await_args_list)]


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
        session,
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
    session.execute.return_value = result_rows(*rows)
    post = make_post(id=5, slug="p5")
    comments = [make_comment(id=11, slug="c11xxx"), make_comment(id=12, slug="c12xxx")]
    # the database can return these in any order
    session.scalars.side_effect = [[post], comments]

    page = await _list(session, limit=3)

    assert page == UserItemPage([comments[1], post, comments[0]], None)
    union, posts, loaded_comments = _statements(session)
    assert sql(union) == (
        "SELECT 'post' AS kind, posts.id AS id, posts.created_at "
        "FROM posts "
        "WHERE posts.user_id = %(user_id_1)s::BIGINT"
        " AND posts.deleted_at IS NULL AND posts.removed_at IS NULL UNION ALL "
        "SELECT 'comment' AS kind, comments.id AS id, comments.created_at "
        "FROM comments "
        "WHERE comments.user_id = %(user_id_2)s::BIGINT"
        " AND comments.deleted_at IS NULL AND comments.removed_at IS NULL "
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
    assert "JOIN users AS users_3 ON users_3.id = comments.user_id" in comment_sql
    assert "LEFT OUTER JOIN users AS users_4 ON users_4.id = comments.removed_by_id" in comment_sql
    assert [12, 11] in params(loaded_comments).values()


async def test_list_user_items_extra_row_means_next_page(session: MagicMock) -> None:
    rows = [("post", n, datetime(2026, 12, 20, 12, n, tzinfo=UTC)) for n in range(1, 27)]
    session.execute.return_value = result_rows(*rows)
    posts = [make_post(id=n, slug=f"p{n}") for n in range(1, 26)]
    session.scalars.return_value = posts

    page = await _list(session)

    assert page.items == posts
    assert page.next_after == TimeCursor(datetime(2026, 12, 20, 12, 25, tzinfo=UTC))
    union, loaded = _statements(session)
    assert params(union)["param_1"] == 26
    # only posts are on the page, so comments aren't loaded
    assert list(range(1, 26)) in params(loaded).values()


async def test_list_user_items_only_comments(session: MagicMock) -> None:
    session.execute.return_value = result_rows(("comment", 12, AT))
    comment = make_comment(id=12, slug="c12xxx")
    session.scalars.return_value = [comment]

    page = await _list(session)

    assert page == UserItemPage([comment], None)
    _, loaded = _statements(session)
    assert "FROM comments" in sql(loaded)


async def test_list_user_items_skips_vanished(session: MagicMock) -> None:
    session.execute.return_value = result_rows(("post", 5, AT), ("post", 4, AT))
    post = make_post(id=4, slug="p4")
    # post 5 was deleted between the two queries
    session.scalars.return_value = [post]

    assert await _list(session) == UserItemPage([post], None)


async def test_list_user_items_after(session: MagicMock) -> None:
    at = datetime(2026, 12, 20, 12, 0, 0, 5, tzinfo=UTC)
    session.execute.return_value = result_rows()

    assert await _list(session, after=TimeCursor(at)) == UserItemPage([], None)

    (union,) = _statements(session)
    compiled = sql(union)
    assert (
        " AND posts.created_at < %(created_at_1)s::TIMESTAMP WITH TIME ZONE UNION ALL" in compiled
    )
    assert (
        " AND comments.created_at < %(created_at_2)s::TIMESTAMP WITH TIME ZONE ORDER BY" in compiled
    )
    bound = params(union)
    assert bound["created_at_1"] == bound["created_at_2"] == at


def _at(minute: int) -> datetime:
    return datetime(2026, 12, 20, 12, minute, tzinfo=UTC)


async def test_list_user_items_before(session: MagicMock) -> None:
    # the query returns the rows nearest the cursor first
    session.execute.return_value = result_rows(
        ("post", 3, _at(3)), ("comment", 14, _at(4)), ("post", 5, _at(5))
    )
    post = make_post(id=3, slug="p3")
    comment = make_comment(id=14, slug="c14xxx")
    session.scalars.side_effect = [[post], [comment]]

    page = await _list(session, limit=2, before=TimeCursor(_at(2)))

    assert page == UserItemPage([comment, post], TimeCursor(_at(3)), TimeCursor(_at(4)))
    union, _, _ = _statements(session)
    compiled = sql(union)
    assert (
        " AND posts.created_at > %(created_at_1)s::TIMESTAMP WITH TIME ZONE UNION ALL" in compiled
    )
    assert (
        " AND comments.created_at > %(created_at_2)s::TIMESTAMP WITH TIME ZONE ORDER BY" in compiled
    )
    assert "ORDER BY created_at ASC, kind ASC, id ASC" in compiled
    bound = params(union)
    assert bound["created_at_1"] == bound["created_at_2"] == _at(2)


async def test_list_user_items_before_reaches_start(session: MagicMock) -> None:
    first_page = [("post", 3, _at(3)), ("post", 2, _at(2)), ("post", 1, _at(1))]
    session.execute.side_effect = [result_rows(("post", 3, _at(3))), result_rows(*first_page)]
    posts: list[Post | Comment] = [make_post(id=3, slug="p3"), make_post(id=2, slug="p2")]
    session.scalars.return_value = posts

    page = await _list(session, limit=2, before=TimeCursor(_at(2)), include_hidden_comments=True)

    assert page == UserItemPage(posts, TimeCursor(_at(2)))
    rerun = sql(executed(session, 1))
    assert "created_at >" not in rerun
    assert "created_at <" not in rerun
    assert "ORDER BY created_at DESC, kind DESC, id DESC" in rerun
    assert "comments.admin_deleted" in rerun
    # only the first page's items are loaded
    session.scalars.assert_awaited_once()


async def test_list_user_items_after_sets_prev(session: MagicMock) -> None:
    session.execute.return_value = result_rows(("post", 5, _at(5)), ("comment", 14, _at(4)))
    post = make_post(id=5, slug="p5")
    comment = make_comment(id=14, slug="c14xxx")
    session.scalars.side_effect = [[post], [comment]]

    page = await _list(session, after=TimeCursor(_at(6)))

    assert page == UserItemPage([post, comment], None, TimeCursor(_at(5)))


async def test_list_user_items_include_hidden_comments_only(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list(session, include_hidden_comments=True)

    (union,) = _statements(session)
    compiled = sql(union)
    assert (
        "WHERE posts.user_id = %(user_id_1)s::BIGINT"
        " AND posts.deleted_at IS NULL AND posts.removed_at IS NULL UNION ALL"
    ) in compiled
    # includes removed and admin-deleted comments but not ones their author deleted
    assert (
        "WHERE comments.user_id = %(user_id_2)s::BIGINT"
        " AND (comments.deleted_at IS NULL OR comments.admin_deleted) ORDER BY"
    ) in compiled


async def test_list_user_items_include_hidden_posts_only(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list(session, include_hidden_posts=True)

    (union,) = _statements(session)
    compiled = sql(union)
    assert (
        "WHERE posts.user_id = %(user_id_1)s::BIGINT"
        " AND (posts.deleted_at IS NULL OR posts.admin_deleted) UNION ALL"
    ) in compiled
    assert (
        "WHERE comments.user_id = %(user_id_2)s::BIGINT"
        " AND comments.deleted_at IS NULL AND comments.removed_at IS NULL ORDER BY"
    ) in compiled


async def test_list_user_items_empty(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    assert await _list(session) == UserItemPage([], None)
    session.scalars.assert_not_awaited()


VOTED_COMMENTS = (
    "comments.id IN (SELECT comment_votes.comment_id FROM comment_votes "
    "WHERE comment_votes.user_id = 7)"
)
VOTED_POSTS = "posts.id IN (SELECT post_votes.post_id FROM post_votes WHERE post_votes.user_id = 7)"
OWN_COMMENTS = "comments.user_id = 7 AND comments.deleted_at IS NULL"


@pytest.mark.parametrize(
    ("include_content", "comments", "posts"),
    [
        (False, VOTED_COMMENTS, VOTED_POSTS),
        (
            True,
            f"{VOTED_COMMENTS} OR {OWN_COMMENTS}",
            f"{VOTED_POSTS} OR posts.user_id = 7 AND posts.deleted_at IS NULL OR posts.id IN "
            f"(SELECT comments.post_id FROM comments WHERE {OWN_COMMENTS})",
        ),
    ],
    ids=["votes", "votes_and_content"],
)
async def test_lock_deletion_items(
    session: MagicMock, include_content: bool, comments: str, posts: str
) -> None:
    await lock_deletion_items(session, user_id=7, include_content=include_content)

    statements = [sql(c.args[0], literal_binds=True) for c in session.execute.await_args_list]
    assert statements == [
        f"SELECT comments.id FROM comments WHERE {comments} ORDER BY comments.id FOR NO KEY UPDATE",
        f"SELECT posts.id FROM posts WHERE {posts} ORDER BY posts.id FOR NO KEY UPDATE",
    ]
    session.commit.assert_not_awaited()
