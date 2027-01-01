from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, call, create_autospec

import pytest
from sqlalchemy.engine import CursorResult, Result

from endless_moe.data.votes import (
    ClosedVoting,
    VotedCommentPage,
    VotedItemPage,
    VotedPostPage,
    add_vote,
    close_old_items,
    count_votes,
    delete_user_votes,
    delete_vote,
    list_voted_comment_ids,
    list_voted_comments,
    list_voted_items,
    list_voted_post_ids,
    list_voted_posts,
    lock_item,
)
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models import Comment, Post
from tests.unit.builders import make_comment, make_post
from tests.unit.data.statements import executed, params, result_rows, sql

AT = datetime(2026, 12, 30, 12, tzinfo=UTC)
OPEN_AFTER = datetime(2026, 11, 30, 12, tzinfo=UTC)

each_item = pytest.mark.parametrize(
    ("item", "kind"),
    [(make_post(id=3), "post"), (make_comment(id=3), "comment")],
    ids=["post", "comment"],
)


def _statements(session: MagicMock) -> list[Any]:
    """Return the statements of every `execute` and `scalars` call in order."""
    return [c.args[0] for c in session.mock_calls if c[0] in ("execute", "scalars")]


@each_item
async def test_lock_item(session: MagicMock, item: Post | Comment, kind: str) -> None:
    await lock_item(session, item)

    assert [c[0] for c in session.mock_calls] == ["execute", "refresh"]
    assert sql(executed(session), literal_binds=True) == (
        f"SELECT {kind}s.id FROM {kind}s WHERE {kind}s.id = 3 FOR NO KEY UPDATE"
    )
    assert session.refresh.await_args == call(
        item, ["deleted_at", "removed_at", "voting_closed", "vote_count"]
    )


@each_item
async def test_add_vote(session: MagicMock, item: Post | Comment, kind: str) -> None:
    await add_vote(session, item, user_id=7, at=AT)

    statement = executed(session)
    assert sql(statement) == (
        f"INSERT INTO {kind}_votes ({kind}_id, user_id, created_at) "
        f"VALUES (%({kind}_id)s::BIGINT, %(user_id)s::BIGINT, "
        "%(created_at)s::TIMESTAMP WITH TIME ZONE) "
        f"ON CONFLICT ({kind}_id, user_id) DO NOTHING"
    )
    assert params(statement) == {f"{kind}_id": 3, "user_id": 7, "created_at": AT}
    session.commit.assert_not_awaited()


@each_item
async def test_delete_vote(session: MagicMock, item: Post | Comment, kind: str) -> None:
    await delete_vote(session, item, user_id=7)

    assert sql(executed(session), literal_binds=True) == (
        f"DELETE FROM {kind}_votes WHERE {kind}_votes.{kind}_id = 3 AND {kind}_votes.user_id = 7"
    )
    session.commit.assert_not_awaited()


@each_item
async def test_count_votes(session: MagicMock, item: Post | Comment, kind: str) -> None:
    result = create_autospec(Result, instance=True)
    result.scalar_one.return_value = 4
    session.execute.return_value = result

    assert await count_votes(session, item) == 4

    assert sql(executed(session), literal_binds=True) == (
        f"SELECT count(*) AS count_1 FROM {kind}_votes WHERE {kind}_votes.{kind}_id = 3"
    )


async def test_list_voted_post_ids(session: MagicMock) -> None:
    session.scalars.return_value = [3, 5]

    assert await list_voted_post_ids(session, user_id=7, post_ids=[3, 5, 8]) == {3, 5}

    statement = session.scalars.await_args.args[0]
    assert sql(statement) == (
        "SELECT post_votes.post_id FROM post_votes "
        "WHERE post_votes.user_id = %(user_id_1)s::BIGINT "
        "AND post_votes.post_id IN (__[POSTCOMPILE_post_id_1])"
    )
    assert params(statement) == {"user_id_1": 7, "post_id_1": [3, 5, 8]}


async def test_list_voted_comment_ids(session: MagicMock) -> None:
    session.scalars.return_value = [12]

    assert await list_voted_comment_ids(session, user_id=7, comment_ids=[12, 14]) == {12}

    statement = session.scalars.await_args.args[0]
    assert sql(statement) == (
        "SELECT comment_votes.comment_id FROM comment_votes "
        "WHERE comment_votes.user_id = %(user_id_1)s::BIGINT "
        "AND comment_votes.comment_id IN (__[POSTCOMPILE_comment_id_1])"
    )
    assert params(statement) == {"user_id_1": 7, "comment_id_1": [12, 14]}


async def test_list_voted_ids_empty(session: MagicMock) -> None:
    assert await list_voted_post_ids(session, user_id=7, post_ids=[]) == set()
    assert await list_voted_comment_ids(session, user_id=7, comment_ids=[]) == set()

    assert session.mock_calls == []


def _open_sql(kind: str) -> str:
    return (
        f"SELECT {kind}s.id FROM {kind}s WHERE {kind}s.id IN "
        f"(SELECT {kind}_votes.{kind}_id FROM {kind}_votes "
        f"WHERE {kind}_votes.user_id = %(user_id_1)s::BIGINT) "
        f"AND {kind}s.voting_closed IS false "
        f"AND {kind}s.created_at > %(created_at_1)s::TIMESTAMP WITH TIME ZONE"
    )


DELETE_VOTES_SQL = [
    "DELETE FROM comment_votes WHERE comment_votes.user_id = %(user_id_1)s::BIGINT",
    "DELETE FROM post_votes WHERE post_votes.user_id = %(user_id_1)s::BIGINT",
]


async def test_delete_user_votes(session: MagicMock) -> None:
    session.scalars.side_effect = [[12, 14], [3]]

    await delete_user_votes(session, user_id=7, open_after=OPEN_AFTER)

    statements = _statements(session)
    open_comments, open_posts, *deletes, recount_comments, recount_posts = statements
    assert sql(open_comments) == _open_sql("comment")
    assert sql(open_posts) == _open_sql("post")
    assert params(open_comments) == {"user_id_1": 7, "created_at_1": OPEN_AFTER}
    assert params(open_posts) == {"user_id_1": 7, "created_at_1": OPEN_AFTER}
    assert [sql(statement) for statement in deletes] == DELETE_VOTES_SQL
    assert [params(statement) for statement in deletes] == [{"user_id_1": 7}, {"user_id_1": 7}]
    for recount, kind, ids in (
        (recount_comments, "comment", [12, 14]),
        (recount_posts, "post", [3]),
    ):
        compiled = sql(recount)
        assert compiled.startswith(f"UPDATE {kind}s SET ")
        assert (
            f"vote_count=(SELECT count(*) AS count_1 FROM {kind}_votes "
            f"WHERE {kind}_votes.{kind}_id = {kind}s.id)"
        ) in compiled
        assert compiled.endswith(f"WHERE {kind}s.id IN (__[POSTCOMPILE_id_1])")
        assert params(recount)["id_1"] == ids
    session.commit.assert_not_awaited()


async def test_delete_user_votes_all_closed(session: MagicMock) -> None:
    session.scalars.side_effect = [[], []]

    await delete_user_votes(session, user_id=7, open_after=OPEN_AFTER)

    assert [sql(c.args[0]) for c in session.execute.await_args_list] == DELETE_VOTES_SQL


async def test_close_old_items(session: MagicMock) -> None:
    session.execute.side_effect = [
        create_autospec(CursorResult, instance=True, rowcount=rowcount)
        for rowcount in (-1, 3, 30, -1, 2, 10)
    ]

    closed = await close_old_items(session, before=OPEN_AFTER)

    assert closed == ClosedVoting(posts=2, comments=3, votes=40)
    statements = [sql(statement) for statement in _statements(session)]
    assert len(statements) == 6
    for (lock, close, delete_votes), kind in (
        (statements[:3], "comment"),
        (statements[3:], "post"),
    ):
        old = (
            f"WHERE {kind}s.voting_closed IS false "
            f"AND {kind}s.created_at <= %(created_at_1)s::TIMESTAMP WITH TIME ZONE"
        )
        assert lock == f"SELECT {kind}s.id FROM {kind}s {old} ORDER BY {kind}s.id FOR NO KEY UPDATE"
        assert close.startswith(f"UPDATE {kind}s SET ")
        assert "voting_closed=%(voting_closed)s" in close
        assert close.endswith(old)
        assert delete_votes == (
            f"DELETE FROM {kind}_votes WHERE {kind}_votes.{kind}_id IN "
            f"(SELECT {kind}s.id FROM {kind}s WHERE {kind}s.voting_closed)"
        )
    assert "vote_count" not in " ".join(statements)
    for index in (0, 1, 3, 4):
        assert params(_statements(session)[index])["created_at_1"] == OPEN_AFTER
    session.commit.assert_not_awaited()


# the lists of voted items


each_list = pytest.mark.parametrize(
    ("list_page", "page_type", "make_item", "kind"),
    [
        (list_voted_posts, VotedPostPage, make_post, "post"),
        (list_voted_comments, VotedCommentPage, make_comment, "comment"),
    ],
    ids=["posts", "comments"],
)
ListPage = Callable[..., Awaitable[Any]]
MakeItem = Callable[..., Post | Comment]


def _at(minute: int) -> datetime:
    return datetime(2026, 12, 30, 12, minute, tzinfo=UTC)


def _shown_where(kind: str) -> str:
    """Return the condition that every list of voted posts or comments has."""
    return (
        f"WHERE {kind}_votes.user_id = 7 "
        f"AND {kind}s.deleted_at IS NULL AND {kind}s.removed_at IS NULL"
    )


@each_list
async def test_list_voted_first_page(
    session: MagicMock, list_page: ListPage, page_type: Any, make_item: MakeItem, kind: str
) -> None:
    items = [make_item(id=n) for n in (3, 2, 1)]
    session.execute.return_value = result_rows(*[(item, _at(item.id)) for item in items])

    page = await list_page(session, user_id=7, limit=3, after=None, before=None)

    assert page == page_type(items, None)
    compiled = sql(executed(session), literal_binds=True)
    assert f"JOIN {kind}_votes ON {kind}_votes.{kind}_id = {kind}s.id" in compiled
    assert compiled.endswith(
        f"{_shown_where(kind)} "
        f"ORDER BY {kind}_votes.created_at DESC, {kind}_votes.{kind}_id DESC LIMIT 4"
    )
    # the group is loaded for the item's links
    assert "JOIN groups AS groups_1" in compiled


@each_list
async def test_list_voted_extra_row_means_next_page(
    session: MagicMock, list_page: ListPage, page_type: Any, make_item: MakeItem, kind: str
) -> None:
    items = [make_item(id=n) for n in (3, 2, 1)]
    session.execute.return_value = result_rows(*[(item, _at(item.id)) for item in items])

    page = await list_page(session, user_id=7, limit=2, after=None, before=None)

    assert page == page_type(items[:2], TimeCursor(_at(2)))


@each_list
async def test_list_voted_after(
    session: MagicMock, list_page: ListPage, page_type: Any, make_item: MakeItem, kind: str
) -> None:
    item = make_item(id=5)
    session.execute.return_value = result_rows((item, _at(5)))

    page = await list_page(session, user_id=7, limit=25, after=TimeCursor(_at(6)), before=None)

    assert page == page_type([item], None, TimeCursor(_at(5)))
    statement = executed(session)
    assert (
        f"{_shown_where(kind)} AND {kind}_votes.created_at < '2026-12-30 12:06:00+00:00' "
        f"ORDER BY {kind}_votes.created_at DESC"
    ) in sql(statement, literal_binds=True)


@each_list
async def test_list_voted_before(
    session: MagicMock, list_page: ListPage, page_type: Any, make_item: MakeItem, kind: str
) -> None:
    # the query returns the rows nearest the cursor first
    items = [make_item(id=n) for n in (3, 4, 5)]
    session.execute.return_value = result_rows(*[(item, _at(item.id)) for item in items])

    page = await list_page(session, user_id=7, limit=2, after=None, before=TimeCursor(_at(2)))

    assert page == page_type([items[1], items[0]], TimeCursor(_at(3)), TimeCursor(_at(4)))
    assert (
        f"{_shown_where(kind)} AND {kind}_votes.created_at > '2026-12-30 12:02:00+00:00' "
        f"ORDER BY {kind}_votes.created_at ASC, {kind}_votes.{kind}_id ASC LIMIT 3"
    ) in sql(executed(session), literal_binds=True)


@each_list
async def test_list_voted_before_reaches_start(
    session: MagicMock, list_page: ListPage, page_type: Any, make_item: MakeItem, kind: str
) -> None:
    items = [make_item(id=n) for n in (3, 2, 1)]
    rows = [(item, _at(item.id)) for item in items]
    session.execute.side_effect = [result_rows(rows[0]), result_rows(*rows)]

    page = await list_page(session, user_id=7, limit=2, after=None, before=TimeCursor(_at(2)))

    assert page == page_type(items[:2], TimeCursor(_at(2)))
    assert sql(executed(session), literal_binds=True).endswith(
        f"{_shown_where(kind)} "
        f"ORDER BY {kind}_votes.created_at DESC, {kind}_votes.{kind}_id DESC LIMIT 3"
    )


def _union_sql(cursor: str = "", direction: str = "DESC", *, limit: int) -> str:
    """Return the query of `list_voted_items`. `cursor` is its condition on `created_at`."""
    halves = [
        f"SELECT '{kind}' AS kind, {kind}_votes.{kind}_id AS id, {kind}_votes.created_at "
        f"FROM {kind}_votes JOIN {kind}s ON {kind}s.id = {kind}_votes.{kind}_id "
        f"{_shown_where(kind)}" + (f" AND {kind}_votes.created_at {cursor}" if cursor else "")
        for kind in ("post", "comment")
    ]
    return (
        f"{' UNION ALL '.join(halves)} "
        f"ORDER BY created_at {direction}, kind {direction}, id {direction} LIMIT {limit}"
    )


async def test_list_voted_items(session: MagicMock) -> None:
    session.execute.return_value = result_rows(
        ("comment", 12, _at(3)), ("post", 5, _at(2)), ("comment", 11, _at(1))
    )
    post = make_post(id=5)
    comments = [make_comment(id=11), make_comment(id=12)]
    # the database can return these in any order
    session.scalars.side_effect = [[post], comments]

    page = await list_voted_items(session, user_id=7, limit=3, after=None, before=None)

    assert page == VotedItemPage([comments[1], post, comments[0]], None)
    union, loaded_posts, loaded_comments = _statements(session)
    assert sql(union, literal_binds=True) == _union_sql(limit=4)
    post_sql = sql(loaded_posts)
    assert "WHERE posts.id IN (__[POSTCOMPILE_" in post_sql
    assert "JOIN groups AS groups_1" in post_sql
    assert [5] in params(loaded_posts).values()
    comment_sql = sql(loaded_comments)
    assert "WHERE comments.id IN (__[POSTCOMPILE_" in comment_sql
    assert "JOIN posts AS posts_1 ON posts_1.id = comments.post_id" in comment_sql
    assert [12, 11] in params(loaded_comments).values()


async def test_list_voted_items_extra_row_means_next_page(session: MagicMock) -> None:
    session.execute.return_value = result_rows(*[("post", n, _at(n)) for n in (3, 2, 1)])
    posts: list[Post | Comment] = [make_post(id=3), make_post(id=2)]
    session.scalars.return_value = posts

    page = await list_voted_items(session, user_id=7, limit=2, after=None, before=None)

    assert page == VotedItemPage(posts, TimeCursor(_at(2)))
    # only posts are on the page, so comments aren't loaded
    _, loaded = _statements(session)
    assert [3, 2] in params(loaded).values()


async def test_list_voted_items_only_comments(session: MagicMock) -> None:
    session.execute.return_value = result_rows(("comment", 12, AT))
    comment = make_comment(id=12)
    session.scalars.return_value = [comment]

    page = await list_voted_items(session, user_id=7, limit=25, after=None, before=None)

    assert page == VotedItemPage([comment], None)
    _, loaded = _statements(session)
    assert "FROM comments" in sql(loaded)


async def test_list_voted_items_skips_vanished(session: MagicMock) -> None:
    session.execute.return_value = result_rows(("post", 5, AT), ("post", 4, AT))
    post = make_post(id=4)
    # post 5 was deleted between the two queries
    session.scalars.return_value = [post]

    page = await list_voted_items(session, user_id=7, limit=25, after=None, before=None)

    assert page == VotedItemPage([post], None)


async def test_list_voted_items_empty_after(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    page = await list_voted_items(
        session, user_id=7, limit=25, after=TimeCursor(_at(6)), before=None
    )

    assert page == VotedItemPage([], None)
    session.scalars.assert_not_awaited()


async def test_list_voted_items_after(session: MagicMock) -> None:
    session.execute.return_value = result_rows(("post", 5, _at(5)), ("comment", 14, _at(4)))
    post, comment = make_post(id=5), make_comment(id=14)
    session.scalars.side_effect = [[post], [comment]]

    page = await list_voted_items(
        session, user_id=7, limit=25, after=TimeCursor(_at(6)), before=None
    )

    assert page == VotedItemPage([post, comment], None, TimeCursor(_at(5)))
    assert sql(executed(session), literal_binds=True) == _union_sql(
        "< '2026-12-30 12:06:00+00:00'", limit=26
    )


async def test_list_voted_items_before(session: MagicMock) -> None:
    # the query returns the rows nearest the cursor first
    session.execute.return_value = result_rows(
        ("post", 3, _at(3)), ("comment", 14, _at(4)), ("post", 5, _at(5))
    )
    post, comment = make_post(id=3), make_comment(id=14)
    session.scalars.side_effect = [[post], [comment]]

    page = await list_voted_items(
        session, user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == VotedItemPage([comment, post], TimeCursor(_at(3)), TimeCursor(_at(4)))
    assert sql(executed(session), literal_binds=True) == _union_sql(
        "> '2026-12-30 12:02:00+00:00'", "ASC", limit=3
    )


async def test_list_voted_items_before_reaches_start(session: MagicMock) -> None:
    first_page = [("post", n, _at(n)) for n in (3, 2, 1)]
    session.execute.side_effect = [result_rows(first_page[0]), result_rows(*first_page)]
    posts: list[Post | Comment] = [make_post(id=3), make_post(id=2)]
    session.scalars.return_value = posts

    page = await list_voted_items(
        session, user_id=7, limit=2, after=None, before=TimeCursor(_at(2))
    )

    assert page == VotedItemPage(posts, TimeCursor(_at(2)))
    assert sql(executed(session), literal_binds=True) == _union_sql(limit=3)
    # only the first page's items are loaded
    session.scalars.assert_awaited_once()
