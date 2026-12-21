from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import ANY, MagicMock, call, create_autospec

import pytest

# asyncpg doesn't include py.typed
from asyncpg.exceptions import UniqueViolationError  # type: ignore[import-untyped]
from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.config import Settings
from endless_moe.data.comments import CommentNotFound
from endless_moe.data.posts import PostNotFound
from endless_moe.data.rate_limits import RateLimited, rate_limit_key
from endless_moe.data.reports import OpenItem, ReportNotFound, ReportReasonNotFound
from endless_moe.errors import Banned, NotAllowed
from endless_moe.models import Comment, Post, Report, ReportReason, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.mod_action import ModAction, ModActionEntry
from endless_moe.models.report import ReportOutcome
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer, ViewerBan
from endless_moe.services import reports as reports_module
from endless_moe.services.reports import (
    ALREADY_REPORTED,
    DESCRIPTION_CONTROL,
    DESCRIPTION_TOO_LONG,
    LABEL_BLANK,
    LABEL_CONTROL,
    LABEL_TOO_LONG,
    NEEDS_REASON_OR_TEXT,
    REASON_UNAVAILABLE,
    REPORT_ENTRIES_PER_PAGE,
    ItemReports,
    ReasonInvalid,
    ReportInvalid,
    ReportService,
    ReportView,
)

ORIGIN = Origin(ip="203.0.113.5", user_agent="Browser")
EARLIER = datetime(2026, 11, 17, tzinfo=UTC)
AUTHOR_ID = 7
REPORTER = Viewer(id=8, username="Reporter", is_admin=False, grants=frozenset(), ban=None)
LIMIT_KEY = rate_limit_key("report", "8")
SPAM = ReportReason(id=1, slug="spam", label="Spam", position=1)
ABUSE = ReportReason(id=2, slug="abus", label="Harassment or abuse", position=2)

_PATCHED = (
    "get_post",
    "get_comment",
    "attempt_count",
    "count_attempt",
    "retry_after",
    "list_reasons",
    "has_open_report",
    "create_report",
    "record_audit_event",
    "report_id_for_cursor",
    "list_open_items",
    "count_open_items",
    "list_item_reports",
    "list_group_paths",
    "render_markdown",
    "close_open_reports",
    "record_mod_action",
    "list_post_reports",
    "list_reports_for_posts",
    "get_reason",
    "create_reason",
    "team_conversation_slugs_for_reports",
)


@dataclass
class Calls:
    """The functions `ReportService` calls, each replaced by an autospecced mock."""

    get_post: MagicMock
    get_comment: MagicMock
    attempt_count: MagicMock
    count_attempt: MagicMock
    retry_after: MagicMock
    list_reasons: MagicMock
    has_open_report: MagicMock
    create_report: MagicMock
    record_audit_event: MagicMock
    report_id_for_cursor: MagicMock
    list_open_items: MagicMock
    count_open_items: MagicMock
    list_item_reports: MagicMock
    list_group_paths: MagicMock
    render_markdown: MagicMock
    close_open_reports: MagicMock
    record_mod_action: MagicMock
    list_post_reports: MagicMock
    list_reports_for_posts: MagicMock
    get_reason: MagicMock
    create_reason: MagicMock
    team_conversation_slugs_for_reports: MagicMock


def _post(**values: object) -> Post:
    post = Post(id=3, slug="abc12", user_id=AUTHOR_ID, title="Title")
    for name, value in values.items():
        setattr(post, name, value)
    return post


def _comment(**values: object) -> Comment:
    comment = Comment(id=11, slug="k3x9qa", post_id=3, user_id=AUTHOR_ID, text="x")
    for name, value in values.items():
        setattr(comment, name, value)
    return comment


def _holder(*grants: Grant) -> Viewer:
    user = Viewer(id=8, username="Mod", is_admin=False, grants=frozenset(grants), ban=None)
    return user


def _unique_violation(constraint: str) -> IntegrityError:
    # matches the asyncpg dialect: driver exception at .orig.__cause__, not .orig
    cause = UniqueViolationError("duplicate key value violates unique constraint")
    cause.constraint_name = constraint
    wrapper = Exception("wrapped by the asyncpg dialect")
    wrapper.__cause__ = cause
    return IntegrityError("INSERT ...", {}, wrapper)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {name: create_autospec(getattr(reports_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(reports_module, name, mock)
    calls = Calls(**mocks)
    calls.get_post.return_value = _post()
    calls.get_comment.return_value = _comment()
    calls.attempt_count.return_value = 0
    calls.count_attempt.return_value = 1
    calls.retry_after.return_value = timedelta(minutes=20)
    calls.list_reasons.return_value = [SPAM, ABUSE]
    calls.has_open_report.return_value = False
    calls.create_report.return_value = Report(id=41, slug="rep12345")
    calls.record_audit_event.return_value = None
    calls.report_id_for_cursor.return_value = 50
    calls.list_open_items.return_value = []
    calls.count_open_items.return_value = 4
    calls.list_item_reports.return_value = []
    calls.list_group_paths.return_value = {"anime"}
    calls.render_markdown.return_value = "<p>rendered</p>"
    calls.close_open_reports.return_value = 3
    calls.record_mod_action.return_value = ModActionEntry(id=90, slug="act12")
    calls.list_post_reports.return_value = []
    calls.list_reports_for_posts.return_value = []
    calls.get_reason.return_value = ReportReason(
        id=5, slug="offt", label="Off topic", description=None, position=7, retired_at=None
    )
    calls.create_reason.return_value = ReportReason(id=6, slug="news", label="New", position=8)
    calls.team_conversation_slugs_for_reports.return_value = {}
    return calls


@pytest.fixture
def redis() -> MagicMock:
    # only passed through to the mocked rate limit functions
    return MagicMock(spec=Redis)


@pytest.fixture
def service(session: MagicMock, redis: MagicMock) -> ReportService:
    settings = Settings(database_url="", redis_url="")
    return ReportService(cast(AsyncSession, session), cast(Redis, redis), settings)


async def _submit(
    service: ReportService,
    *,
    viewer: Viewer = REPORTER,
    comment_slug: str | None = None,
    reason_slugs: list[str] | None = None,
    text: str = "",
) -> Report:
    return await service.submit(
        actor=viewer,
        post_slug="abc12",
        comment_slug=comment_slug,
        reason_slugs=["spam"] if reason_slugs is None else reason_slugs,
        text=text,
        origin=ORIGIN,
    )


def _nothing_written(session: MagicMock, calls: Calls) -> None:
    calls.create_report.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()


async def test_form_reasons(service: ReportService, session: MagicMock, calls: Calls) -> None:
    assert await service.form_reasons() == [SPAM, ABUSE]

    calls.list_reasons.assert_awaited_once_with(session, include_retired=False)


async def test_submit_reasons_and_text(
    service: ReportService, session: MagicMock, redis: MagicMock, calls: Calls
) -> None:
    report = await _submit(
        service, comment_slug="k3x9qa", reason_slugs=["ABUS", "spam"], text="  rude  "
    )

    assert report is calls.create_report.return_value
    calls.create_report.assert_awaited_once_with(
        session, reporter_id=8, post_id=None, comment_id=11, text="rude", reasons=[ABUSE, SPAM]
    )
    calls.count_attempt.assert_awaited_once_with(redis, LIMIT_KEY)


@pytest.mark.parametrize("comment_slug", [None, "k3x9qa"])
async def test_submit_banned(
    service: ReportService, session: MagicMock, calls: Calls, comment_slug: str | None
) -> None:
    viewer = Viewer(
        id=8,
        username="Reporter",
        is_admin=False,
        grants=frozenset(),
        ban=ViewerBan(id=1, expires_at=None),
    )

    with pytest.raises(Banned):
        await _submit(service, viewer=viewer, comment_slug=comment_slug)

    calls.get_post.assert_not_awaited()
    calls.get_comment.assert_not_awaited()
    _nothing_written(session, calls)


async def test_submit_post(service: ReportService, session: MagicMock, calls: Calls) -> None:
    await _submit(service)

    calls.create_report.assert_awaited_once_with(
        session, reporter_id=8, post_id=3, comment_id=None, text=None, reasons=[SPAM]
    )
    calls.has_open_report.assert_awaited_once_with(
        session, reporter_id=8, post_id=3, comment_id=None
    )


async def test_submit_text_only(service: ReportService, session: MagicMock, calls: Calls) -> None:
    await _submit(service, reason_slugs=[], text="off topic")

    calls.create_report.assert_awaited_once_with(
        session, reporter_id=8, post_id=3, comment_id=None, text="off topic", reasons=[]
    )


async def test_submit_reasons_only(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    # a repeated slug counts once
    await _submit(service, reason_slugs=["spam", "spam"])

    calls.create_report.assert_awaited_once_with(
        session, reporter_id=8, post_id=3, comment_id=None, text=None, reasons=[SPAM]
    )


async def test_submit_needs_reason_or_text(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ReportInvalid) as info:
        await _submit(service, reason_slugs=[], text="   ")

    assert info.value.errors == {"form": NEEDS_REASON_OR_TEXT}
    assert info.value.values == {"text": "", "reasons": []}
    _nothing_written(session, calls)


async def test_submit_text_too_long(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ReportInvalid) as info:
        await _submit(service, text="x" * 501)

    assert info.value.errors == {"text": "Details may be at most 500 characters."}
    assert info.value.values == {"text": "x" * 501, "reasons": ["spam"]}
    _nothing_written(session, calls)


async def test_submit_text_control_character(service: ReportService, calls: Calls) -> None:
    with pytest.raises(ReportInvalid) as info:
        await _submit(service, text="a\nb")

    assert info.value.errors == {"text": "Details can't contain line breaks or control characters."}


async def test_submit_retired_reason(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    # retired while the form was open: no longer among the offered reasons
    calls.list_reasons.return_value = [ABUSE]

    with pytest.raises(ReportInvalid) as info:
        await _submit(service, reason_slugs=["spam", "abus"], text="x")

    assert info.value.errors == {"form": REASON_UNAVAILABLE}
    assert info.value.values == {"text": "x", "reasons": ["abus"]}
    _nothing_written(session, calls)


async def test_submit_unknown_reason(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ReportInvalid) as info:
        await _submit(service, reason_slugs=["zzzz"], text="x" * 501)

    # both errors at once
    assert info.value.errors == {
        "form": REASON_UNAVAILABLE,
        "text": "Details may be at most 500 characters.",
    }
    assert info.value.values["reasons"] == []
    _nothing_written(session, calls)


async def test_submit_own_content(service: ReportService, session: MagicMock, calls: Calls) -> None:
    author = Viewer(id=AUTHOR_ID, username="Author", is_admin=False, grants=frozenset(), ban=None)

    with pytest.raises(NotAllowed):
        await _submit(service, viewer=author)
    with pytest.raises(NotAllowed):
        await _submit(service, viewer=author, comment_slug="k3x9qa")

    calls.attempt_count.assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("post", "error"),
    [(None, PostNotFound), (_post(deleted_at=EARLIER), PostNotFound)],
)
async def test_submit_deleted_item(
    service: ReportService, calls: Calls, post: Post | None, error: type[Exception]
) -> None:
    calls.get_post.return_value = post

    with pytest.raises(error):
        await _submit(service)


@pytest.mark.parametrize("comment", [None, _comment(deleted_at=EARLIER)])
async def test_submit_deleted_comment(
    service: ReportService, session: MagicMock, calls: Calls, comment: Comment | None
) -> None:
    calls.get_comment.return_value = comment

    with pytest.raises(CommentNotFound):
        await _submit(service, comment_slug="k3x9qa")

    calls.attempt_count.assert_not_awaited()
    _nothing_written(session, calls)


async def test_submit_comment_unknown_post(service: ReportService, calls: Calls) -> None:
    calls.get_post.return_value = None

    with pytest.raises(PostNotFound):
        await _submit(service, comment_slug="k3x9qa")

    calls.get_comment.assert_not_awaited()


async def test_submit_unseen_removed(service: ReportService, calls: Calls) -> None:
    calls.get_post.return_value = _post(removed_at=EARLIER)
    with pytest.raises(PostNotFound):
        await _submit(service)

    calls.get_post.return_value = _post()
    calls.get_comment.return_value = _comment(removed_at=EARLIER)
    with pytest.raises(CommentNotFound):
        await _submit(service, comment_slug="k3x9qa")

    calls.create_report.assert_not_awaited()


async def test_submit_seen_removed(service: ReportService, calls: Calls) -> None:
    calls.get_post.return_value = _post(removed_at=EARLIER)
    calls.get_comment.return_value = _comment(removed_at=EARLIER)

    await _submit(service, viewer=_holder(Grant.POST_REMOVE))
    await _submit(service, viewer=_holder(Grant.COMMENT_REMOVE), comment_slug="k3x9qa")

    assert calls.create_report.await_count == 2


async def test_submit_comment_under_removed_post(service: ReportService, calls: Calls) -> None:
    # only the comment's own state counts
    calls.get_post.return_value = _post(removed_at=EARLIER, deleted_at=EARLIER)

    await _submit(service, comment_slug="k3x9qa")

    calls.create_report.assert_awaited_once()


async def test_submit_locks_item(service: ReportService, session: MagicMock, calls: Calls) -> None:
    await _submit(service)
    calls.get_post.assert_awaited_once_with(session, "abc12", lock=True)

    calls.get_post.reset_mock()
    await _submit(service, comment_slug="k3x9qa")
    calls.get_post.assert_awaited_once_with(session, "abc12")
    calls.get_comment.assert_awaited_once_with(
        session, calls.get_post.return_value, "k3x9qa", lock=True
    )


async def test_submit_duplicate_open(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    calls.has_open_report.return_value = True

    with pytest.raises(ReportInvalid) as info:
        await _submit(service, comment_slug="k3x9qa", text="x")

    assert info.value.errors == {"form": ALREADY_REPORTED}
    assert info.value.values == {"text": "x", "reasons": ["spam"]}
    calls.has_open_report.assert_awaited_once_with(
        session, reporter_id=8, post_id=None, comment_id=11
    )
    _nothing_written(session, calls)


async def test_submit_unique_violation(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    calls.create_report.side_effect = _unique_violation("uq_reports_open_reporter_comment")

    with pytest.raises(ReportInvalid) as info:
        await _submit(service, comment_slug="k3x9qa")

    assert info.value.errors == {"form": ALREADY_REPORTED}
    # inside a savepoint, rolled back alone
    session.begin_nested.assert_called_once_with()
    session.rollback.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()


async def test_submit_other_integrity_error(service: ReportService, calls: Calls) -> None:
    calls.create_report.side_effect = _unique_violation("reports_pkey")

    with pytest.raises(IntegrityError):
        await _submit(service)


async def test_submit_after_close(service: ReportService, calls: Calls) -> None:
    # the earlier report is closed, so none is open
    calls.has_open_report.return_value = False

    assert await _submit(service) is calls.create_report.return_value


async def test_submit_rate_limited(
    service: ReportService, session: MagicMock, redis: MagicMock, calls: Calls
) -> None:
    calls.attempt_count.return_value = 100

    with pytest.raises(RateLimited) as info:
        # checked before the fields
        await _submit(service, reason_slugs=[], text="")

    assert info.value.retry_after == timedelta(minutes=20)
    calls.attempt_count.assert_awaited_once_with(redis, LIMIT_KEY)
    calls.retry_after.assert_awaited_once_with(redis, LIMIT_KEY)
    calls.list_reasons.assert_not_awaited()
    _nothing_written(session, calls)


async def test_submit_below_limit(service: ReportService, calls: Calls) -> None:
    calls.attempt_count.return_value = 99

    await _submit(service)

    calls.create_report.assert_awaited_once()


async def test_submit_invalid_not_counted(service: ReportService, calls: Calls) -> None:
    calls.has_open_report.return_value = True

    with pytest.raises(ReportInvalid):
        await _submit(service)

    calls.count_attempt.assert_not_awaited()


async def test_submit_audit_row(
    service: ReportService, session: MagicMock, redis: MagicMock, calls: Calls
) -> None:
    order = MagicMock()
    order.attach_mock(calls.create_report, "create_report")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")
    order.attach_mock(calls.count_attempt, "count_attempt")

    await _submit(service)

    assert order.mock_calls == [
        call.create_report(
            session, reporter_id=8, post_id=3, comment_id=None, text=None, reasons=[SPAM]
        ),
        call.record_audit_event(
            session,
            action=AuditAction.REPORT_SUBMITTED,
            origin=ORIGIN,
            actor_id=8,
            details={"report_id": 41},
        ),
        call.commit(),
        call.count_attempt(redis, LIMIT_KEY),
    ]


NOW = datetime(2026, 11, 20, tzinfo=UTC)
ILLEGAL = ReportReason(id=3, slug="ille", label="Illegal content", position=3)


def _report(
    report_id: int,
    *,
    post: Post | None = None,
    comment: Comment | None = None,
    reasons: tuple[ReportReason, ...] = (SPAM,),
    reporter: User | None = None,
    **values: object,
) -> Report:
    report = Report(
        id=report_id,
        slug=f"rep{report_id:05d}",
        created_at=NOW,
        reporter_id=20 + report_id,
        post_id=post.id if post is not None else None,
        comment_id=comment.id if comment is not None else None,
        text=None,
        closed_at=None,
        outcome=None,
        reporter_revealed_at=None,
    )
    for name, value in values.items():
        setattr(report, name, value)
    set_committed_value(
        report, "reporter", reporter or User(id=20 + report_id, username=f"user{report_id}")
    )
    set_committed_value(report, "reasons", list(reasons))
    set_committed_value(report, "post", post)
    set_committed_value(report, "comment", comment)
    return report


def _item(report: Report) -> OpenItem:
    return OpenItem(report.post_id, report.comment_id, report.id, report.slug)


def _queue_post(**values: object) -> Post:
    return _post(text_html="<p>post</p>", text="post", **values)


def _queue_comment(post: Post, **values: object) -> Comment:
    comment = _comment(**{"text_html": "<p>comment</p>", **values})
    set_committed_value(comment, "post", post)
    return comment


async def test_queue_needs_grant(service: ReportService, calls: Calls) -> None:
    with pytest.raises(NotAllowed):
        await service.queue(_holder(Grant.MODMAIL), None, None)

    calls.list_open_items.assert_not_awaited()


async def test_queue_groups_by_item(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    post = _queue_post()
    comment = _queue_comment(post)
    on_comment = [_report(9, comment=comment), _report(5, comment=comment)]
    on_post = [_report(7, post=post)]
    items = [_item(on_comment[0]), _item(on_post[0])]
    calls.list_open_items.return_value = items
    # newest first, across items
    calls.list_item_reports.return_value = [on_comment[0], on_post[0], on_comment[1]]

    page = await service.queue(_holder(Grant.REPORTS), None, None)

    calls.list_open_items.assert_awaited_once_with(
        session,
        see_removed_posts=False,
        see_removed_comments=False,
        limit=REPORT_ENTRIES_PER_PAGE + 1,
        after_id=None,
        before_id=None,
    )
    calls.list_item_reports.assert_awaited_once_with(session, items)
    assert page.next_after is None
    first, second = page.entries
    assert (first.post, first.comment, first.content_html) == (post, comment, "<p>comment</p>")
    assert [view.slug for view in first.open] == ["rep00009", "rep00005"]
    assert (second.post, second.comment, second.content_html) == (post, None, "<p>post</p>")
    assert [view.slug for view in second.open] == ["rep00007"]
    assert first.post_visible and second.post_visible
    calls.list_group_paths.assert_not_awaited()
    calls.render_markdown.assert_not_called()


async def test_queue_renders_live(service: ReportService, session: MagicMock, calls: Calls) -> None:
    post = _post(text="post", text_html=None)
    comment = _queue_comment(post, text="comment", text_html=None)
    reports = [_report(9, comment=comment), _report(7, post=post)]
    calls.list_open_items.return_value = [_item(report) for report in reports]
    calls.list_item_reports.return_value = reports
    calls.render_markdown.side_effect = ["<p>c</p>", "<p>p</p>"]

    page = await service.queue(_holder(Grant.REPORTS), None, None)

    assert [entry.content_html for entry in page.entries] == ["<p>c</p>", "<p>p</p>"]
    # group paths load once
    calls.list_group_paths.assert_awaited_once_with(session)
    assert calls.render_markdown.call_args_list == [
        call("comment", "comment-k3x9qa", {"anime"}),
        call("post", "post-abc12", {"anime"}),
    ]


async def test_queue_post_without_text(service: ReportService, calls: Calls) -> None:
    report = _report(7, post=_post(text=None, text_html=None))
    calls.list_open_items.return_value = [_item(report)]
    calls.list_item_reports.return_value = [report]

    page = await service.queue(_holder(Grant.REPORTS), None, None)

    assert page.entries[0].content_html is None
    calls.render_markdown.assert_not_called()


async def test_queue_reason_counts(service: ReportService, calls: Calls) -> None:
    post = _queue_post()
    reports = [
        _report(9, post=post, reasons=(ILLEGAL, SPAM)),
        _report(8, post=post, reasons=(SPAM,)),
        _report(7, post=post, reasons=()),
        # closed reports don't count
        _report(6, post=post, reasons=(ABUSE,), closed_at=EARLIER, outcome="approved"),
    ]
    calls.list_open_items.return_value = [_item(reports[0])]
    calls.list_item_reports.return_value = reports

    page = await service.queue(_holder(Grant.REPORTS), None, None)

    # in the form's order
    assert page.entries[0].reason_counts == [("Spam", 2), ("Illegal content", 1)]
    assert page.entries[0].open[0].reasons == ["Illegal content", "Spam"]


async def test_queue_closed_under_reopened_item(service: ReportService, calls: Calls) -> None:
    post = _queue_post()
    reports = [
        _report(9, post=post),
        _report(4, post=post, closed_at=EARLIER, outcome="approved", text="old"),
    ]
    calls.list_open_items.return_value = [_item(reports[0])]
    calls.list_item_reports.return_value = reports

    entry = (await service.queue(_holder(Grant.REPORTS), None, None)).entries[0]

    assert [view.slug for view in entry.open] == ["rep00009"]
    assert entry.closed == [
        ReportView(
            slug="rep00004",
            created_at=NOW,
            reasons=["Spam"],
            text="old",
            reporter_name="a user",
            reporter_linked=False,
            outcome="approved",
            closed_at=EARLIER,
            reply_slugs=[],
        )
    ]


async def test_queue_reply_slugs(service: ReportService, session: MagicMock, calls: Calls) -> None:
    post = _queue_post()
    reports = [
        _report(9, post=post),
        _report(4, post=post, closed_at=EARLIER, outcome="approved"),
    ]
    calls.list_open_items.return_value = [_item(reports[0])]
    calls.list_item_reports.return_value = reports
    calls.team_conversation_slugs_for_reports.return_value = {9: ["convaaaa", "convbbbb"]}

    entry = (await service.queue(_holder(Grant.REPORTS), None, None)).entries[0]

    calls.team_conversation_slugs_for_reports.assert_awaited_once_with(session, {9, 4})
    assert entry.open[0].reply_slugs == ["convaaaa", "convbbbb"]
    assert entry.closed[0].reply_slugs == []


async def _only_view(
    service: ReportService, calls: Calls, viewer: Viewer, report: Report
) -> ReportView:
    calls.list_open_items.return_value = [_item(report)]
    calls.list_item_reports.return_value = [report]
    return (await service.queue(viewer, None, None)).entries[0].open[0]


async def test_queue_hides_reporter(service: ReportService, calls: Calls) -> None:
    view = await _only_view(service, calls, _holder(Grant.REPORTS), _report(9, post=_queue_post()))

    assert (view.reporter_name, view.reporter_linked) == ("a user", False)


async def test_queue_reporter_revealed(service: ReportService, calls: Calls) -> None:
    report = _report(9, post=_queue_post(), reporter_revealed_at=EARLIER)

    view = await _only_view(service, calls, _holder(Grant.REPORTS), report)

    assert (view.reporter_name, view.reporter_linked) == ("user9", True)


async def test_queue_admin_sees_reporter(service: ReportService, calls: Calls) -> None:
    admin = Viewer(id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None)

    view = await _only_view(service, calls, admin, _report(9, post=_queue_post()))

    assert (view.reporter_name, view.reporter_linked) == ("user9", True)


async def test_queue_deleted_reporter(service: ReportService, calls: Calls) -> None:
    gone = User(id=29, username="gone", deleted_at=EARLIER)
    revealed = _report(9, post=_queue_post(), reporter=gone, reporter_revealed_at=EARLIER)
    hidden = _report(9, post=_queue_post(), reporter=gone)

    shown = await _only_view(service, calls, _holder(Grant.REPORTS), revealed)
    unshown = await _only_view(service, calls, _holder(Grant.REPORTS), hidden)

    # "[deleted]" where the name would show
    assert (shown.reporter_name, shown.reporter_linked) == ("[deleted]", False)
    assert (unshown.reporter_name, unshown.reporter_linked) == ("a user", False)


async def test_queue_comment_under_removed_post(service: ReportService, calls: Calls) -> None:
    post = _queue_post(removed_at=EARLIER)
    report = _report(9, comment=_queue_comment(post))
    calls.list_open_items.return_value = [_item(report)]
    calls.list_item_reports.return_value = [report]

    entry = (await service.queue(_holder(Grant.REPORTS), None, None)).entries[0]

    assert not entry.post_visible
    assert entry.content_html == "<p>comment</p>"


async def test_queue_comment_under_deleted_post(service: ReportService, calls: Calls) -> None:
    post = _queue_post(deleted_at=EARLIER)
    report = _report(9, comment=_queue_comment(post))
    calls.list_open_items.return_value = [_item(report)]
    calls.list_item_reports.return_value = [report]

    entry = (await service.queue(_holder(Grant.REPORTS, Grant.POST_REMOVE), None, None)).entries[0]

    assert not entry.post_visible


async def test_queue_passes_removal_sight(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    await service.queue(_holder(Grant.REPORTS, Grant.POST_REMOVE), None, None)
    await service.queue(_holder(Grant.REPORTS, Grant.COMMENT_REMOVE), None, None)

    assert calls.list_open_items.call_args_list == [
        call(
            session,
            see_removed_posts=True,
            see_removed_comments=False,
            limit=REPORT_ENTRIES_PER_PAGE + 1,
            after_id=None,
            before_id=None,
        ),
        call(
            session,
            see_removed_posts=False,
            see_removed_comments=True,
            limit=REPORT_ENTRIES_PER_PAGE + 1,
            after_id=None,
            before_id=None,
        ),
    ]


def _queue_reports(count: int) -> list[Report]:
    """`count` reports, newest first, each on its own post."""
    post = _queue_post()
    reports = [_report(100 - n, post=post) for n in range(count)]
    # each a separate item: distinct post ids
    for n, report in enumerate(reports):
        report.post_id = n
    return reports


async def test_queue_next_after(service: ReportService, session: MagicMock, calls: Calls) -> None:
    reports = _queue_reports(REPORT_ENTRIES_PER_PAGE + 1)
    calls.list_open_items.return_value = [_item(report) for report in reports]
    calls.list_item_reports.return_value = reports[:REPORT_ENTRIES_PER_PAGE]

    page = await service.queue(_holder(Grant.REPORTS), "rep00200", None)

    calls.report_id_for_cursor.assert_awaited_once_with(session, "rep00200")
    assert calls.list_open_items.call_args.kwargs["after_id"] == 50
    calls.list_item_reports.assert_awaited_once_with(
        session, [_item(report) for report in reports[:REPORT_ENTRIES_PER_PAGE]]
    )
    assert len(page.entries) == REPORT_ENTRIES_PER_PAGE
    assert page.next_after == reports[REPORT_ENTRIES_PER_PAGE - 1].slug


async def test_queue_unknown_after(service: ReportService, calls: Calls) -> None:
    calls.report_id_for_cursor.return_value = None

    with pytest.raises(ReportNotFound):
        await service.queue(_holder(Grant.REPORTS), "nope1234", None)

    calls.list_open_items.assert_not_awaited()


async def test_queue_after_sets_prev(service: ReportService, calls: Calls) -> None:
    reports = _queue_reports(2)
    calls.list_open_items.return_value = [_item(report) for report in reports]
    calls.list_item_reports.return_value = reports

    page = await service.queue(_holder(Grant.REPORTS), "rep00200", None)

    assert page.next_after is None
    assert page.prev_before == reports[0].slug


async def test_queue_before(service: ReportService, session: MagicMock, calls: Calls) -> None:
    reports = _queue_reports(REPORT_ENTRIES_PER_PAGE + 1)
    calls.list_open_items.return_value = [_item(report) for report in reports]
    calls.list_item_reports.return_value = reports[1:]

    page = await service.queue(_holder(Grant.REPORTS), None, "rep00050")

    calls.report_id_for_cursor.assert_awaited_once_with(session, "rep00050")
    calls.list_open_items.assert_awaited_once_with(
        session,
        see_removed_posts=False,
        see_removed_comments=False,
        limit=REPORT_ENTRIES_PER_PAGE + 1,
        after_id=None,
        before_id=50,
    )
    # the item farthest from the cursor is the extra one
    calls.list_item_reports.assert_awaited_once_with(
        session, [_item(report) for report in reports[1:]]
    )
    assert len(page.entries) == REPORT_ENTRIES_PER_PAGE
    assert page.prev_before == reports[1].slug
    assert page.next_after == reports[-1].slug


async def test_queue_before_reaches_start(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    reports = _queue_reports(REPORT_ENTRIES_PER_PAGE + 1)
    first_page = [_item(report) for report in reports]
    calls.list_open_items.side_effect = [first_page[:2], first_page]
    calls.list_item_reports.return_value = reports[:REPORT_ENTRIES_PER_PAGE]

    page = await service.queue(_holder(Grant.REPORTS, Grant.POST_REMOVE), None, "rep00050")

    assert calls.list_open_items.call_args_list == [
        call(
            session,
            see_removed_posts=True,
            see_removed_comments=False,
            limit=REPORT_ENTRIES_PER_PAGE + 1,
            after_id=None,
            before_id=50,
        ),
        call(
            session,
            see_removed_posts=True,
            see_removed_comments=False,
            limit=REPORT_ENTRIES_PER_PAGE + 1,
            after_id=None,
            before_id=None,
        ),
    ]
    calls.list_item_reports.assert_awaited_once_with(session, first_page[:REPORT_ENTRIES_PER_PAGE])
    assert page.prev_before is None
    assert page.next_after == reports[REPORT_ENTRIES_PER_PAGE - 1].slug


async def test_queue_unknown_before(service: ReportService, calls: Calls) -> None:
    calls.report_id_for_cursor.return_value = None

    with pytest.raises(ReportNotFound) as raised:
        await service.queue(_holder(Grant.REPORTS), None, "nope1234")

    assert raised.value.slug == "nope1234"
    calls.list_open_items.assert_not_awaited()


async def test_open_count_passthrough(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    assert await service.open_count(_holder(Grant.REPORTS, Grant.COMMENT_REMOVE)) == 4

    calls.count_open_items.assert_awaited_once_with(
        session, see_removed_posts=False, see_removed_comments=True
    )


async def _approve(
    service: ReportService, actor: Viewer | None = None, comment_slug: str | None = None
) -> None:
    await service.approve(
        actor=actor or _holder(Grant.REPORTS),
        post_slug="abc12",
        comment_slug=comment_slug,
        origin=ORIGIN,
    )


async def test_approve(service: ReportService, session: MagicMock, calls: Calls) -> None:
    order = MagicMock()
    order.attach_mock(calls.close_open_reports, "close_open_reports")
    order.attach_mock(calls.record_mod_action, "record_mod_action")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")

    await _approve(service, comment_slug="k3x9qa")

    calls.get_post.assert_awaited_once_with(session, "abc12")
    calls.get_comment.assert_awaited_once_with(session, calls.get_post.return_value, "k3x9qa")
    assert order.mock_calls == [
        call.close_open_reports(
            session,
            post_id=None,
            comment_id=11,
            outcome=ReportOutcome.APPROVED,
            closed_by_id=8,
            at=ANY,
        ),
        call.record_mod_action(
            session,
            action=ModAction.REPORTS_APPROVED,
            actor_id=8,
            post_id=3,
            comment_id=11,
            details={"count": 3},
        ),
        call.record_audit_event(
            session,
            action=AuditAction.REPORTS_APPROVED,
            origin=ORIGIN,
            actor_id=8,
            target_user_id=AUTHOR_ID,
            details={"mod_action_id": 90},
        ),
        call.commit(),
    ]
    at = calls.close_open_reports.call_args.kwargs["at"]
    assert abs(datetime.now(UTC) - at) < timedelta(minutes=1)


async def test_approve_post(service: ReportService, session: MagicMock, calls: Calls) -> None:
    await _approve(service)

    calls.get_comment.assert_not_awaited()
    assert calls.close_open_reports.call_args.kwargs["post_id"] == 3
    assert calls.close_open_reports.call_args.kwargs["comment_id"] is None
    assert calls.record_mod_action.call_args.kwargs["comment_id"] is None
    assert calls.record_audit_event.call_args.kwargs["target_user_id"] == AUTHOR_ID
    session.commit.assert_awaited_once()


async def test_approve_nothing_open(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    calls.close_open_reports.return_value = 0

    await _approve(service)

    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_approve_needs_grant(service: ReportService, calls: Calls) -> None:
    with pytest.raises(NotAllowed):
        await _approve(service, actor=_holder(Grant.POST_REMOVE))

    calls.get_post.assert_not_awaited()


async def test_approve_unknown_item(service: ReportService, calls: Calls) -> None:
    calls.get_post.return_value = None
    with pytest.raises(PostNotFound):
        await _approve(service)

    calls.get_post.return_value = _post()
    calls.get_comment.return_value = None
    with pytest.raises(CommentNotFound):
        await _approve(service, comment_slug="k3x9qa")

    calls.close_open_reports.assert_not_awaited()


async def test_approve_unseen_item(service: ReportService, calls: Calls) -> None:
    calls.get_post.return_value = _post(removed_at=EARLIER)
    with pytest.raises(PostNotFound):
        await _approve(service)

    calls.get_comment.return_value = _comment(removed_at=EARLIER)
    with pytest.raises(CommentNotFound):
        await _approve(service, comment_slug="k3x9qa")

    calls.close_open_reports.assert_not_awaited()


async def test_approve_own_item_allowed(service: ReportService, calls: Calls) -> None:
    calls.get_post.return_value = _post(user_id=8)

    await _approve(service)

    calls.close_open_reports.assert_awaited_once()


async def test_approve_returns_item(service: ReportService, calls: Calls) -> None:
    actor = _holder(Grant.REPORTS)
    post = calls.get_post.return_value
    comment = calls.get_comment.return_value

    assert await service.approve(
        actor=actor, post_slug="abc12", comment_slug=None, origin=ORIGIN
    ) == (post, None)
    assert await service.approve(
        actor=actor, post_slug="abc12", comment_slug="k3x9qa", origin=ORIGIN
    ) == (post, comment)
    # nothing open: still the item
    calls.close_open_reports.return_value = 0
    assert await service.approve(
        actor=actor, post_slug="abc12", comment_slug=None, origin=ORIGIN
    ) == (post, None)


# reports on the item page


async def test_listing_reports_needs_grant(service: ReportService, calls: Calls) -> None:
    assert await service.listing_reports(None, [_post()]) == {}
    assert await service.listing_reports(_holder(Grant.POST_REMOVE), [_post()]) == {}

    calls.list_reports_for_posts.assert_not_awaited()
    calls.team_conversation_slugs_for_reports.assert_not_awaited()


async def test_listing_reports_groups_by_post(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    post = _post()
    other = _post(id=4, slug="def34")
    quiet = _post(id=5, slug="ghi56")
    calls.list_reports_for_posts.return_value = [
        _report(9, post=other),
        _report(8, post=post),
        _report(5, post=post, closed_at=EARLIER, outcome="approved"),
    ]
    calls.team_conversation_slugs_for_reports.return_value = {9: ["convaaaa"]}

    result = await service.listing_reports(_holder(Grant.REPORTS), [post, other, quiet])

    # one query for the whole page
    calls.list_reports_for_posts.assert_awaited_once_with(session, [3, 4, 5])
    calls.team_conversation_slugs_for_reports.assert_awaited_once_with(session, {9, 8, 5})
    # a post without reports is absent
    assert set(result) == {3, 4}
    assert [view.slug for view in result[3].open] == ["rep00008"]
    assert [view.slug for view in result[3].closed] == ["rep00005"]
    assert result[4].open[0].reply_slugs == ["convaaaa"]


async def test_listing_reports_hides_unseen(service: ReportService, calls: Calls) -> None:
    removed = _post(removed_at=EARLIER)

    assert await service.listing_reports(_holder(Grant.REPORTS), [removed]) == {}
    calls.list_reports_for_posts.assert_not_awaited()

    visible = _post(id=4, slug="def34")
    calls.list_reports_for_posts.return_value = [_report(8, post=visible)]
    result = await service.listing_reports(_holder(Grant.REPORTS), [removed, visible])

    calls.list_reports_for_posts.assert_awaited_once_with(ANY, [4])
    assert set(result) == {4}


async def test_item_reports_needs_grant(service: ReportService, calls: Calls) -> None:
    assert await service.item_reports(None, _post(), []) == {}
    assert await service.item_reports(_holder(Grant.POST_REMOVE), _post(), []) == {}

    calls.list_post_reports.assert_not_awaited()
    calls.team_conversation_slugs_for_reports.assert_not_awaited()


async def test_item_reports_reply_slugs(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    post = _post()
    comment = _comment()
    calls.list_post_reports.return_value = [
        _report(9, comment=comment),
        _report(8, post=post, closed_at=EARLIER, outcome="approved"),
        # on a comment not passed in: left out of the lookup
        _report(7, comment=_comment(id=12, slug="m4p2rt")),
    ]
    calls.team_conversation_slugs_for_reports.return_value = {9: ["convaaaa"], 8: ["convbbbb"]}

    result = await service.item_reports(_holder(Grant.REPORTS), post, [comment])

    calls.team_conversation_slugs_for_reports.assert_awaited_once_with(session, {9, 8})
    assert result["k3x9qa"].open[0].reply_slugs == ["convaaaa"]
    assert result["post"].closed[0].reply_slugs == ["convbbbb"]


async def test_item_reports_groups_by_item(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    post = _post()
    comment = _comment()
    other = _comment(id=12, slug="m4p2rt")
    calls.list_post_reports.return_value = [
        _report(9, comment=comment),
        _report(8, post=post),
        _report(6, comment=comment, closed_at=EARLIER, outcome="removed"),
        _report(5, post=post, closed_at=EARLIER, outcome="approved"),
    ]

    result = await service.item_reports(_holder(Grant.REPORTS), post, [comment, other])

    calls.list_post_reports.assert_awaited_once_with(session, 3)
    # a comment without reports is absent
    assert set(result) == {"post", "k3x9qa"}
    assert [view.slug for view in result["post"].open] == ["rep00008"]
    assert [view.slug for view in result["post"].closed] == ["rep00005"]
    assert result["post"].closed[0].outcome == "approved"
    assert [view.slug for view in result["k3x9qa"].open] == ["rep00009"]
    assert [view.slug for view in result["k3x9qa"].closed] == ["rep00006"]
    assert (result["k3x9qa"].total, result["k3x9qa"].open_count) == (2, 1)


async def test_item_reports_closed_only(service: ReportService, calls: Calls) -> None:
    post = _post()
    calls.list_post_reports.return_value = [
        _report(5, post=post, closed_at=EARLIER, outcome="removed")
    ]

    result = await service.item_reports(_holder(Grant.REPORTS), post, [])

    assert (result["post"].total, result["post"].open_count) == (1, 0)


async def test_item_reports_hides_unseen_removed(service: ReportService, calls: Calls) -> None:
    post = _post(removed_at=EARLIER)
    comment = _comment(removed_at=EARLIER)
    calls.list_post_reports.return_value = [
        _report(9, comment=comment),
        _report(8, post=post, closed_at=EARLIER, outcome="removed"),
    ]

    assert await service.item_reports(_holder(Grant.REPORTS), post, [comment]) == {}
    seen = await service.item_reports(
        _holder(Grant.REPORTS, Grant.POST_REMOVE, Grant.COMMENT_REMOVE), post, [comment]
    )
    assert set(seen) == {"post", "k3x9qa"}


async def test_item_reports_comment_not_listed(service: ReportService, calls: Calls) -> None:
    # a comment the thread pruned isn't passed in; its reports are left out
    post = _post()
    calls.list_post_reports.return_value = [_report(9, comment=_comment())]

    assert await service.item_reports(_holder(Grant.REPORTS), post, []) == {}


async def test_item_reports_deleted_for_admin(service: ReportService, calls: Calls) -> None:
    admin = Viewer(id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None)
    post = _post(deleted_at=EARLIER)
    comment = _comment(deleted_at=EARLIER)
    calls.list_post_reports.return_value = [
        _report(9, comment=comment, closed_at=EARLIER, outcome="deleted"),
        _report(8, post=post, closed_at=EARLIER, outcome="removed"),
    ]

    result = await service.item_reports(admin, post, [comment])

    assert set(result) == {"post", "k3x9qa"}
    assert result["k3x9qa"].closed[0].outcome == "deleted"
    # an admin sees reporters' names
    assert result["post"].closed[0].reporter_name == "user8"
    # the same deleted items, not to a holder who isn't an admin
    assert await service.item_reports(_holder(Grant.ALL), post, [comment]) == {}


async def test_item_reports_reporter_rule(service: ReportService, calls: Calls) -> None:
    post = _post()
    calls.list_post_reports.return_value = [
        _report(9, post=post, reporter_revealed_at=EARLIER),
        _report(8, post=post),
    ]

    result = await service.item_reports(_holder(Grant.REPORTS), post, [])

    assert [view.reporter_name for view in result["post"].open] == ["user9", "a user"]


async def test_item_reports_own_content(service: ReportService, calls: Calls) -> None:
    holder = _holder(Grant.REPORTS)
    post = _post(user_id=holder.id)
    comment = _comment(user_id=holder.id)
    calls.list_post_reports.return_value = [_report(9, comment=comment), _report(8, post=post)]

    result = await service.item_reports(holder, post, [comment])

    assert set(result) == {"post", "k3x9qa"}
    assert isinstance(result["post"], ItemReports)


EDITOR = _holder(Grant.REPORT_REASONS)


def _reason_logged(session: MagicMock, calls: Calls, action: ModAction, details: object) -> None:
    calls.record_mod_action.assert_awaited_once_with(
        session, action=action, actor_id=EDITOR.id, details=details
    )
    calls.record_audit_event.assert_called_once_with(
        session,
        action=AuditAction(action.value),
        origin=ORIGIN,
        actor_id=EDITOR.id,
        details={"mod_action_id": 90},
    )
    session.commit.assert_awaited_once()


def _reason_nothing_written(session: MagicMock, calls: Calls) -> None:
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_reasons(service: ReportService, session: MagicMock, calls: Calls) -> None:
    assert await service.reasons(EDITOR) == [SPAM, ABUSE]

    calls.list_reasons.assert_awaited_once_with(session, include_retired=True)


async def test_reasons_needs_grant(service: ReportService, calls: Calls) -> None:
    with pytest.raises(NotAllowed):
        await service.reasons(_holder(Grant.REPORTS))

    calls.list_reasons.assert_not_awaited()


async def test_add_reason(service: ReportService, session: MagicMock, calls: Calls) -> None:
    reason = await service.add_reason(
        actor=EDITOR, label="  Off topic ", description=" Not about anime ", origin=ORIGIN
    )

    assert reason is calls.create_reason.return_value
    calls.create_reason.assert_awaited_once_with(
        session, label="Off topic", description="Not about anime"
    )
    _reason_logged(session, calls, ModAction.REPORT_REASON_ADDED, {"label": "Off topic"})


async def test_add_reason_blank_description(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    await service.add_reason(actor=EDITOR, label="Off topic", description="  ", origin=ORIGIN)

    calls.create_reason.assert_awaited_once_with(session, label="Off topic", description=None)


@pytest.mark.parametrize(
    ("label", "description", "errors"),
    [
        ("  ", "", {"label": LABEL_BLANK}),
        ("x" * 101, "", {"label": LABEL_TOO_LONG}),
        ("a\tb", "", {"label": LABEL_CONTROL}),
        ("Off topic", "x" * 301, {"description": DESCRIPTION_TOO_LONG}),
        ("Off topic", "a\nb", {"description": DESCRIPTION_CONTROL}),
        ("", "x" * 301, {"label": LABEL_BLANK, "description": DESCRIPTION_TOO_LONG}),
    ],
)
async def test_add_reason_invalid(
    service: ReportService,
    session: MagicMock,
    calls: Calls,
    label: str,
    description: str,
    errors: dict[str, str],
) -> None:
    with pytest.raises(ReasonInvalid) as raised:
        await service.add_reason(
            actor=EDITOR, label=f" {label} ", description=description, origin=ORIGIN
        )

    assert raised.value.errors == errors
    assert raised.value.values == {"label": label.strip(), "description": description.strip()}
    calls.create_reason.assert_not_awaited()
    _reason_nothing_written(session, calls)


async def test_add_reason_at_limits(service: ReportService, calls: Calls) -> None:
    await service.add_reason(actor=EDITOR, label="x" * 100, description="y" * 300, origin=ORIGIN)

    calls.create_reason.assert_awaited_once()


async def test_add_reason_needs_grant(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(NotAllowed):
        await service.add_reason(
            actor=_holder(Grant.REPORTS), label="Off topic", description="", origin=ORIGIN
        )

    calls.create_reason.assert_not_awaited()
    _reason_nothing_written(session, calls)


async def test_edit_reason(service: ReportService, session: MagicMock, calls: Calls) -> None:
    reason = await service.edit_reason(
        actor=EDITOR, slug="OFFT", label=" Off-topic ", description="Elsewhere", origin=ORIGIN
    )

    assert reason is calls.get_reason.return_value
    assert reason.label == "Off-topic"
    assert reason.description == "Elsewhere"
    calls.get_reason.assert_awaited_once_with(session, "OFFT", lock=True)
    _reason_logged(session, calls, ModAction.REPORT_REASON_EDITED, {"label": "Off-topic"})


async def test_edit_reason_description_only(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    reason = await service.edit_reason(
        actor=EDITOR, slug="offt", label="Off topic", description="Elsewhere", origin=ORIGIN
    )

    assert reason.description == "Elsewhere"
    _reason_logged(session, calls, ModAction.REPORT_REASON_EDITED, {"label": "Off topic"})


async def test_edit_reason_unchanged(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    reason = await service.edit_reason(
        actor=EDITOR, slug="offt", label=" Off topic ", description=" ", origin=ORIGIN
    )

    assert reason is calls.get_reason.return_value
    _reason_nothing_written(session, calls)


async def test_edit_reason_retired_allowed(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    calls.get_reason.return_value.retired_at = EARLIER

    reason = await service.edit_reason(
        actor=EDITOR, slug="offt", label="Off-topic", description="", origin=ORIGIN
    )

    assert reason.label == "Off-topic"
    assert reason.retired_at == EARLIER
    session.commit.assert_awaited_once()


async def test_edit_reason_invalid(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ReasonInvalid) as raised:
        await service.edit_reason(
            actor=EDITOR, slug="offt", label=" ", description="", origin=ORIGIN
        )

    assert raised.value.errors == {"label": LABEL_BLANK}
    assert calls.get_reason.return_value.label == "Off topic"
    _reason_nothing_written(session, calls)


async def test_edit_reason_unknown(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    calls.get_reason.return_value = None

    with pytest.raises(ReportReasonNotFound):
        await service.edit_reason(
            actor=EDITOR, slug="nope", label="Off topic", description="", origin=ORIGIN
        )

    _reason_nothing_written(session, calls)


async def test_edit_reason_needs_grant(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(NotAllowed):
        await service.edit_reason(
            actor=_holder(Grant.REPORTS),
            slug="offt",
            label="Off-topic",
            description="",
            origin=ORIGIN,
        )

    calls.get_reason.assert_not_awaited()
    _reason_nothing_written(session, calls)


async def test_retire_reason(service: ReportService, session: MagicMock, calls: Calls) -> None:
    reason = await service.set_reason_retired(
        actor=EDITOR, slug="offt", retired=True, origin=ORIGIN
    )

    assert reason is calls.get_reason.return_value
    assert reason.retired_at is not None
    calls.get_reason.assert_awaited_once_with(session, "offt", lock=True)
    _reason_logged(session, calls, ModAction.REPORT_REASON_RETIRED, {"label": "Off topic"})


async def test_retire_reason_twice(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    calls.get_reason.return_value.retired_at = EARLIER

    reason = await service.set_reason_retired(
        actor=EDITOR, slug="offt", retired=True, origin=ORIGIN
    )

    assert reason.retired_at == EARLIER
    _reason_nothing_written(session, calls)


async def test_restore_reason(service: ReportService, session: MagicMock, calls: Calls) -> None:
    calls.get_reason.return_value.retired_at = EARLIER

    reason = await service.set_reason_retired(
        actor=EDITOR, slug="offt", retired=False, origin=ORIGIN
    )

    assert reason.retired_at is None
    _reason_logged(session, calls, ModAction.REPORT_REASON_RESTORED, {"label": "Off topic"})


async def test_restore_active_reason(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    await service.set_reason_retired(actor=EDITOR, slug="offt", retired=False, origin=ORIGIN)

    _reason_nothing_written(session, calls)


async def test_retire_reason_unknown(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    calls.get_reason.return_value = None

    with pytest.raises(ReportReasonNotFound):
        await service.set_reason_retired(actor=EDITOR, slug="nope", retired=True, origin=ORIGIN)

    _reason_nothing_written(session, calls)


async def test_retire_reason_needs_grant(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(NotAllowed):
        await service.set_reason_retired(
            actor=_holder(Grant.REPORTS), slug="offt", retired=True, origin=ORIGIN
        )

    calls.get_reason.assert_not_awaited()
    _reason_nothing_written(session, calls)


def _three_reasons() -> list[ReportReason]:
    return [
        ReportReason(id=1, slug="spam", label="Spam", position=1),
        ReportReason(id=2, slug="abus", label="Abuse", position=2, retired_at=EARLIER),
        ReportReason(id=3, slug="offt", label="Off topic", position=3),
    ]


async def test_move_reason_up(service: ReportService, session: MagicMock, calls: Calls) -> None:
    calls.list_reasons.return_value = reasons = _three_reasons()

    await service.move_reason(actor=EDITOR, slug="OFFT", up=True, origin=ORIGIN)

    # the retired neighbour counts
    assert [reason.position for reason in reasons] == [1, 3, 2]
    calls.list_reasons.assert_awaited_once_with(session, include_retired=True, lock=True)
    _reason_logged(
        session,
        calls,
        ModAction.REPORT_REASON_EDITED,
        {"label": "Off topic", "moved": "up"},
    )


async def test_move_reason_down(service: ReportService, session: MagicMock, calls: Calls) -> None:
    calls.list_reasons.return_value = reasons = _three_reasons()

    await service.move_reason(actor=EDITOR, slug="spam", up=False, origin=ORIGIN)

    assert [reason.position for reason in reasons] == [2, 1, 3]
    _reason_logged(
        session, calls, ModAction.REPORT_REASON_EDITED, {"label": "Spam", "moved": "down"}
    )


@pytest.mark.parametrize(("slug", "up"), [("spam", True), ("offt", False)])
async def test_move_reason_at_end(
    service: ReportService, session: MagicMock, calls: Calls, slug: str, up: bool
) -> None:
    calls.list_reasons.return_value = reasons = _three_reasons()

    await service.move_reason(actor=EDITOR, slug=slug, up=up, origin=ORIGIN)

    assert [reason.position for reason in reasons] == [1, 2, 3]
    _reason_nothing_written(session, calls)


async def test_move_reason_unknown(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    calls.list_reasons.return_value = _three_reasons()

    with pytest.raises(ReportReasonNotFound):
        await service.move_reason(actor=EDITOR, slug="nope", up=True, origin=ORIGIN)

    _reason_nothing_written(session, calls)


async def test_move_reason_needs_grant(
    service: ReportService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(NotAllowed):
        await service.move_reason(actor=_holder(Grant.REPORTS), slug="offt", up=True, origin=ORIGIN)

    calls.list_reasons.assert_not_awaited()
    _reason_nothing_written(session, calls)
