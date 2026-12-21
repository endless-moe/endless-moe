from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import CursorResult, Result
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe import db
from endless_moe.data import reports
from endless_moe.data.reports import (
    OPEN_REPORT_UNIQUE_INDEXES,
    OpenItem,
    ReportNotFound,
    ReportReasonNotFound,
    blank_purged_report_text,
    close_open_reports,
    close_reports_on_user_content,
    count_open_items,
    create_reason,
    create_report,
    get_reason,
    get_report,
    has_open_report,
    list_item_reports,
    list_open_items,
    list_post_reports,
    list_reasons,
    list_reports_for_posts,
    report_id_for_cursor,
)
from endless_moe.errors import NotFound
from endless_moe.models import Base, Report, ReportReason, ReportReasonChoice, User
from endless_moe.models.report import ReportOutcome

AT = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)

OPEN_ITEMS = (
    "SELECT anon_{g}.post_id, anon_{g}.comment_id, anon_{g}.latest_id, reports_1.slug "
    "FROM (SELECT reports.post_id AS post_id, reports.comment_id AS comment_id, "
    "max(reports.id) AS latest_id FROM reports WHERE reports.closed_at IS NULL "
    "GROUP BY reports.post_id, reports.comment_id) AS anon_{g} "
    "JOIN reports AS reports_1 ON reports_1.id = anon_{g}.latest_id "
    "LEFT OUTER JOIN posts ON posts.id = anon_{g}.post_id "
    "LEFT OUTER JOIN comments ON comments.id = anon_{g}.comment_id "
    "WHERE posts.deleted_at IS NULL AND comments.deleted_at IS NULL"
)


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return " ".join(str(statement.compile(dialect=dialect)).split())


def _params(statement: Any) -> dict[str, Any]:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    params: dict[str, Any] = statement.compile(dialect=dialect).params
    return params


def _executed(session: MagicMock, index: int = -1) -> Any:
    return session.execute.await_args_list[index].args[0]


def _rowcount(session: MagicMock, count: int) -> None:
    result = create_autospec(CursorResult, instance=True)
    result.rowcount = count
    session.execute.return_value = result


def _rows(session: MagicMock, rows: list[Any]) -> None:
    result = create_autospec(Result, instance=True)
    result.all.return_value = rows
    session.execute.return_value = result


@pytest.fixture
def insert_with_slug(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = create_autospec(db.insert_with_slug)
    monkeypatch.setattr(reports, "insert_with_slug", mock)
    return mock


def test_not_found_errors() -> None:
    report_error = ReportNotFound("abcd2345")
    reason_error = ReportReasonNotFound("ab12")

    assert isinstance(report_error, NotFound)
    assert report_error.slug == "abcd2345"
    assert isinstance(reason_error, NotFound)
    assert reason_error.slug == "ab12"


def test_open_report_unique_indexes_exist() -> None:
    names = {index.name for index in Base.metadata.tables["reports"].indexes}
    assert {
        "uq_reports_open_reporter_post",
        "uq_reports_open_reporter_comment",
    } == OPEN_REPORT_UNIQUE_INDEXES
    assert names >= OPEN_REPORT_UNIQUE_INDEXES


async def test_list_reasons_active(session: MagicMock) -> None:
    rows = [ReportReason(id=1), ReportReason(id=2)]
    session.scalars.return_value = rows

    assert await list_reasons(cast(AsyncSession, session), include_retired=False) == rows

    assert session.scalars.await_args is not None
    sql = _sql(session.scalars.await_args.args[0])
    assert sql.endswith(
        "FROM report_reasons WHERE report_reasons.retired_at IS NULL "
        "ORDER BY report_reasons.position, report_reasons.id"
    )


async def test_list_reasons_include_retired(session: MagicMock) -> None:
    session.scalars.return_value = []

    await list_reasons(cast(AsyncSession, session), include_retired=True)

    assert session.scalars.await_args is not None
    sql = _sql(session.scalars.await_args.args[0])
    assert "WHERE" not in sql
    assert sql.endswith("ORDER BY report_reasons.position, report_reasons.id")


async def test_list_reasons_lock(session: MagicMock) -> None:
    session.scalars.return_value = []

    await list_reasons(cast(AsyncSession, session), include_retired=True, lock=True)

    assert session.scalars.await_args is not None
    statement = session.scalars.await_args.args[0]
    assert _sql(statement).endswith(
        "ORDER BY report_reasons.position, report_reasons.id FOR UPDATE"
    )
    assert statement.get_execution_options()["populate_existing"] is True


@pytest.mark.parametrize("lock", [False, True])
async def test_get_reason(session: MagicMock, lock: bool) -> None:
    found = ReportReason(id=3, slug="ab12")
    session.scalar.return_value = found

    assert await get_reason(cast(AsyncSession, session), "AB12", lock=lock) is found

    assert session.scalar.await_args is not None
    statement = session.scalar.await_args.args[0]
    sql = _sql(statement)
    assert "WHERE report_reasons.slug = %(slug_1)s::VARCHAR" in sql
    assert "retired_at IS" not in sql
    assert _params(statement) == {"slug_1": "ab12"}
    assert sql.endswith("FOR UPDATE") is lock


@pytest.mark.parametrize("slug", ["", "o0", "ab\x00c"])
async def test_get_reason_not_slug(session: MagicMock, slug: str) -> None:
    assert await get_reason(cast(AsyncSession, session), slug) is None
    session.scalar.assert_not_awaited()


async def test_create_reason(session: MagicMock, insert_with_slug: MagicMock) -> None:
    insert_with_slug.return_value = ReportReason(id=6, slug="ab12")

    reason = await create_reason(cast(AsyncSession, session), label="Off topic", description=None)

    assert reason is insert_with_slug.return_value
    assert session.execute.await_args is not None
    assert _sql(session.execute.await_args.args[0]) == (
        "SELECT report_reasons.id FROM report_reasons FOR UPDATE"
    )
    assert insert_with_slug.await_args is not None
    args, kwargs = insert_with_slug.await_args.args, insert_with_slug.await_args.kwargs
    assert args == (session, ReportReason)
    assert kwargs.keys() == {"label", "description", "position"}
    assert kwargs["label"] == "Off topic"
    assert kwargs["description"] is None
    assert _sql(kwargs["position"]) == (
        "(SELECT coalesce(max(report_reasons.position), %(coalesce_1)s::INTEGER) "
        "+ %(coalesce_2)s::INTEGER AS anon_1 FROM report_reasons)"
    )
    assert _params(kwargs["position"]) == {"coalesce_1": 0, "coalesce_2": 1}
    session.commit.assert_not_awaited()


async def test_create_report(session: MagicMock, insert_with_slug: MagicMock) -> None:
    insert_with_slug.return_value = Report(id=9, slug="abcd2345")
    second = ReportReason(id=2, position=2)
    first = ReportReason(id=5, position=1)

    report = await create_report(
        cast(AsyncSession, session),
        reporter_id=3,
        post_id=None,
        comment_id=11,
        text="see link",
        reasons=[second, first],
    )

    assert report is insert_with_slug.return_value
    insert_with_slug.assert_awaited_once_with(
        session, Report, reporter_id=3, post_id=None, comment_id=11, text="see link"
    )
    session.execute.assert_awaited_once()
    assert session.execute.await_args is not None
    statement, rows = session.execute.await_args.args
    assert statement.table.name == ReportReasonChoice.__tablename__
    assert rows == [{"report_id": 9, "reason_id": 2}, {"report_id": 9, "reason_id": 5}]
    # ordered as the relationship loads them
    assert report.reasons == [first, second]
    session.commit.assert_not_awaited()


async def test_create_report_text_only(session: MagicMock, insert_with_slug: MagicMock) -> None:
    insert_with_slug.return_value = Report(id=9, slug="abcd2345")

    report = await create_report(
        cast(AsyncSession, session),
        reporter_id=3,
        post_id=4,
        comment_id=None,
        text="spam",
        reasons=[],
    )

    session.execute.assert_not_awaited()
    assert report.reasons == []


async def test_has_open_report_post(session: MagicMock) -> None:
    session.scalar.return_value = True

    assert await has_open_report(
        cast(AsyncSession, session), reporter_id=3, post_id=4, comment_id=None
    )

    assert session.scalar.await_args is not None
    statement = session.scalar.await_args.args[0]
    assert _sql(statement) == (
        "SELECT EXISTS (SELECT * FROM reports "
        "WHERE reports.reporter_id = %(reporter_id_1)s::BIGINT AND reports.closed_at IS NULL "
        "AND reports.post_id = %(post_id_1)s::BIGINT) AS anon_1"
    )
    assert _params(statement) == {"reporter_id_1": 3, "post_id_1": 4}


async def test_has_open_report_comment(session: MagicMock) -> None:
    session.scalar.return_value = False

    assert not await has_open_report(
        cast(AsyncSession, session), reporter_id=3, post_id=None, comment_id=9
    )

    assert session.scalar.await_args is not None
    statement = session.scalar.await_args.args[0]
    assert "AND reports.comment_id = %(comment_id_1)s::BIGINT" in _sql(statement)
    assert _params(statement) == {"reporter_id_1": 3, "comment_id_1": 9}


async def test_close_open_reports_only_open(session: MagicMock) -> None:
    _rowcount(session, 2)

    count = await close_open_reports(
        cast(AsyncSession, session),
        post_id=4,
        outcome=ReportOutcome.REMOVED,
        closed_by_id=2,
        at=AT,
    )

    assert count == 2
    statement = _executed(session)
    assert _sql(statement) == (
        "UPDATE reports SET closed_at=%(closed_at)s::TIMESTAMP WITH TIME ZONE, "
        "outcome=%(outcome)s::VARCHAR, closed_by_id=%(closed_by_id)s::BIGINT "
        "WHERE reports.closed_at IS NULL AND reports.post_id = %(post_id_1)s::BIGINT"
    )
    assert _params(statement) == {
        "closed_at": AT,
        "outcome": ReportOutcome.REMOVED,
        "closed_by_id": 2,
        "post_id_1": 4,
    }
    assert statement.get_execution_options()["synchronize_session"] is False
    session.commit.assert_not_awaited()


async def test_close_open_reports_by_comment(session: MagicMock) -> None:
    _rowcount(session, 1)

    count = await close_open_reports(
        cast(AsyncSession, session),
        comment_id=9,
        outcome=ReportOutcome.DELETED,
        closed_by_id=None,
        at=AT,
    )

    assert count == 1
    statement = _executed(session)
    assert _sql(statement).endswith(
        "WHERE reports.closed_at IS NULL AND reports.comment_id = %(comment_id_1)s::BIGINT"
    )
    assert _params(statement) == {
        "closed_at": AT,
        "outcome": ReportOutcome.DELETED,
        "closed_by_id": None,
        "comment_id_1": 9,
    }


async def test_close_reports_on_user_content(session: MagicMock) -> None:
    await close_reports_on_user_content(cast(AsyncSession, session), user=User(id=7), at=AT)

    statement = _executed(session)
    # leaves closed_by_id NULL; skips content already deleted, whose reports were closed then
    assert _sql(statement) == (
        "UPDATE reports SET closed_at=%(closed_at)s::TIMESTAMP WITH TIME ZONE, "
        "outcome=%(outcome)s::VARCHAR WHERE reports.closed_at IS NULL "
        "AND (reports.post_id IN (SELECT posts.id FROM posts "
        "WHERE posts.user_id = %(user_id_1)s::BIGINT AND posts.deleted_at IS NULL) "
        "OR reports.comment_id IN (SELECT comments.id FROM comments "
        "WHERE comments.user_id = %(user_id_2)s::BIGINT AND comments.deleted_at IS NULL))"
    )
    assert _params(statement) == {
        "closed_at": AT,
        "outcome": ReportOutcome.DELETED,
        "user_id_1": 7,
        "user_id_2": 7,
    }
    assert statement.get_execution_options()["synchronize_session"] is False
    session.commit.assert_not_awaited()


async def _list(session: MagicMock, **overrides: Any) -> list[OpenItem]:
    kwargs: dict[str, Any] = {
        "see_removed_posts": True,
        "see_removed_comments": True,
        "limit": 25,
        "after_id": None,
        "before_id": None,
    }
    kwargs.update(overrides)
    return await list_open_items(cast(AsyncSession, session), **kwargs)


async def test_list_open_items_order(session: MagicMock) -> None:
    _rows(session, [(4, None, 30, "abcd2345"), (None, 9, 21, "efgh6789")])

    items = await _list(session)

    assert items == [OpenItem(4, None, 30, "abcd2345"), OpenItem(None, 9, 21, "efgh6789")]
    statement = _executed(session)
    assert _sql(statement) == (
        OPEN_ITEMS.format(g=1) + " ORDER BY anon_1.latest_id DESC LIMIT %(param_1)s::INTEGER"
    )
    assert _params(statement) == {"param_1": 25}


async def test_list_open_items_filters_deleted(session: MagicMock) -> None:
    _rows(session, [])

    await _list(session)

    # a post item has no comment row and the reverse, so each IS NULL holds on the other side
    sql = _sql(_executed(session))
    assert "WHERE posts.deleted_at IS NULL AND comments.deleted_at IS NULL" in sql


@pytest.mark.parametrize(
    ("see_removed_posts", "see_removed_comments", "filters"),
    [
        (False, True, ["posts.removed_at IS NULL"]),
        (True, False, ["comments.removed_at IS NULL"]),
        (False, False, ["posts.removed_at IS NULL", "comments.removed_at IS NULL"]),
        (True, True, []),
    ],
)
async def test_list_open_items_filters_removed(
    session: MagicMock, see_removed_posts: bool, see_removed_comments: bool, filters: list[str]
) -> None:
    _rows(session, [])

    await _list(
        session, see_removed_posts=see_removed_posts, see_removed_comments=see_removed_comments
    )

    sql = _sql(_executed(session))
    expected = " AND ".join(["comments.deleted_at IS NULL", *filters])
    assert f"{expected} ORDER BY" in sql
    assert sql.count("removed_at") == len(filters)


async def test_list_open_items_after(session: MagicMock) -> None:
    _rows(session, [])

    await _list(session, after_id=30, limit=10)

    statement = _executed(session)
    assert _sql(statement) == (
        OPEN_ITEMS.format(g=1) + " AND anon_1.latest_id < %(latest_id_1)s::BIGINT "
        "ORDER BY anon_1.latest_id DESC LIMIT %(param_1)s::INTEGER"
    )
    assert _params(statement) == {"latest_id_1": 30, "param_1": 10}


async def test_list_open_items_before(session: MagicMock) -> None:
    # lowest first, as the reversed query returns them
    _rows(session, [(None, 9, 31, "efgh6789"), (4, None, 40, "abcd2345")])

    items = await _list(session, before_id=30, limit=10)

    assert items == [OpenItem(4, None, 40, "abcd2345"), OpenItem(None, 9, 31, "efgh6789")]
    statement = _executed(session)
    assert _sql(statement) == (
        OPEN_ITEMS.format(g=1) + " AND anon_1.latest_id > %(latest_id_1)s::BIGINT "
        "ORDER BY anon_1.latest_id ASC LIMIT %(param_1)s::INTEGER"
    )
    assert _params(statement) == {"latest_id_1": 30, "param_1": 10}


async def test_count_open_items(session: MagicMock) -> None:
    result = create_autospec(Result, instance=True)
    result.scalar_one.return_value = 3
    session.execute.return_value = result

    count = await count_open_items(
        cast(AsyncSession, session), see_removed_posts=True, see_removed_comments=True
    )

    assert count == 3
    assert _sql(_executed(session)) == (
        "SELECT count(*) AS count_1 FROM ("
        + OPEN_ITEMS.format(g=2).replace(
            "SELECT anon_2.post_id, anon_2.comment_id, anon_2.latest_id, reports_1.slug",
            "SELECT anon_2.post_id AS post_id, anon_2.comment_id AS comment_id, "
            "anon_2.latest_id AS latest_id, reports_1.slug AS slug",
        )
        + ") AS anon_1"
    )


@pytest.mark.parametrize(
    ("see_removed_posts", "see_removed_comments", "filters"),
    [
        (False, True, ["posts.removed_at IS NULL"]),
        (True, False, ["comments.removed_at IS NULL"]),
        (False, False, ["posts.removed_at IS NULL", "comments.removed_at IS NULL"]),
    ],
)
async def test_count_open_items_filters_removed(
    session: MagicMock, see_removed_posts: bool, see_removed_comments: bool, filters: list[str]
) -> None:
    result = create_autospec(Result, instance=True)
    result.scalar_one.return_value = 0
    session.execute.return_value = result

    await count_open_items(
        cast(AsyncSession, session),
        see_removed_posts=see_removed_posts,
        see_removed_comments=see_removed_comments,
    )

    sql = _sql(_executed(session))
    expected = " AND ".join(["comments.deleted_at IS NULL", *filters])
    assert f"{expected}) AS anon_1" in sql


async def test_list_item_reports_includes_closed(session: MagicMock) -> None:
    rows = [Report(id=8), Report(id=5)]
    session.scalars.return_value = rows
    items = [
        OpenItem(4, None, 8, "abcd2345"),
        OpenItem(None, 9, 6, "efgh6789"),
        OpenItem(2, None, 3, "jkmn2345"),
    ]

    assert await list_item_reports(cast(AsyncSession, session), items) == rows

    assert session.scalars.await_args is not None
    statement = session.scalars.await_args.args[0]
    sql = _sql(statement)
    # no closed_at filter: closed reports on the items come too
    assert "closed_at IS" not in sql
    assert sql.endswith(
        "WHERE reports.post_id IN (__[POSTCOMPILE_post_id_2]) "
        "OR reports.comment_id IN (__[POSTCOMPILE_comment_id_1]) ORDER BY reports.id DESC"
    )
    assert _params(statement) == {"post_id_2": [2, 4], "comment_id_1": [9]}
    assert "FROM reports JOIN users AS users_1 ON users_1.id = reports.reporter_id" in sql
    assert (
        "LEFT OUTER JOIN (posts AS posts_1 JOIN users AS users_2 ON users_2.id = posts_1.user_id "
        "JOIN groups AS groups_1 ON groups_1.id = posts_1.group_id) "
        "ON posts_1.id = reports.post_id "
        "LEFT OUTER JOIN users AS users_3 ON users_3.id = posts_1.removed_by_id"
    ) in sql
    assert (
        "LEFT OUTER JOIN (comments AS comments_1 "
        "JOIN users AS users_4 ON users_4.id = comments_1.user_id "
        "JOIN posts AS posts_2 ON posts_2.id = comments_1.post_id "
        "JOIN groups AS groups_2 ON groups_2.id = posts_2.group_id) "
        "ON comments_1.id = reports.comment_id "
        "LEFT OUTER JOIN users AS users_5 ON users_5.id = comments_1.removed_by_id"
    ) in sql
    # reasons load in a second query
    assert any(
        "Report.reasons" in str(context.path) and context.strategy == (("lazy", "selectin"),)
        for option in statement._with_options
        for context in option.context
    )


async def test_list_item_reports_no_items(session: MagicMock) -> None:
    assert await list_item_reports(cast(AsyncSession, session), []) == []
    session.scalars.assert_not_awaited()


async def test_list_post_reports(session: MagicMock) -> None:
    rows = [Report(id=8), Report(id=5)]
    session.scalars.return_value = rows

    assert await list_post_reports(cast(AsyncSession, session), 4) == rows

    assert session.scalars.await_args is not None
    statement = session.scalars.await_args.args[0]
    sql = _sql(statement)
    # the post's own reports and its comments', closed included
    assert "closed_at IS" not in sql
    assert sql.endswith(
        "FROM reports JOIN users AS users_1 ON users_1.id = reports.reporter_id "
        "LEFT OUTER JOIN comments AS comments_1 ON comments_1.id = reports.comment_id "
        "WHERE reports.post_id = %(post_id_2)s::BIGINT OR reports.comment_id IN "
        "(SELECT comments.id FROM comments WHERE comments.post_id = %(post_id_3)s::BIGINT) "
        "ORDER BY reports.id DESC"
    )
    assert _params(statement) == {"post_id_2": 4, "post_id_3": 4}
    # reasons load in a second query
    assert any(
        "Report.reasons" in str(context.path) and context.strategy == (("lazy", "selectin"),)
        for option in statement._with_options
        for context in option.context
    )


async def test_list_reports_for_posts(session: MagicMock) -> None:
    rows = [Report(id=8), Report(id=5)]
    session.scalars.return_value = rows

    assert await list_reports_for_posts(cast(AsyncSession, session), [4, 6]) == rows

    assert session.scalars.await_args is not None
    statement = session.scalars.await_args.args[0]
    sql = _sql(statement)
    # the posts' own reports only, closed included
    assert "closed_at IS" not in sql
    assert "comments" not in sql
    assert sql.endswith(
        "FROM reports JOIN users AS users_1 ON users_1.id = reports.reporter_id "
        "WHERE reports.post_id IN (__[POSTCOMPILE_post_id_1]) "
        "ORDER BY reports.id DESC"
    )
    assert _params(statement) == {"post_id_1": [4, 6]}
    # reasons load in a second query
    assert any(
        "Report.reasons" in str(context.path) and context.strategy == (("lazy", "selectin"),)
        for option in statement._with_options
        for context in option.context
    )


async def test_report_id_for_cursor(session: MagicMock) -> None:
    session.scalar.return_value = 30

    assert await report_id_for_cursor(cast(AsyncSession, session), "ABCD2345") == 30

    assert session.scalar.await_args is not None
    statement = session.scalar.await_args.args[0]
    # no closed_at filter: a closed report still marks the position
    assert _sql(statement) == (
        "SELECT reports.id FROM reports WHERE reports.slug = %(slug_1)s::VARCHAR"
    )
    assert _params(statement) == {"slug_1": "abcd2345"}


async def test_report_id_for_cursor_unknown(session: MagicMock) -> None:
    session.scalar.return_value = None

    assert await report_id_for_cursor(cast(AsyncSession, session), "abcd2345") is None


@pytest.mark.parametrize("slug", ["", "o0", "ab\x00c"])
async def test_report_id_for_cursor_not_slug(session: MagicMock, slug: str) -> None:
    assert await report_id_for_cursor(cast(AsyncSession, session), slug) is None
    session.scalar.assert_not_awaited()


REPORT_JOINS = (
    "FROM reports JOIN users AS users_1 ON users_1.id = reports.reporter_id "
    "LEFT OUTER JOIN (posts AS posts_1 JOIN groups AS groups_1 "
    "ON groups_1.id = posts_1.group_id) ON posts_1.id = reports.post_id "
    "LEFT OUTER JOIN (comments AS comments_1 JOIN posts AS posts_2 "
    "ON posts_2.id = comments_1.post_id JOIN groups AS groups_2 "
    "ON groups_2.id = posts_2.group_id) ON comments_1.id = reports.comment_id "
    "WHERE reports.slug = %(slug_5)s::VARCHAR"
)


async def test_get_report(session: MagicMock) -> None:
    found = Report(id=9, slug="abcd2345")
    session.scalar.return_value = found

    assert await get_report(cast(AsyncSession, session), "ABCD2345") is found

    assert session.scalar.await_args is not None
    statement = session.scalar.await_args.args[0]
    assert _sql(statement).endswith(REPORT_JOINS)
    assert _params(statement) == {"slug_5": "abcd2345"}
    assert "populate_existing" not in statement.get_execution_options()
    # reasons load in a second query
    assert any(
        "Report.reasons" in str(context.path) and context.strategy == (("lazy", "selectin"),)
        for option in statement._with_options
        for context in option.context
    )


async def test_get_report_lock(session: MagicMock) -> None:
    session.scalar.return_value = None

    assert await get_report(cast(AsyncSession, session), "abcd2345", lock=True) is None

    assert session.scalar.await_args is not None
    statement = session.scalar.await_args.args[0]
    assert _sql(statement).endswith(REPORT_JOINS + " FOR UPDATE OF reports")
    assert statement.get_execution_options()["populate_existing"] is True


@pytest.mark.parametrize("slug", ["", "o0", "ab\x00c"])
async def test_get_report_not_slug(session: MagicMock, slug: str) -> None:
    assert await get_report(cast(AsyncSession, session), slug) is None
    session.scalar.assert_not_awaited()


async def test_blank_purged_report_text(session: MagicMock) -> None:
    _rowcount(session, 3)

    assert await blank_purged_report_text(cast(AsyncSession, session)) == 3

    statement = _executed(session)
    assert _sql(statement) == (
        "UPDATE reports SET text=%(text)s::VARCHAR WHERE reports.text IS NOT NULL "
        "AND (reports.post_id IN (SELECT posts.id FROM posts WHERE posts.title IS NULL) "
        "OR reports.comment_id IN (SELECT comments.id FROM comments "
        "WHERE comments.text IS NULL))"
    )
    assert _params(statement) == {"text": None}
    assert statement.get_execution_options()["synchronize_session"] is False
    session.commit.assert_not_awaited()
