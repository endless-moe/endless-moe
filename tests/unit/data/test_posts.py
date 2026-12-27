import re
from collections.abc import Collection
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import CursorResult, Result
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe import db
from endless_moe.data import posts
from endless_moe.data.posts import (
    PostNotFound,
    PostPage,
    UserPostPage,
    add_post_edit,
    create_post,
    delete_user_posts,
    get_post,
    list_post_edits,
    list_posts,
    list_user_posts,
    normalize_link,
    normalize_text,
    purge_deleted_posts,
    purge_post_edits,
    refresh_post_activity,
)
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models import Group, Post, PostEdit, User
from endless_moe.models.listing import PostSort

CREATED = datetime(2008, 1, 25, 5, 10, tzinfo=UTC)


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(statement.compile(dialect=dialect))


def _params(statement: Any) -> dict[str, Any]:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    params: dict[str, Any] = statement.compile(dialect=dialect).params
    return params


@pytest.mark.parametrize(
    ("raw", "link"),
    [
        ("", None),
        ("   ", None),
        (" https://example.com/x ", "https://example.com/x"),
        ("http://example.com", "http://example.com"),
        ("example.com/x", "https://example.com/x"),
        ("example.com:8080/x", "https://example.com:8080/x"),
        ("localhost:8000/x", "https://localhost:8000/x"),
        ("example.com/?u=https://other.example", "https://example.com/?u=https://other.example"),
        ("HTTPS://example.com", "HTTPS://example.com"),
        # left for validate_link to refuse
        ("javascript:alert(1)", "https://javascript:alert(1)"),
        ("ftp://example.com", "ftp://example.com"),
    ],
)
def test_normalize_link(raw: str, link: str | None) -> None:
    assert normalize_link(raw) == link


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        ("", None),
        (" \r\n\t ", None),
        ("line one\r\nline two\r\n\r\n", "line one\nline two"),
        ("old\rmac", "old\nmac"),
        ("    indented code\n", "    indented code"),
    ],
)
def test_normalize_text(raw: str, text: str | None) -> None:
    assert normalize_text(raw) == text


async def test_create_post_sets_relations(
    session: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    group = Group(id=1, path="anime")
    inserted = Post(id=3, slug="abc123", title="Title")
    insert_with_slug = create_autospec(db.insert_with_slug, return_value=inserted)
    monkeypatch.setattr(posts, "insert_with_slug", insert_with_slug)

    post = await create_post(
        cast(AsyncSession, session),
        group=group,
        user_id=7,
        title="Title",
        link=None,
        text="Body",
        tags=["a"],
    )

    insert_with_slug.assert_awaited_once_with(
        session, Post, group_id=1, user_id=7, title="Title", link=None, text="Body", tags=["a"]
    )
    assert post is inserted
    assert post.group is group


async def test_get_post_lowercases_slug_and_loads_relations(session: MagicMock) -> None:
    found = Post(slug="abc123")
    session.scalar.return_value = found

    assert await get_post(cast(AsyncSession, session), "ABC123") is found
    assert session.scalar.await_args is not None
    statement = session.scalar.await_args.args[0]
    sql = _sql(statement)
    assert "WHERE posts.slug = " in sql
    assert "abc123" in _params(statement).values()
    assert "JOIN groups AS groups_1 ON groups_1.id = posts.group_id" in sql
    assert "JOIN users AS users_1 ON users_1.id = posts.user_id" in sql
    # the remover is NULL on a post that isn't removed
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = posts.removed_by_id" in sql


@pytest.mark.parametrize("slug", ["", "ab\x00c", "o0"])
async def test_get_post_not_a_slug(session: MagicMock, slug: str) -> None:
    assert await get_post(cast(AsyncSession, session), slug) is None
    session.scalar.assert_not_awaited()


def _cursor_result(row: object | None) -> MagicMock:
    result: MagicMock = create_autospec(Result, instance=True)
    result.one_or_none.return_value = row
    return result


async def _list(
    session: MagicMock,
    *,
    limit: int = 50,
    group_ids: Collection[int] | None = None,
    after: str | None = None,
    before: str | None = None,
    include_removed: bool = False,
    sort: PostSort = PostSort.NEW,
    since: datetime | None = None,
    ignored_by: int | None = None,
) -> PostPage:
    return await list_posts(
        cast(AsyncSession, session),
        limit=limit,
        group_ids=group_ids,
        after=after,
        before=before,
        include_removed=include_removed,
        sort=sort,
        since=since,
        ignored_by=ignored_by,
    )


def _listed(session: MagicMock) -> Any:
    assert session.scalars.await_args is not None
    return session.scalars.await_args.args[0]


async def test_list_posts_first_page(session: MagicMock) -> None:
    rows = [Post(slug="p1"), Post(slug="p2")]
    session.scalars.return_value = rows

    page = await _list(session, limit=2)

    assert page == PostPage(rows, None)
    sql = _sql(_listed(session))
    assert "ORDER BY posts.created_at DESC, posts.id DESC" in sql
    assert "LIMIT" in sql
    assert 3 in _params(_listed(session)).values()  # limit + 1
    assert "WHERE posts.deleted_at IS NULL AND posts.removed_at IS NULL ORDER BY" in sql
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = posts.removed_by_id" in sql
    session.execute.assert_not_awaited()


@pytest.mark.parametrize(
    ("sort", "order"),
    [
        (PostSort.ACTIVITY, "ORDER BY posts.last_activity_at DESC, posts.id DESC"),
        (PostSort.COMMENTS, "ORDER BY posts.comment_count DESC, posts.id DESC"),
        (PostSort.NEW, "ORDER BY posts.created_at DESC, posts.id DESC"),
        (PostSort.OLD, "ORDER BY posts.created_at ASC, posts.id ASC"),
    ],
)
async def test_list_posts_sort_order(session: MagicMock, sort: PostSort, order: str) -> None:
    session.scalars.return_value = []

    await _list(session, sort=sort)

    assert order in _sql(_listed(session))


@pytest.mark.parametrize(
    ("sort", "column", "comparison"),
    [
        (PostSort.ACTIVITY, "posts.last_activity_at", "<"),
        (PostSort.COMMENTS, "posts.comment_count", "<"),
        (PostSort.NEW, "posts.created_at", "<"),
        (PostSort.OLD, "posts.created_at", ">"),
    ],
)
async def test_list_posts_sort_after(
    session: MagicMock, sort: PostSort, column: str, comparison: str
) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    session.scalars.return_value = []

    await _list(session, after="p2", sort=sort)

    assert session.execute.await_args is not None
    cursor_sql = _sql(session.execute.await_args.args[0])
    assert f"SELECT {column} AS value, posts.id" in cursor_sql
    assert f"({column}, posts.id) {comparison} (" in _sql(_listed(session))


async def test_list_posts_since(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session, since=CREATED)
    assert "posts.created_at >= " in _sql(_listed(session))
    assert CREATED in _params(_listed(session)).values()

    await _list(session)
    assert ">=" not in _sql(_listed(session))


async def test_list_posts_excludes_removed(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session)

    assert "posts.removed_at IS NULL" in _sql(_listed(session))


async def test_list_posts_include_removed(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session, include_removed=True)

    sql = _sql(_listed(session))
    assert "removed_at IS NULL" not in sql
    assert "WHERE posts.deleted_at IS NULL ORDER BY" in sql


async def test_list_posts_after_removed_cursor(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    session.scalars.return_value = []

    await _list(session, after="p2")

    # the cursor post is found even when removed, so the next page still starts after it
    assert session.execute.await_args is not None
    assert "removed_at" not in _sql(session.execute.await_args.args[0])
    assert "(posts.created_at, posts.id) < (" in _sql(_listed(session))


async def test_list_posts_excludes_deleted(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    session.scalars.return_value = []

    await _list(session, group_ids=[4], after="p2")

    assert "WHERE posts.deleted_at IS NULL AND" in _sql(_listed(session))
    # the cursor post is found even when deleted
    assert session.execute.await_args is not None
    assert "deleted_at" not in _sql(session.execute.await_args.args[0])


async def test_list_posts_extra_row_means_next_page(session: MagicMock) -> None:
    session.scalars.return_value = [Post(slug="p1"), Post(slug="p2"), Post(slug="p3")]

    page = await _list(session, limit=2)

    assert [p.slug for p in page.posts] == ["p1", "p2"]
    assert page.next_after == "p2"


async def test_list_posts_group_ids(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session, group_ids=[1, 2])

    assert "posts.group_id IN (" in _sql(_listed(session))
    assert [1, 2] in _params(_listed(session)).values()


async def test_list_posts_every_group(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session, group_ids=None)

    assert "posts.group_id IN" not in _sql(_listed(session))


async def test_list_posts_empty_group_ids(session: MagicMock) -> None:
    assert await _list(session, group_ids=set(), after="p2") == PostPage([], None)

    session.scalars.assert_not_awaited()
    session.execute.assert_not_awaited()


async def test_list_posts_ignored_by(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session, ignored_by=7)

    sql = _plain_sql(_listed(session)).replace("\n", "")
    assert (
        "NOT (EXISTS (SELECT * FROM post_ignores"
        " WHERE post_ignores.user_id = ?::BIGINT AND post_ignores.post_id = posts.id))"
    ) in sql
    assert 7 in _params(_listed(session)).values()


async def test_list_posts_without_ignored_by(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session)

    assert "post_ignores" not in _sql(_listed(session))


async def test_list_posts_after_ignored_cursor(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    session.scalars.return_value = []

    await _list(session, after="p2", ignored_by=7)

    # the cursor post is found even when the viewer ignored it
    assert session.execute.await_args is not None
    assert "post_ignores" not in _sql(session.execute.await_args.args[0])
    sql = _sql(_listed(session))
    assert "post_ignores" in sql
    assert "(posts.created_at, posts.id) < (" in sql


def _plain_sql(statement: Any) -> str:
    """`statement`'s SQL with each bind parameter written as `?`."""
    return re.sub(r"%\(\w+\)s", "?", _sql(statement))


async def _list_user_posts(
    session: MagicMock,
    *,
    limit: int = 25,
    after: TimeCursor | None = None,
    before: TimeCursor | None = None,
    include_hidden: bool = False,
) -> UserPostPage:
    return await list_user_posts(
        cast(AsyncSession, session),
        user_id=7,
        limit=limit,
        after=after,
        before=before,
        include_hidden=include_hidden,
    )


async def test_list_user_posts(session: MagicMock) -> None:
    rows = [
        Post(slug=f"p{n}", created_at=datetime(2026, 12, 20, 12, n, tzinfo=UTC)) for n in range(26)
    ]
    session.scalars.return_value = rows

    page = await _list_user_posts(session)

    assert page == UserPostPage(rows[:25], TimeCursor(rows[24].created_at))
    statement = _listed(session)
    sql = _plain_sql(statement)
    assert (
        "WHERE posts.user_id = ?::BIGINT AND posts.deleted_at IS NULL"
        " AND posts.removed_at IS NULL ORDER BY posts.created_at DESC, posts.id DESC"
    ) in sql
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = posts.removed_by_id" in sql
    params = _params(statement)
    assert 7 in params.values()
    assert 26 in params.values()
    assert "<" not in sql


async def test_list_user_posts_last_page(session: MagicMock) -> None:
    rows = [Post(slug="p1", created_at=CREATED)]
    session.scalars.return_value = rows

    assert await _list_user_posts(session) == UserPostPage(rows, None)


async def test_list_user_posts_after(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list_user_posts(session, after=TimeCursor(CREATED))

    statement = _listed(session)
    assert "posts.created_at < ?::TIMESTAMP WITH TIME ZONE" in _plain_sql(statement)
    assert CREATED in _params(statement).values()


def _at(minute: int) -> datetime:
    return datetime(2026, 12, 20, 12, minute, tzinfo=UTC)


async def test_list_user_posts_before(session: MagicMock) -> None:
    # read backwards from the cursor: nearest first
    rows = [Post(slug=f"p{n}", created_at=_at(n)) for n in (3, 4, 5)]
    session.scalars.return_value = rows

    page = await _list_user_posts(session, limit=2, before=TimeCursor(_at(2)))

    assert page == UserPostPage([rows[1], rows[0]], TimeCursor(_at(3)), TimeCursor(_at(4)))
    statement = _listed(session)
    sql = _plain_sql(statement)
    assert "posts.created_at > ?::TIMESTAMP WITH TIME ZONE" in sql
    assert "ORDER BY posts.created_at ASC, posts.id ASC" in sql
    assert _at(2) in _params(statement).values()


async def test_list_user_posts_before_reaches_start(session: MagicMock) -> None:
    first_page = [Post(slug=f"p{n}", created_at=_at(n)) for n in (3, 2, 1)]
    session.scalars.side_effect = [[Post(slug="p3", created_at=_at(3))], first_page]

    page = await _list_user_posts(session, limit=2, before=TimeCursor(_at(2)))

    assert page == UserPostPage(first_page[:2], TimeCursor(_at(2)))
    rerun = session.scalars.await_args_list[1].args[0]
    sql = _plain_sql(rerun)
    assert "posts.created_at >" not in sql
    assert "posts.created_at <" not in sql
    assert "ORDER BY posts.created_at DESC, posts.id DESC" in sql


async def test_list_user_posts_after_sets_prev(session: MagicMock) -> None:
    rows = [Post(slug=f"p{n}", created_at=_at(n)) for n in (5, 4)]
    session.scalars.return_value = rows

    page = await _list_user_posts(session, after=TimeCursor(_at(6)))

    assert page == UserPostPage(rows, None, TimeCursor(_at(5)))


async def test_list_user_posts_include_hidden(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list_user_posts(session, include_hidden=True)

    sql = _plain_sql(_listed(session))
    # admin-deleted posts are included; posts their author deleted stay out
    assert (
        "WHERE posts.user_id = ?::BIGINT"
        " AND (posts.deleted_at IS NULL OR posts.admin_deleted) ORDER BY"
    ) in sql
    assert "removed_at" not in sql.split("WHERE")[1]


async def test_list_posts_after(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    session.scalars.return_value = []

    await _list(session, after="P2")

    assert session.execute.await_args is not None
    cursor_query = session.execute.await_args.args[0]
    assert "p2" in _params(cursor_query).values()
    sql = _sql(_listed(session))
    assert "(posts.created_at, posts.id) < (" in sql
    values = _params(_listed(session)).values()
    assert CREATED in values
    assert 9 in values


async def test_list_posts_unknown_after(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(None)

    with pytest.raises(PostNotFound) as raised:
        await _list(session, after="zzzzz")

    assert raised.value.slug == "zzzzz"
    session.scalars.assert_not_awaited()


@pytest.mark.parametrize("after", ["", "p\x002", "gone"])
async def test_list_posts_after_not_a_slug(session: MagicMock, after: str) -> None:
    with pytest.raises(PostNotFound):
        await _list(session, after=after)

    session.execute.assert_not_awaited()
    session.scalars.assert_not_awaited()


@pytest.mark.parametrize(
    ("sort", "column"),
    [
        (PostSort.ACTIVITY, "posts.last_activity_at"),
        (PostSort.COMMENTS, "posts.comment_count"),
        (PostSort.NEW, "posts.created_at"),
    ],
)
async def test_list_posts_before(session: MagicMock, sort: PostSort, column: str) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    # read backwards from the cursor: nearest first
    session.scalars.return_value = [Post(slug="p3"), Post(slug="p4"), Post(slug="p5")]

    page = await _list(session, limit=2, before="P2", sort=sort)

    assert [p.slug for p in page.posts] == ["p4", "p3"]
    assert page.prev_before == "p4"
    assert page.next_after == "p3"
    assert session.execute.await_args is not None
    assert "p2" in _params(session.execute.await_args.args[0]).values()
    sql = _sql(_listed(session))
    assert f"({column}, posts.id) > (" in sql
    assert f"ORDER BY {column} ASC, posts.id ASC" in sql


async def test_list_posts_before_old_sort(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    # newer neighbours, nearest first
    session.scalars.return_value = [Post(slug="p5"), Post(slug="p4"), Post(slug="p3")]

    page = await _list(session, limit=2, before="p6", sort=PostSort.OLD)

    # shown oldest first, as the OLD sort displays
    assert [p.slug for p in page.posts] == ["p4", "p5"]
    assert page.prev_before == "p4"
    assert page.next_after == "p5"
    sql = _sql(_listed(session))
    assert "(posts.created_at, posts.id) < (" in sql
    assert "ORDER BY posts.created_at DESC, posts.id DESC" in sql


async def test_list_posts_before_reaches_start(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    first_page = [Post(slug="p1"), Post(slug="p2"), Post(slug="p3")]
    session.scalars.side_effect = [[Post(slug="p1")], first_page]

    page = await _list(session, limit=2, group_ids=[4, 6], before="p2", since=CREATED)

    assert page == PostPage(first_page[:2], "p2")
    rerun = session.scalars.await_args_list[1].args[0]
    sql = _sql(rerun)
    assert "(posts.created_at, posts.id)" not in sql
    assert "ORDER BY posts.created_at DESC, posts.id DESC" in sql
    # the rerun keeps the listing's filters
    assert "posts.group_id IN (" in sql
    assert [4, 6] in _params(rerun).values()
    assert "posts.created_at >= " in sql
    session.execute.assert_awaited_once()


async def test_list_posts_before_reaches_start_keeps_ignored_by(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    session.scalars.side_effect = [[Post(slug="p1")], [Post(slug="p1")]]

    await _list(session, limit=2, before="p2", ignored_by=7)

    rerun = session.scalars.await_args_list[1].args[0]
    sql = _sql(rerun)
    assert "(posts.created_at, posts.id)" not in sql
    assert "NOT (EXISTS (SELECT * FROM post_ignores" in sql.replace("\n", "")
    assert 7 in _params(rerun).values()


async def test_list_posts_after_sets_prev(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    session.scalars.return_value = [Post(slug="p3"), Post(slug="p4")]

    page = await _list(session, limit=2, after="p2")

    assert page.prev_before == "p3"
    assert page.next_after is None


async def test_list_posts_after_empty_page(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    session.scalars.return_value = []

    assert await _list(session, after="p2") == PostPage([], None)


async def test_list_posts_first_page_without_prev(session: MagicMock) -> None:
    session.scalars.return_value = [Post(slug="p1")]

    assert (await _list(session)).prev_before is None


async def test_list_posts_before_unknown(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(None)

    with pytest.raises(PostNotFound) as raised:
        await _list(session, before="zzzzz")

    assert raised.value.slug == "zzzzz"
    session.scalars.assert_not_awaited()


async def test_delete_user_posts(session: MagicMock) -> None:
    at = datetime(2026, 10, 29, 12, 0, tzinfo=UTC)

    await delete_user_posts(cast(AsyncSession, session), user=User(id=7, username="MyUser"), at=at)

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    sql = _sql(statement)
    assert sql.startswith("UPDATE posts SET ")
    assert "deleted_at=%(deleted_at)s" in sql
    assert "WHERE posts.user_id = " in sql
    assert "AND posts.deleted_at IS NULL" in sql
    params = _params(statement)
    assert params["deleted_at"] == at
    assert 7 in params.values()


async def test_purge_deleted_posts(session: MagicMock) -> None:
    result = create_autospec(CursorResult, instance=True)
    result.rowcount = 2
    session.execute.return_value = result
    before = datetime(2026, 10, 31, tzinfo=UTC)

    assert await purge_deleted_posts(cast(AsyncSession, session), before=before) == 2

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    sql = _sql(statement)
    assert "WHERE posts.deleted_at < %(deleted_at_1)s" in sql
    assert "AND posts.title IS NOT NULL" in sql
    params = _params(statement)
    assert params["deleted_at_1"] == before
    assert params["title"] is None
    assert params["link"] is None
    assert params["text"] is None
    assert params["text_html"] is None
    assert params["excerpt"] is None
    assert params["tags"] == []
    assert params["removal_reason"] is None


async def test_get_post_lock(session: MagicMock) -> None:
    found = Post(slug="abc123")
    session.scalar.return_value = found

    assert await get_post(cast(AsyncSession, session), "ABC123", lock=True) is found

    # the row is locked without joins, then read with them
    assert [call[0] for call in session.mock_calls] == ["execute", "scalar"]
    assert session.execute.await_args is not None
    lock = session.execute.await_args.args[0]
    assert "JOIN" not in _sql(lock)
    assert "WHERE posts.slug = " in _sql(lock)
    assert "abc123" in _params(lock).values()
    assert _sql(lock).endswith("FOR UPDATE")
    assert session.scalar.await_args is not None
    statement = session.scalar.await_args.args[0]
    assert statement.get_execution_options()["populate_existing"] is True
    sql = _sql(statement)
    assert "FOR UPDATE" not in sql
    assert "JOIN groups AS groups_1 ON groups_1.id = posts.group_id" in sql
    assert "JOIN users AS users_1 ON users_1.id = posts.user_id" in sql
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = posts.removed_by_id" in sql


async def test_get_post_no_lock(session: MagicMock) -> None:
    await get_post(cast(AsyncSession, session), "abc123")

    session.execute.assert_not_awaited()
    assert session.scalar.await_args is not None
    statement = session.scalar.await_args.args[0]
    assert "FOR UPDATE" not in _sql(statement)
    assert "populate_existing" not in statement.get_execution_options()


def test_add_post_edit(session: MagicMock) -> None:
    at = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    tags = ["spoilers"]
    post = Post(id=3, text="old words", tags=tags)

    add_post_edit(cast(AsyncSession, session), post, at=at)

    (edit,) = session.add.call_args.args
    assert isinstance(edit, PostEdit)
    assert (edit.post_id, edit.created_at, edit.text, edit.tags) == (3, at, "old words", tags)
    # a copy: changing the post's list afterward doesn't change the version
    assert edit.tags is not tags


async def test_list_post_edits_order(session: MagicMock) -> None:
    rows = [PostEdit(id=2), PostEdit(id=1)]
    session.scalars.return_value = rows

    assert await list_post_edits(cast(AsyncSession, session), Post(id=3)) == rows
    assert session.scalars.await_args is not None
    statement = session.scalars.await_args.args[0]
    sql = _sql(statement)
    assert "WHERE post_edits.post_id = " in sql
    assert sql.endswith("ORDER BY post_edits.created_at DESC, post_edits.id DESC")
    assert 3 in _params(statement).values()


async def test_purge_post_edits(session: MagicMock) -> None:
    result = create_autospec(CursorResult, instance=True)
    result.rowcount = 4
    session.execute.return_value = result
    before = datetime(2026, 10, 31, tzinfo=UTC)

    assert await purge_post_edits(cast(AsyncSession, session), before=before) == 4

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    assert _sql(statement).startswith(
        "DELETE FROM post_edits WHERE post_edits.created_at < %(created_at_1)s"
    )
    assert _params(statement) == {"created_at_1": before}


async def test_refresh_post_activity_locks_then_updates(session: MagicMock) -> None:
    await refresh_post_activity(cast(AsyncSession, session), {9, 4})

    lock, update_ = (c.args[0] for c in session.execute.await_args_list)
    lock_sql = _sql(lock)
    assert "FOR NO KEY UPDATE" in lock_sql
    assert "ORDER BY posts.id" in lock_sql
    assert "posts.id IN" in lock_sql
    assert _sql(update_).startswith("UPDATE posts SET")


async def test_refresh_post_activity_predicates(session: MagicMock) -> None:
    await refresh_post_activity(cast(AsyncSession, session), {4})

    statement = session.execute.await_args_list[1].args[0]
    sql = _sql(statement)
    assert "comments.deleted_at IS NULL" in sql
    assert "comments.removed_at IS NULL" in sql
    assert "comments.depth <" in sql
    assert 5 in _params(statement).values()
    assert "greatest(" in sql
    assert "coalesce(" in sql
    assert "count(" in sql
    assert "parent_id" not in sql


async def test_refresh_post_activity_empty(session: MagicMock) -> None:
    await refresh_post_activity(cast(AsyncSession, session), set())

    session.execute.assert_not_awaited()
