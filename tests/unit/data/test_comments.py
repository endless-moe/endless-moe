import re
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.engine import CursorResult, Result

from endless_moe.data import comments
from endless_moe.data.comments import (
    CommentNotFound,
    UserCommentPage,
    add_comment_edit,
    create_comment,
    delete_user_comments,
    get_comment,
    list_comment_edits,
    list_comments,
    list_user_comments,
    purge_comment_edits,
    purge_deleted_comments,
)
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models import Comment, CommentEdit, User
from tests.unit.builders import make_comment, make_post, make_user
from tests.unit.data.statements import executed, params, sql
from tests.unit.mocks import patch_calls


@pytest.fixture
def insert_with_slug(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = patch_calls(monkeypatch, comments, "insert_with_slug").insert_with_slug
    mock.return_value = make_comment(id=12, slug="k3x9qa")
    return mock


def test_comment_not_found_keeps_slug() -> None:
    assert CommentNotFound("k3x9qa").slug == "k3x9qa"


async def test_create_comment_reply(session: MagicMock, insert_with_slug: MagicMock) -> None:
    post = make_post(id=3, slug="abc12")
    user = make_user(id=7, username="MyUser")
    session.get.return_value = user

    comment = await create_comment(
        session, post=post, user_id=7, parent=make_comment(id=11, depth=4), text="Hi", tags=["a"]
    )

    insert_with_slug.assert_awaited_once_with(
        session,
        Comment,
        post_id=3,
        user_id=7,
        parent_id=11,
        depth=5,
        text="Hi",
        tags=["a"],
    )
    assert comment is insert_with_slug.return_value
    assert comment.post is post
    # loaded for rendering the new comment
    session.get.assert_awaited_once_with(User, 7)
    assert comment.user is user


async def test_create_comment_top_level(session: MagicMock, insert_with_slug: MagicMock) -> None:
    post = make_post(id=3, slug="abc12")
    user = make_user(id=7, username="MyUser")
    session.get.return_value = user

    comment = await create_comment(
        session, post=post, user_id=7, parent=None, text="Hi", tags=["a"]
    )

    insert_with_slug.assert_awaited_once_with(
        session,
        Comment,
        post_id=3,
        user_id=7,
        parent_id=None,
        depth=0,
        text="Hi",
        tags=["a"],
    )
    assert comment is insert_with_slug.return_value
    assert comment.post is post
    # loaded for rendering the new comment
    session.get.assert_awaited_once_with(User, 7)
    assert comment.user is user


async def test_get_comment_scopes_to_post(session: MagicMock) -> None:
    found = make_comment(slug="k3x9qa")
    session.scalar.return_value = found

    assert await get_comment(session, make_post(id=3), "K3X9QA") is found
    statement = session.scalar.await_args.args[0]
    compiled = sql(statement)
    assert "comments.post_id = " in compiled
    assert "comments.slug = " in compiled
    assert params(statement) == {"post_id_1": 3, "slug_1": "k3x9qa"}


@pytest.mark.parametrize("slug", ["", "no!", "nul\x00"])
async def test_get_comment_not_a_slug(session: MagicMock, slug: str) -> None:
    assert await get_comment(session, make_post(id=3), slug) is None
    session.scalar.assert_not_awaited()


async def test_list_comments_order_and_load(session: MagicMock) -> None:
    rows = [make_comment(slug="k3x9qa"), make_comment(slug="m4y8rb")]
    session.scalars.return_value = rows

    assert await list_comments(session, make_post(id=3)) == rows
    statement = session.scalars.await_args.args[0]
    compiled = sql(statement)
    assert "WHERE comments.post_id = " in compiled
    assert "ORDER BY comments.created_at, comments.id" in compiled
    assert "JOIN users AS users_1 ON users_1.id = comments.user_id" in compiled
    # the remover is NULL on a comment that isn't removed
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = comments.removed_by_id" in compiled
    assert 3 in params(statement).values()


def _plain_sql(statement: Any) -> str:
    """`statement`'s SQL with each bind parameter written as `?`."""
    return re.sub(r"%\(\w+\)s", "?", sql(statement))


async def _list_user_comments(
    session: MagicMock,
    *,
    limit: int = 25,
    after: TimeCursor | None = None,
    before: TimeCursor | None = None,
    include_hidden: bool = False,
) -> UserCommentPage:
    return await list_user_comments(
        session,
        user_id=7,
        limit=limit,
        after=after,
        before=before,
        include_hidden=include_hidden,
    )


def _at(minute: int) -> datetime:
    return datetime(2026, 12, 20, 12, minute, tzinfo=UTC)


async def test_list_user_comments_before(session: MagicMock) -> None:
    # read backwards from the cursor: nearest first
    rows = [make_comment(slug=f"c{n}xxxx", created_at=_at(n)) for n in (3, 4, 5)]
    session.scalars.return_value = rows

    page = await _list_user_comments(session, limit=2, before=TimeCursor(_at(2)))

    assert page == UserCommentPage([rows[1], rows[0]], TimeCursor(_at(3)), TimeCursor(_at(4)))
    statement = session.scalars.await_args.args[0]
    compiled = _plain_sql(statement)
    assert "comments.created_at > ?::TIMESTAMP WITH TIME ZONE" in compiled
    assert "ORDER BY comments.created_at ASC, comments.id ASC" in compiled
    assert _at(2) in params(statement).values()


async def test_list_user_comments_before_reaches_start(session: MagicMock) -> None:
    first_page = [make_comment(slug=f"c{n}xxxx", created_at=_at(n)) for n in (3, 2, 1)]
    session.scalars.side_effect = [[make_comment(slug="c3xxxx", created_at=_at(3))], first_page]

    page = await _list_user_comments(
        session, limit=2, before=TimeCursor(_at(2)), include_hidden=True
    )

    assert page == UserCommentPage(first_page[:2], TimeCursor(_at(2)))
    rerun = session.scalars.await_args_list[1].args[0]
    compiled = _plain_sql(rerun)
    assert "comments.created_at >" not in compiled
    assert "comments.created_at <" not in compiled
    assert "ORDER BY comments.created_at DESC, comments.id DESC" in compiled
    assert "comments.admin_deleted" in compiled


async def test_list_user_comments_after(session: MagicMock) -> None:
    rows = [make_comment(slug=f"c{n}xxxx", created_at=_at(n)) for n in (5, 4)]
    session.scalars.return_value = rows

    page = await _list_user_comments(session, after=TimeCursor(_at(6)))

    assert page == UserCommentPage(rows, None, TimeCursor(_at(5)))
    statement = session.scalars.await_args.args[0]
    assert "comments.created_at < ?::TIMESTAMP WITH TIME ZONE" in _plain_sql(statement)
    assert _at(6) in params(statement).values()


async def test_list_user_comments_after_empty_page(session: MagicMock) -> None:
    session.scalars.return_value = []

    page = await _list_user_comments(session, after=TimeCursor(_at(6)))

    assert page == UserCommentPage([], None)


async def test_list_user_comments(session: MagicMock) -> None:
    rows = [
        make_comment(slug=f"c{n}xxxx", created_at=datetime(2026, 12, 20, 12, n, tzinfo=UTC))
        for n in range(26)
    ]
    session.scalars.return_value = rows

    page = await _list_user_comments(session)

    assert page == UserCommentPage(rows[:25], TimeCursor(rows[24].created_at))
    statement = session.scalars.await_args.args[0]
    compiled = _plain_sql(statement)
    assert (
        "WHERE comments.user_id = ?::BIGINT"
        " AND comments.deleted_at IS NULL AND comments.removed_at IS NULL"
        " ORDER BY comments.created_at DESC, comments.id DESC"
    ) in compiled
    # author, remover, and the post with its group, author and remover are loaded
    assert "JOIN posts AS posts_1 ON posts_1.id = comments.post_id" in compiled
    assert "JOIN groups AS groups_1 ON groups_1.id = posts_1.group_id" in compiled
    assert "JOIN users AS users_1 ON users_1.id = posts_1.user_id" in compiled
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = posts_1.removed_by_id" in compiled
    assert "JOIN users AS users_3 ON users_3.id = comments.user_id" in compiled
    assert "LEFT OUTER JOIN users AS users_4 ON users_4.id = comments.removed_by_id" in compiled
    bound = params(statement)
    assert 7 in bound.values()
    assert 26 in bound.values()
    assert "<" not in compiled


async def test_list_user_comments_last_page(session: MagicMock) -> None:
    rows = [make_comment(slug="c1xxxx", created_at=datetime(2026, 12, 20, tzinfo=UTC))]
    session.scalars.return_value = rows

    assert await _list_user_comments(session) == UserCommentPage(rows, None)


async def test_list_user_comments_include_hidden(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list_user_comments(session, include_hidden=True)

    # removed and admin-deleted comments are included; comments their author deleted stay out
    assert (
        "WHERE comments.user_id = ?::BIGINT"
        " AND (comments.deleted_at IS NULL OR comments.admin_deleted)"
        " ORDER BY comments.created_at DESC, comments.id DESC"
    ) in _plain_sql(session.scalars.await_args.args[0])


async def test_purge_deleted_comments(session: MagicMock) -> None:
    session.execute.return_value = create_autospec(CursorResult, instance=True, rowcount=2)
    before = datetime(2026, 10, 31, tzinfo=UTC)

    assert await purge_deleted_comments(session, before=before) == 2

    statement = executed(session)
    compiled = sql(statement)
    assert "WHERE comments.deleted_at < %(deleted_at_1)s" in compiled
    assert "AND comments.text IS NOT NULL" in compiled
    bound = params(statement)
    assert bound["deleted_at_1"] == before
    assert bound["text"] is None
    assert bound["text_html"] is None
    assert bound["tags"] == []
    assert bound["removal_reason"] is None


async def test_get_comment_lock(session: MagicMock) -> None:
    await get_comment(session, make_post(id=3), "k3x9qa", lock=True)

    statement = session.scalar.await_args.args[0]
    assert sql(statement).endswith("FOR UPDATE OF comments")
    assert statement.get_execution_options()["populate_existing"] is True
    assert "JOIN" not in sql(statement)


async def test_get_comment_with_users(session: MagicMock) -> None:
    await get_comment(session, make_post(id=3), "k3x9qa", lock=True, with_users=True)

    statement = session.scalar.await_args.args[0]
    compiled = sql(statement)
    assert "JOIN users AS users_1 ON users_1.id = comments.user_id" in compiled
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = comments.removed_by_id" in compiled
    assert compiled.endswith("FOR UPDATE OF comments")


async def test_get_comment_no_lock(session: MagicMock) -> None:
    await get_comment(session, make_post(id=3), "k3x9qa")

    statement = session.scalar.await_args.args[0]
    assert "FOR UPDATE" not in sql(statement)
    assert "populate_existing" not in statement.get_execution_options()


def test_add_comment_edit(session: MagicMock) -> None:
    at = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    tags = ["spoilers"]
    comment = make_comment(id=11, text="old words", tags=tags)

    add_comment_edit(session, comment, at=at)

    (edit,) = session.add.call_args.args
    assert isinstance(edit, CommentEdit)
    assert (edit.comment_id, edit.created_at, edit.text, edit.tags) == (11, at, "old words", tags)
    # a copy: changing the comment's list afterward doesn't change the version
    assert edit.tags is not tags


async def test_list_comment_edits_query(session: MagicMock) -> None:
    session.scalars.return_value = []

    assert await list_comment_edits(session, make_post(id=3)) == {}
    statement = session.scalars.await_args.args[0]
    compiled = sql(statement)
    assert "FROM comment_edits JOIN comments ON comments.id = comment_edits.comment_id" in compiled
    assert "WHERE comments.post_id = " in compiled
    assert compiled.endswith("ORDER BY comment_edits.created_at DESC, comment_edits.id DESC")
    assert 3 in params(statement).values()


async def test_list_comment_edits_groups_by_comment(session: MagicMock) -> None:
    a = CommentEdit(id=3, comment_id=1)
    b = CommentEdit(id=2, comment_id=2)
    c = CommentEdit(id=1, comment_id=1)
    session.scalars.return_value = [a, b, c]

    edits = await list_comment_edits(session, make_post(id=3))

    assert edits == {1: [a, c], 2: [b]}


async def test_purge_comment_edits(session: MagicMock) -> None:
    session.execute.return_value = create_autospec(CursorResult, instance=True, rowcount=4)
    before = datetime(2026, 10, 31, tzinfo=UTC)

    assert await purge_comment_edits(session, before=before) == 4

    statement = executed(session)
    assert sql(statement).startswith(
        "DELETE FROM comment_edits WHERE comment_edits.created_at < %(created_at_1)s"
    )
    assert params(statement) == {"created_at_1": before}


async def test_delete_user_comments_returns_post_ids(session: MagicMock) -> None:
    result = create_autospec(Result, instance=True)
    result.scalars.return_value = [4, 4, 9]
    session.execute.return_value = result
    at = datetime(2026, 10, 29, 12, 0, tzinfo=UTC)

    post_ids = await delete_user_comments(session, user=make_user(id=7, username="MyUser"), at=at)

    assert post_ids == {4, 9}
    statement = executed(session)
    compiled = sql(statement)
    assert compiled.startswith("UPDATE comments SET ")
    assert "deleted_at=%(deleted_at)s" in compiled
    assert "WHERE comments.user_id = " in compiled
    assert "AND comments.deleted_at IS NULL" in compiled
    assert "RETURNING comments.post_id" in compiled
    bound = params(statement)
    assert bound["deleted_at"] == at
    assert 7 in bound.values()
