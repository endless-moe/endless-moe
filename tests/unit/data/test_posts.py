import re
from collections.abc import Collection
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.engine import CursorResult, Result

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
    list_subtags_in_use,
    list_user_posts,
    normalize_link,
    normalize_text,
    purge_deleted_posts,
    purge_post_edits,
    refresh_post_activity,
)
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models import Group, Post, PostEdit
from endless_moe.models.listing import FilterKind, ListingFilter, PostSort
from tests.unit.builders import make_post, make_user
from tests.unit.data.statements import executed, params, sql
from tests.unit.mocks import patch_calls

CREATED = datetime(2008, 1, 25, 5, 10, tzinfo=UTC)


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
        # validate_link refuses these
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
    inserted = make_post(id=3, slug="abc123", title="Title")
    insert_with_slug = patch_calls(monkeypatch, posts, "insert_with_slug").insert_with_slug
    insert_with_slug.return_value = inserted

    post = await create_post(
        session,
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
    found = make_post(slug="abc123")
    session.scalar.return_value = found

    assert await get_post(session, "ABC123") is found
    statement = session.scalar.await_args.args[0]
    compiled = sql(statement)
    assert "WHERE posts.slug = " in compiled
    assert "abc123" in params(statement).values()
    assert "JOIN groups AS groups_1 ON groups_1.id = posts.group_id" in compiled
    assert "JOIN users AS users_1 ON users_1.id = posts.user_id" in compiled
    # the remover is NULL if the post isn't removed
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = posts.removed_by_id" in compiled


@pytest.mark.parametrize("slug", ["", "ab\x00c", "o0"])
async def test_get_post_not_a_slug(session: MagicMock, slug: str) -> None:
    assert await get_post(session, slug) is None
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
    listing_ignores_of: int | None = None,
    listing_filter: ListingFilter | None = None,
) -> PostPage:
    return await list_posts(
        session,
        limit=limit,
        group_ids=group_ids,
        after=after,
        before=before,
        include_removed=include_removed,
        sort=sort,
        since=since,
        ignored_by=ignored_by,
        listing_ignores_of=listing_ignores_of,
        listing_filter=listing_filter,
    )


async def test_list_posts_first_page(session: MagicMock) -> None:
    rows = [make_post(slug="p1"), make_post(slug="p2")]
    session.scalars.return_value = rows

    page = await _list(session, limit=2)

    assert page == PostPage(rows, None)
    compiled = sql(session.scalars.await_args.args[0])
    assert "ORDER BY posts.created_at DESC, posts.id DESC" in compiled
    assert "LIMIT" in compiled
    assert 3 in params(session.scalars.await_args.args[0]).values()  # limit + 1
    assert "WHERE posts.deleted_at IS NULL AND posts.removed_at IS NULL ORDER BY" in compiled
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = posts.removed_by_id" in compiled
    session.execute.assert_not_awaited()


@pytest.mark.parametrize(
    ("sort", "order"),
    [
        (PostSort.ACTIVITY, "ORDER BY posts.last_activity_at DESC, posts.id DESC"),
        (PostSort.COMMENTS, "ORDER BY posts.comment_count DESC, posts.id DESC"),
        (PostSort.NEW, "ORDER BY posts.created_at DESC, posts.id DESC"),
        (PostSort.OLD, "ORDER BY posts.created_at ASC, posts.id ASC"),
        (PostSort.VOTES, "ORDER BY posts.vote_count DESC, posts.id DESC"),
    ],
)
async def test_list_posts_sort_order(session: MagicMock, sort: PostSort, order: str) -> None:
    session.scalars.return_value = []

    await _list(session, sort=sort)

    assert order in sql(session.scalars.await_args.args[0])


@pytest.mark.parametrize(
    ("sort", "column", "comparison"),
    [
        (PostSort.ACTIVITY, "posts.last_activity_at", "<"),
        (PostSort.COMMENTS, "posts.comment_count", "<"),
        (PostSort.NEW, "posts.created_at", "<"),
        (PostSort.OLD, "posts.created_at", ">"),
        (PostSort.VOTES, "posts.vote_count", "<"),
    ],
)
async def test_list_posts_sort_after(
    session: MagicMock, sort: PostSort, column: str, comparison: str
) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    session.scalars.return_value = []

    await _list(session, after="p2", sort=sort)

    cursor_sql = sql(executed(session))
    assert f"SELECT {column} AS value, posts.id" in cursor_sql
    assert f"({column}, posts.id) {comparison} (" in sql(session.scalars.await_args.args[0])


async def test_list_posts_since(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session, since=CREATED)

    statement = session.scalars.await_args.args[0]
    assert "posts.created_at >= " in sql(statement)
    assert CREATED in params(statement).values()


async def test_list_posts_without_since(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session)

    assert ">=" not in sql(session.scalars.await_args.args[0])


async def test_list_posts_excludes_removed(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session)

    assert "posts.removed_at IS NULL" in sql(session.scalars.await_args.args[0])


async def test_list_posts_include_removed(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session, include_removed=True)

    compiled = sql(session.scalars.await_args.args[0])
    assert "removed_at IS NULL" not in compiled
    assert "WHERE posts.deleted_at IS NULL ORDER BY" in compiled


async def test_list_posts_after_removed_cursor(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    session.scalars.return_value = []

    await _list(session, after="p2")

    # the cursor post may have been removed since the last page
    assert "removed_at" not in sql(executed(session))
    assert "(posts.created_at, posts.id) < (" in sql(session.scalars.await_args.args[0])


async def test_list_posts_excludes_deleted(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    session.scalars.return_value = []

    await _list(session, group_ids=[4], after="p2")

    assert "WHERE posts.deleted_at IS NULL AND" in sql(session.scalars.await_args.args[0])
    # the cursor post may have been deleted since the last page
    assert "deleted_at" not in sql(executed(session))


async def test_list_posts_extra_row_means_next_page(session: MagicMock) -> None:
    session.scalars.return_value = [
        make_post(slug="p1"),
        make_post(slug="p2"),
        make_post(slug="p3"),
    ]

    page = await _list(session, limit=2)

    assert [p.slug for p in page.posts] == ["p1", "p2"]
    assert page.next_after == "p2"


async def test_list_posts_group_ids(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session, group_ids=[1, 2])

    assert "posts.group_id IN (" in sql(session.scalars.await_args.args[0])
    assert [1, 2] in params(session.scalars.await_args.args[0]).values()


async def test_list_posts_every_group(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session, group_ids=None)

    assert "posts.group_id IN" not in sql(session.scalars.await_args.args[0])


async def test_list_posts_empty_group_ids(session: MagicMock) -> None:
    assert await _list(session, group_ids=set(), after="p2") == PostPage([], None)

    session.scalars.assert_not_awaited()
    session.execute.assert_not_awaited()


async def test_list_posts_ignored_by(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session, ignored_by=7)

    compiled = _plain_sql(session.scalars.await_args.args[0])
    assert (
        "NOT (EXISTS (SELECT * FROM post_ignores"
        " WHERE post_ignores.user_id = ?::BIGINT AND post_ignores.post_id = posts.id))"
    ) in compiled
    assert 7 in params(session.scalars.await_args.args[0]).values()


async def test_list_posts_without_ignores(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session)

    compiled = sql(session.scalars.await_args.args[0])
    assert "post_ignores" not in compiled
    assert "listing_ignores" not in compiled


@pytest.mark.parametrize(
    ("viewed", "skipped_tags", "skipped_domains"),
    [
        (None, "", ""),
        (
            ListingFilter(FilterKind.TAG, "ask.survey"),
            " AND NOT (tag_path('ask.survey') <@ tag_path(listing_ignores.value))",
            "",
        ),
        (
            ListingFilter(FilterKind.DOMAIN, "example.com"),
            "",
            " AND NOT (domain_path('example.com') <@ domain_path(listing_ignores.value))",
        ),
    ],
)
async def test_list_posts_listing_ignores(
    session: MagicMock, viewed: ListingFilter | None, skipped_tags: str, skipped_domains: str
) -> None:
    session.scalars.return_value = []

    await _list(session, listing_ignores_of=7, listing_filter=viewed)

    assert (
        " AND (posts.user_id = 7"
        " OR NOT (tag_paths(posts.tags) <@ ANY (array((SELECT tag_path(listing_ignores.value)"
        " AS tag_path_1 FROM listing_ignores WHERE listing_ignores.user_id = 7"
        f" AND listing_ignores.kind = 'tag'{skipped_tags}))))"
        " AND (posts.link IS NULL"
        " OR NOT (domain_path(link_host(posts.link)) <@ ANY (array(("
        "SELECT domain_path(listing_ignores.value) AS domain_path_1 FROM listing_ignores"
        " WHERE listing_ignores.user_id = 7"
        f" AND listing_ignores.kind = 'domain'{skipped_domains}))))))"
    ) in sql(session.scalars.await_args.args[0], literal_binds=True)


async def test_list_posts_after_ignored_cursor(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    session.scalars.return_value = []

    await _list(session, after="p2", ignored_by=7)

    # the viewer may have ignored the cursor post since the last page
    assert "post_ignores" not in sql(executed(session))
    compiled = sql(session.scalars.await_args.args[0])
    assert "post_ignores" in compiled
    assert "(posts.created_at, posts.id) < (" in compiled


@pytest.mark.parametrize(
    ("listing_filter", "condition"),
    [
        (ListingFilter(FilterKind.TAG, "ask.survey"), "tag_paths(posts.tags) <@ tag_path("),
        (
            ListingFilter(FilterKind.DOMAIN, "example.com"),
            "domain_path(link_host(posts.link)) <@ domain_path(",
        ),
    ],
)
async def test_list_posts_filter(
    session: MagicMock, listing_filter: ListingFilter, condition: str
) -> None:
    session.scalars.return_value = []

    await _list(session, listing_filter=listing_filter)

    statement = session.scalars.await_args.args[0]
    assert condition in sql(statement)
    assert listing_filter.value in params(statement).values()


def _plain_sql(statement: Any) -> str:
    """Return the SQL of `statement` with each placeholder written as `?`."""
    return re.sub(r"%\(\w+\)s", "?", sql(statement))


async def _list_user_posts(
    session: MagicMock,
    *,
    limit: int = 25,
    after: TimeCursor | None = None,
    before: TimeCursor | None = None,
    include_hidden: bool = False,
) -> UserPostPage:
    return await list_user_posts(
        session,
        user_id=7,
        limit=limit,
        after=after,
        before=before,
        include_hidden=include_hidden,
    )


async def test_list_user_posts(session: MagicMock) -> None:
    rows = [
        make_post(slug=f"p{n}", created_at=datetime(2026, 12, 20, 12, n, tzinfo=UTC))
        for n in range(26)
    ]
    session.scalars.return_value = rows

    page = await _list_user_posts(session)

    assert page == UserPostPage(rows[:25], TimeCursor(rows[24].created_at))
    statement = session.scalars.await_args.args[0]
    compiled = _plain_sql(statement)
    assert (
        "WHERE posts.user_id = ?::BIGINT AND posts.deleted_at IS NULL"
        " AND posts.removed_at IS NULL ORDER BY posts.created_at DESC, posts.id DESC"
    ) in compiled
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = posts.removed_by_id" in compiled
    bound = params(statement)
    assert 7 in bound.values()
    assert 26 in bound.values()
    assert "<" not in compiled


async def test_list_user_posts_last_page(session: MagicMock) -> None:
    rows = [make_post(slug="p1", created_at=CREATED)]
    session.scalars.return_value = rows

    assert await _list_user_posts(session) == UserPostPage(rows, None)


async def test_list_user_posts_after(session: MagicMock) -> None:
    session.scalars.return_value = []

    assert await _list_user_posts(session, after=TimeCursor(CREATED)) == UserPostPage([], None)

    statement = session.scalars.await_args.args[0]
    assert "posts.created_at < ?::TIMESTAMP WITH TIME ZONE" in _plain_sql(statement)
    assert CREATED in params(statement).values()


def _at(minute: int) -> datetime:
    return datetime(2026, 12, 20, 12, minute, tzinfo=UTC)


async def test_list_user_posts_before(session: MagicMock) -> None:
    # the query returns the rows nearest the cursor first
    rows = [make_post(slug=f"p{n}", created_at=_at(n)) for n in (3, 4, 5)]
    session.scalars.return_value = rows

    page = await _list_user_posts(session, limit=2, before=TimeCursor(_at(2)))

    assert page == UserPostPage([rows[1], rows[0]], TimeCursor(_at(3)), TimeCursor(_at(4)))
    statement = session.scalars.await_args.args[0]
    compiled = _plain_sql(statement)
    assert "posts.created_at > ?::TIMESTAMP WITH TIME ZONE" in compiled
    assert "ORDER BY posts.created_at ASC, posts.id ASC" in compiled
    assert _at(2) in params(statement).values()


async def test_list_user_posts_before_reaches_start(session: MagicMock) -> None:
    first_page = [make_post(slug=f"p{n}", created_at=_at(n)) for n in (3, 2, 1)]
    session.scalars.side_effect = [[make_post(slug="p3", created_at=_at(3))], first_page]

    page = await _list_user_posts(session, limit=2, before=TimeCursor(_at(2)))

    assert page == UserPostPage(first_page[:2], TimeCursor(_at(2)))
    rerun = session.scalars.await_args_list[1].args[0]
    compiled = _plain_sql(rerun)
    assert "posts.created_at >" not in compiled
    assert "posts.created_at <" not in compiled
    assert "ORDER BY posts.created_at DESC, posts.id DESC" in compiled


async def test_list_user_posts_after_sets_prev(session: MagicMock) -> None:
    rows = [make_post(slug=f"p{n}", created_at=_at(n)) for n in (5, 4)]
    session.scalars.return_value = rows

    page = await _list_user_posts(session, after=TimeCursor(_at(6)))

    assert page == UserPostPage(rows, None, TimeCursor(_at(5)))


async def test_list_user_posts_include_hidden(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list_user_posts(session, include_hidden=True)

    compiled = _plain_sql(session.scalars.await_args.args[0])
    # includes removed and admin-deleted posts but not ones their author deleted
    assert (
        "WHERE posts.user_id = ?::BIGINT"
        " AND (posts.deleted_at IS NULL OR posts.admin_deleted) ORDER BY"
    ) in compiled
    assert "removed_at" not in compiled.split("WHERE")[1]


async def test_list_posts_after(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    session.scalars.return_value = []

    assert await _list(session, after="P2") == PostPage([], None)

    cursor_query = executed(session)
    assert "p2" in params(cursor_query).values()
    compiled = sql(session.scalars.await_args.args[0])
    assert "(posts.created_at, posts.id) < (" in compiled
    values = params(session.scalars.await_args.args[0]).values()
    assert CREATED in values
    assert 9 in values


@pytest.mark.parametrize(("after", "before"), [("zzzzz", None), (None, "zzzzz")])
async def test_list_posts_unknown_cursor(
    session: MagicMock, after: str | None, before: str | None
) -> None:
    session.execute.return_value = _cursor_result(None)

    with pytest.raises(PostNotFound) as raised:
        await _list(session, after=after, before=before)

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
        (PostSort.VOTES, "posts.vote_count"),
    ],
)
async def test_list_posts_before(session: MagicMock, sort: PostSort, column: str) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    # the query returns the rows nearest the cursor first
    session.scalars.return_value = [
        make_post(slug="p3"),
        make_post(slug="p4"),
        make_post(slug="p5"),
    ]

    page = await _list(session, limit=2, before="P2", sort=sort)

    assert [p.slug for p in page.posts] == ["p4", "p3"]
    assert page.prev_before == "p4"
    assert page.next_after == "p3"
    assert "p2" in params(executed(session)).values()
    compiled = sql(session.scalars.await_args.args[0])
    assert f"({column}, posts.id) > (" in compiled
    assert f"ORDER BY {column} ASC, posts.id ASC" in compiled


async def test_list_posts_before_old_sort(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    # the query returns the rows nearest the cursor first
    session.scalars.return_value = [
        make_post(slug="p5"),
        make_post(slug="p4"),
        make_post(slug="p3"),
    ]

    page = await _list(session, limit=2, before="p6", sort=PostSort.OLD)

    assert [p.slug for p in page.posts] == ["p4", "p5"]
    assert page.prev_before == "p4"
    assert page.next_after == "p5"
    compiled = sql(session.scalars.await_args.args[0])
    assert "(posts.created_at, posts.id) < (" in compiled
    assert "ORDER BY posts.created_at DESC, posts.id DESC" in compiled


async def test_list_posts_before_reaches_start(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    first_page = [make_post(slug="p1"), make_post(slug="p2"), make_post(slug="p3")]
    session.scalars.side_effect = [[make_post(slug="p1")], first_page]

    page = await _list(session, limit=2, group_ids=[4, 6], before="p2", since=CREATED)

    assert page == PostPage(first_page[:2], "p2")
    rerun = session.scalars.await_args_list[1].args[0]
    compiled = sql(rerun)
    assert "(posts.created_at, posts.id)" not in compiled
    assert "ORDER BY posts.created_at DESC, posts.id DESC" in compiled
    # the second query has to have the same filters
    assert "posts.group_id IN (" in compiled
    assert [4, 6] in params(rerun).values()
    assert "posts.created_at >= " in compiled
    session.execute.assert_awaited_once()


async def test_list_posts_before_reaches_start_keeps_conditions(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    session.scalars.side_effect = [[make_post(slug="p1")], [make_post(slug="p1")]]

    await _list(
        session,
        limit=2,
        before="p2",
        ignored_by=7,
        listing_ignores_of=7,
        listing_filter=ListingFilter(FilterKind.TAG, "ask.survey"),
    )

    rerun = session.scalars.await_args_list[1].args[0]
    compiled = sql(rerun)
    assert "(posts.created_at, posts.id)" not in compiled
    assert "NOT (EXISTS (SELECT * FROM post_ignores" in compiled
    assert 7 in params(rerun).values()
    assert "tag_paths(posts.tags) <@ ANY (array((SELECT" in compiled
    assert "tag_paths(posts.tags) <@ tag_path(" in compiled
    assert "ask.survey" in params(rerun).values()


async def test_list_posts_after_sets_prev(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(value=CREATED, id=9))
    session.scalars.return_value = [make_post(slug="p3"), make_post(slug="p4")]

    page = await _list(session, limit=2, after="p2")

    assert page.prev_before == "p3"
    assert page.next_after is None


async def test_delete_user_posts(session: MagicMock) -> None:
    at = datetime(2026, 10, 29, 12, 0, tzinfo=UTC)

    await delete_user_posts(session, user=make_user(id=7, username="MyUser"), at=at)

    statement = executed(session)
    compiled = sql(statement)
    assert compiled.startswith("UPDATE posts SET ")
    assert "deleted_at=%(deleted_at)s" in compiled
    assert "WHERE posts.user_id = " in compiled
    assert "AND posts.deleted_at IS NULL" in compiled
    bound = params(statement)
    assert bound["deleted_at"] == at
    assert 7 in bound.values()


async def test_purge_deleted_posts(session: MagicMock) -> None:
    session.execute.return_value = create_autospec(CursorResult, instance=True, rowcount=2)
    before = datetime(2026, 10, 31, tzinfo=UTC)

    assert await purge_deleted_posts(session, before=before) == 2

    statement = executed(session)
    compiled = sql(statement)
    assert "WHERE posts.deleted_at < %(deleted_at_1)s" in compiled
    assert "AND posts.title IS NOT NULL" in compiled
    bound = params(statement)
    assert bound["deleted_at_1"] == before
    assert bound["title"] is None
    assert bound["link"] is None
    assert bound["text"] is None
    assert bound["text_html"] is None
    assert bound["excerpt"] is None
    assert bound["tags"] == []
    assert bound["removal_reason"] is None


async def test_get_post_lock(session: MagicMock) -> None:
    found = make_post(slug="abc123")
    session.scalar.return_value = found

    assert await get_post(session, "ABC123", lock=True) is found

    # the lock is a separate query because one with joins could wait for the lock and then miss a
    # post that was moved in the meantime
    assert [call[0] for call in session.mock_calls] == ["execute", "scalar"]
    lock = executed(session)
    assert "JOIN" not in sql(lock)
    assert "WHERE posts.slug = " in sql(lock)
    assert "abc123" in params(lock).values()
    assert sql(lock).endswith("FOR UPDATE")
    statement = session.scalar.await_args.args[0]
    assert statement.get_execution_options()["populate_existing"] is True
    compiled = sql(statement)
    assert "FOR UPDATE" not in compiled
    assert "JOIN groups AS groups_1 ON groups_1.id = posts.group_id" in compiled
    assert "JOIN users AS users_1 ON users_1.id = posts.user_id" in compiled
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = posts.removed_by_id" in compiled


async def test_get_post_no_lock(session: MagicMock) -> None:
    await get_post(session, "abc123")

    session.execute.assert_not_awaited()
    statement = session.scalar.await_args.args[0]
    assert "FOR UPDATE" not in sql(statement)
    assert "populate_existing" not in statement.get_execution_options()


def test_add_post_edit(session: MagicMock) -> None:
    at = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    tags = ["spoilers"]
    post = make_post(id=3, text="old words", tags=tags)

    add_post_edit(session, post, at=at)

    (edit,) = session.add.call_args.args
    assert isinstance(edit, PostEdit)
    assert (edit.post_id, edit.created_at, edit.text, edit.tags) == (3, at, "old words", tags)
    # a copy, so later changes to the post's tags don't change the saved version
    assert edit.tags is not tags


async def test_list_post_edits_order(session: MagicMock) -> None:
    rows = [PostEdit(id=2), PostEdit(id=1)]
    session.scalars.return_value = rows

    assert await list_post_edits(session, make_post(id=3)) == rows
    statement = session.scalars.await_args.args[0]
    compiled = sql(statement)
    assert "WHERE post_edits.post_id = " in compiled
    assert compiled.endswith("ORDER BY post_edits.created_at DESC, post_edits.id DESC")
    assert 3 in params(statement).values()


async def test_purge_post_edits(session: MagicMock) -> None:
    session.execute.return_value = create_autospec(CursorResult, instance=True, rowcount=4)
    before = datetime(2026, 10, 31, tzinfo=UTC)

    assert await purge_post_edits(session, before=before) == 4

    statement = executed(session)
    assert sql(statement).startswith(
        "DELETE FROM post_edits WHERE post_edits.created_at < %(created_at_1)s"
    )
    assert params(statement) == {"created_at_1": before}


async def test_list_subtags_in_use(session: MagicMock) -> None:
    session.scalars.return_value = ["series.100% a", "series.series.b"]

    subtags = await list_subtags_in_use(
        session,
        parent="series",
        text="100%_a",
        exclude=["series.old_x"],
        max_length=193,
        limit=8,
    )

    assert subtags == ["100% a", "series.b"]
    statement = session.scalars.await_args.args[0]
    compiled = _plain_sql(statement)
    assert (
        "FROM (SELECT unnest(posts.tags) AS tag FROM posts"
        " WHERE posts.deleted_at IS NULL AND posts.removed_at IS NULL) AS used"
        " WHERE (used.tag LIKE"
    ) in compiled
    assert "AND length(substr(used.tag, " in compiled
    assert "AND NOT (used.tag = " in compiled
    assert "GROUP BY used.tag ORDER BY (substr(used.tag, " in compiled
    assert "DESC, count(*) DESC, used.tag LIMIT" in compiled
    bound = list(params(statement).values())
    assert "series." in bound
    # once to filter and once to sort
    assert bound.count("100/%/_a") == 2
    assert "series.old_x" in bound
    # its sub-tags
    assert "series.old/_x." in bound
    assert 193 in bound
    assert 8 in bound


async def test_refresh_post_activity_locks_then_updates(session: MagicMock) -> None:
    await refresh_post_activity(session, {9, 4})

    lock, update_ = (c.args[0] for c in session.execute.await_args_list)
    lock_sql = sql(lock)
    assert "FOR NO KEY UPDATE" in lock_sql
    assert "ORDER BY posts.id" in lock_sql
    assert "posts.id IN" in lock_sql
    assert sql(update_).startswith("UPDATE posts SET")


async def test_refresh_post_activity_predicates(session: MagicMock) -> None:
    await refresh_post_activity(session, {4})

    statement = session.execute.await_args_list[1].args[0]
    compiled = sql(statement)
    assert "comments.deleted_at IS NULL" in compiled
    assert "comments.removed_at IS NULL" in compiled
    assert "comments.depth <" in compiled
    assert 5 in params(statement).values()
    assert "greatest(" in compiled
    assert "coalesce(" in compiled
    assert "count(" in compiled
    assert "parent_id" not in compiled


async def test_refresh_post_activity_empty(session: MagicMock) -> None:
    await refresh_post_activity(session, set())

    session.execute.assert_not_awaited()
