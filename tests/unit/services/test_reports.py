from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY, MagicMock, call

import pytest

# asyncpg doesn't include py.typed
from asyncpg.exceptions import UniqueViolationError  # type: ignore[import-untyped]
from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError

from endless_moe.config import Settings
from endless_moe.data.comments import CommentNotFound
from endless_moe.data.posts import PostNotFound
from endless_moe.data.rate_limits import RateLimited, rate_limit_key
from endless_moe.data.reports import OpenItem, ReportNotFound, ReportReasonNotFound
from endless_moe.errors import Banned, NotAllowed
from endless_moe.models import Comment, Post, Report, ReportReason
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.mod_action import ModAction, ModActionEntry
from endless_moe.models.report import ReportOutcome
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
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
from tests.unit.builders import make_comment, make_post, make_user, make_viewer
from tests.unit.mocks import patch_calls

ORIGIN = Origin(ip="203.0.113.5", user_agent="Browser")
EARLIER = datetime(2026, 11, 17, tzinfo=UTC)
NOW = datetime(2026, 11, 20, tzinfo=UTC)
AUTHOR_ID = 7
REPORTER = make_viewer(id=8)
HOLDER = make_viewer(Grant.REPORTS, id=8)
EDITOR = make_viewer(Grant.REPORT_REASONS, id=8)
ADMIN = make_viewer(id=1, is_admin=True)
LIMIT_KEY = rate_limit_key("report", "8")
SPAM = ReportReason(id=1, slug="spam", label="Spam", position=1)
ABUSE = ReportReason(id=2, slug="abus", label="Harassment or abuse", position=2)
ILLEGAL = ReportReason(id=3, slug="ille", label="Illegal content", position=3)


def _unique_violation(constraint: str) -> IntegrityError:
    # matches the asyncpg dialect: driver exception at .orig.__cause__, not .orig
    cause = UniqueViolationError("duplicate key value violates unique constraint")
    cause.constraint_name = constraint
    wrapper = Exception("wrapped by the asyncpg dialect")
    wrapper.__cause__ = cause
    return IntegrityError("INSERT ...", {}, wrapper)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        reports_module,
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
    author = make_user(id=AUTHOR_ID)
    post = make_post(id=3, user=author)
    calls.get_post.return_value = post
    calls.get_comment.return_value = make_comment(id=11, post=post, user=author)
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
def service(session: MagicMock, redis: Redis) -> ReportService:
    return ReportService(session, redis, Settings(database_url="", redis_url=""))


# reporting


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


def _nothing_written(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.create_report.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()


async def test_form_reasons(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    assert await service.form_reasons() == [SPAM, ABUSE]

    calls.list_reasons.assert_awaited_once_with(session, include_retired=False)


async def test_submit_post(
    service: ReportService, session: MagicMock, redis: Redis, calls: SimpleNamespace
) -> None:
    order = MagicMock()
    order.attach_mock(calls.create_report, "create_report")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")
    order.attach_mock(calls.count_attempt, "count_attempt")

    assert await _submit(service) is calls.create_report.return_value

    calls.get_post.assert_awaited_once_with(session, "abc12", lock=True)
    calls.has_open_report.assert_awaited_once_with(
        session, reporter_id=8, post_id=3, comment_id=None
    )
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


async def test_submit_reasons_and_text(
    service: ReportService, session: MagicMock, redis: Redis, calls: SimpleNamespace
) -> None:
    report = await _submit(
        service, comment_slug="k3x9qa", reason_slugs=["ABUS", "spam"], text="  rude  "
    )

    assert report is calls.create_report.return_value
    # only the reported item's row is locked
    calls.get_post.assert_awaited_once_with(session, "abc12")
    calls.get_comment.assert_awaited_once_with(
        session, calls.get_post.return_value, "k3x9qa", lock=True
    )
    calls.create_report.assert_awaited_once_with(
        session, reporter_id=8, post_id=None, comment_id=11, text="rude", reasons=[ABUSE, SPAM]
    )
    calls.count_attempt.assert_awaited_once_with(redis, LIMIT_KEY)


async def test_submit_text_only(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    await _submit(service, reason_slugs=[], text="off topic")

    calls.create_report.assert_awaited_once_with(
        session, reporter_id=8, post_id=3, comment_id=None, text="off topic", reasons=[]
    )


async def test_submit_reasons_only(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    # a repeated slug counts once
    await _submit(service, reason_slugs=["spam", "spam"])

    calls.create_report.assert_awaited_once_with(
        session, reporter_id=8, post_id=3, comment_id=None, text=None, reasons=[SPAM]
    )


@pytest.mark.parametrize("comment_slug", [None, "k3x9qa"])
async def test_submit_banned(
    service: ReportService, session: MagicMock, calls: SimpleNamespace, comment_slug: str | None
) -> None:
    with pytest.raises(Banned):
        await _submit(service, viewer=make_viewer(id=8, banned=True), comment_slug=comment_slug)

    calls.get_post.assert_not_awaited()
    calls.get_comment.assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("reason_slugs", "text", "errors", "offered"),
    [
        ([], "   ", {"form": NEEDS_REASON_OR_TEXT}, []),
        (["spam"], "x" * 501, {"text": "Details may be at most 500 characters."}, ["spam"]),
        (
            ["spam"],
            "a\nb",
            {"text": "Details can't contain line breaks or control characters."},
            ["spam"],
        ),
        # both errors at once
        (
            ["zzzz"],
            "x" * 501,
            {"form": REASON_UNAVAILABLE, "text": "Details may be at most 500 characters."},
            [],
        ),
    ],
    ids=["empty", "text_too_long", "text_control_character", "unknown_reason"],
)
async def test_submit_invalid(
    service: ReportService,
    session: MagicMock,
    calls: SimpleNamespace,
    reason_slugs: list[str],
    text: str,
    errors: dict[str, str],
    offered: list[str],
) -> None:
    with pytest.raises(ReportInvalid) as info:
        await _submit(service, reason_slugs=reason_slugs, text=text)

    assert info.value.errors == errors
    assert info.value.values == {"text": text.strip(), "reasons": offered}
    _nothing_written(session, calls)


async def test_submit_retired_reason(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    # retired while the form was open: no longer among the offered reasons
    calls.list_reasons.return_value = [ABUSE]

    with pytest.raises(ReportInvalid) as info:
        await _submit(service, reason_slugs=["spam", "abus"], text="x")

    assert info.value.errors == {"form": REASON_UNAVAILABLE}
    assert info.value.values == {"text": "x", "reasons": ["abus"]}
    _nothing_written(session, calls)


@pytest.mark.parametrize("comment_slug", [None, "k3x9qa"])
async def test_submit_own_content(
    service: ReportService, session: MagicMock, calls: SimpleNamespace, comment_slug: str | None
) -> None:
    with pytest.raises(NotAllowed):
        await _submit(service, viewer=make_viewer(id=AUTHOR_ID), comment_slug=comment_slug)

    calls.attempt_count.assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("comment_slug", "read", "error"),
    [(None, "get_post", PostNotFound), ("k3x9qa", "get_comment", CommentNotFound)],
    ids=["post", "comment"],
)
async def test_submit_unknown_item(
    service: ReportService,
    session: MagicMock,
    calls: SimpleNamespace,
    comment_slug: str | None,
    read: str,
    error: type[Exception],
) -> None:
    getattr(calls, read).return_value = None

    with pytest.raises(error):
        await _submit(service, comment_slug=comment_slug)

    calls.attempt_count.assert_not_awaited()
    _nothing_written(session, calls)


async def test_submit_comment_unknown_post(service: ReportService, calls: SimpleNamespace) -> None:
    calls.get_post.return_value = None

    with pytest.raises(PostNotFound):
        await _submit(service, comment_slug="k3x9qa")

    calls.get_comment.assert_not_awaited()


@pytest.mark.parametrize(
    ("comment_slug", "error"),
    [(None, PostNotFound), ("k3x9qa", CommentNotFound)],
    ids=["post", "comment"],
)
@pytest.mark.parametrize(
    ("hidden", "viewer"),
    [("deleted_at", REPORTER), ("deleted_at", ADMIN), ("removed_at", REPORTER)],
    ids=["deleted", "deleted_admin", "removed"],
)
async def test_submit_unseen_item(
    service: ReportService,
    session: MagicMock,
    calls: SimpleNamespace,
    comment_slug: str | None,
    error: type[Exception],
    hidden: str,
    viewer: Viewer,
) -> None:
    setattr(calls.get_post.return_value, hidden, EARLIER)
    setattr(calls.get_comment.return_value, hidden, EARLIER)

    with pytest.raises(error):
        await _submit(service, viewer=viewer, comment_slug=comment_slug)

    calls.attempt_count.assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("comment_slug", "grant"),
    [(None, Grant.POST_REMOVE), ("k3x9qa", Grant.COMMENT_REMOVE)],
    ids=["post", "comment"],
)
async def test_submit_seen_removed(
    service: ReportService, calls: SimpleNamespace, comment_slug: str | None, grant: Grant
) -> None:
    calls.get_post.return_value.removed_at = EARLIER
    calls.get_comment.return_value.removed_at = EARLIER

    await _submit(service, viewer=make_viewer(grant, id=8), comment_slug=comment_slug)

    calls.create_report.assert_awaited_once()


async def test_submit_comment_under_removed_post(
    service: ReportService, calls: SimpleNamespace
) -> None:
    # only the comment's own state counts
    calls.get_post.return_value = make_post(removed_at=EARLIER, deleted_at=EARLIER)

    await _submit(service, comment_slug="k3x9qa")

    calls.create_report.assert_awaited_once()


@pytest.mark.parametrize(
    ("comment_slug", "post_id", "comment_id"),
    [(None, 3, None), ("k3x9qa", None, 11)],
    ids=["post", "comment"],
)
async def test_submit_duplicate_open(
    service: ReportService,
    session: MagicMock,
    calls: SimpleNamespace,
    comment_slug: str | None,
    post_id: int | None,
    comment_id: int | None,
) -> None:
    calls.has_open_report.return_value = True

    with pytest.raises(ReportInvalid) as info:
        await _submit(service, comment_slug=comment_slug, text="x")

    assert info.value.errors == {"form": ALREADY_REPORTED}
    assert info.value.values == {"text": "x", "reasons": ["spam"]}
    calls.has_open_report.assert_awaited_once_with(
        session, reporter_id=8, post_id=post_id, comment_id=comment_id
    )
    _nothing_written(session, calls)


async def test_submit_unique_violation(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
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


async def test_submit_other_integrity_error(service: ReportService, calls: SimpleNamespace) -> None:
    calls.create_report.side_effect = _unique_violation("reports_pkey")

    with pytest.raises(IntegrityError):
        await _submit(service)


async def test_submit_rate_limited(
    service: ReportService, session: MagicMock, redis: Redis, calls: SimpleNamespace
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


async def test_submit_below_limit(service: ReportService, calls: SimpleNamespace) -> None:
    calls.attempt_count.return_value = 99

    await _submit(service)

    calls.create_report.assert_awaited_once()


# the report queue


def _report(report_id: int, **values: Any) -> Report:
    """
    Return an open report for spam by "user<id>"; `post_id` and `comment_id` follow `post` and
    `comment`.
    """
    post, comment = values.get("post"), values.get("comment")
    defaults: dict[str, Any] = {
        "slug": f"rep{report_id:05d}",
        "created_at": NOW,
        "reporter": make_user(id=20 + report_id, username=f"user{report_id}"),
        "post": None,
        "post_id": post.id if post else None,
        "comment": None,
        "comment_id": comment.id if comment else None,
        "reasons": [SPAM],
    }
    return Report(id=report_id, **(defaults | values))


def _item(report: Report) -> OpenItem:
    return OpenItem(report.post_id, report.comment_id, report.id, report.slug)


async def test_queue_needs_grant(service: ReportService, calls: SimpleNamespace) -> None:
    with pytest.raises(NotAllowed):
        await service.queue(make_viewer(Grant.MODMAIL, id=8), None, None)

    calls.list_open_items.assert_not_awaited()


async def test_queue_groups_by_item(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(id=3, text="post", text_html="<p>post</p>")
    comment = make_comment(id=11, post=post, text_html="<p>comment</p>")
    on_comment = [_report(9, comment=comment), _report(5, comment=comment)]
    on_post = [_report(7, post=post)]
    items = [_item(on_comment[0]), _item(on_post[0])]
    calls.list_open_items.return_value = items
    # newest first, across items
    calls.list_item_reports.return_value = [on_comment[0], on_post[0], on_comment[1]]

    page = await service.queue(HOLDER, None, None)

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


async def test_queue_renders_live(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(slug="abc12", text="post", text_html=None)
    comment = make_comment(slug="k3x9qa", post=post, text="comment", text_html=None)
    reports = [_report(9, comment=comment), _report(7, post=post)]
    calls.list_open_items.return_value = [_item(report) for report in reports]
    calls.list_item_reports.return_value = reports
    calls.render_markdown.side_effect = ["<p>c</p>", "<p>p</p>"]

    page = await service.queue(HOLDER, None, None)

    assert [entry.content_html for entry in page.entries] == ["<p>c</p>", "<p>p</p>"]
    # group paths load once
    calls.list_group_paths.assert_awaited_once_with(session)
    assert calls.render_markdown.call_args_list == [
        call("comment", "comment-k3x9qa", {"anime"}),
        call("post", "post-abc12", {"anime"}),
    ]


async def test_queue_post_without_text(service: ReportService, calls: SimpleNamespace) -> None:
    report = _report(7, post=make_post(text=None, text_html=None))
    calls.list_open_items.return_value = [_item(report)]
    calls.list_item_reports.return_value = [report]

    page = await service.queue(HOLDER, None, None)

    assert page.entries[0].content_html is None
    calls.render_markdown.assert_not_called()


async def test_queue_reason_counts(
    service: ReportService, calls: SimpleNamespace, post: Post
) -> None:
    reports = [
        _report(9, post=post, reasons=[ILLEGAL, SPAM]),
        _report(8, post=post, reasons=[SPAM]),
        _report(7, post=post, reasons=[]),
        # closed reports don't count
        _report(6, post=post, reasons=[ABUSE, SPAM], closed_at=EARLIER, outcome="approved"),
    ]
    calls.list_open_items.return_value = [_item(reports[0])]
    calls.list_item_reports.return_value = reports

    page = await service.queue(HOLDER, None, None)

    # in the form's order
    assert page.entries[0].reason_counts == [("Spam", 2), ("Illegal content", 1)]
    assert page.entries[0].open[0].reasons == ["Illegal content", "Spam"]


async def test_queue_closed_under_reopened_item(
    service: ReportService, session: MagicMock, calls: SimpleNamespace, post: Post
) -> None:
    reports = [
        _report(9, post=post),
        _report(4, post=post, closed_at=EARLIER, outcome="approved", text="old"),
    ]
    calls.list_open_items.return_value = [_item(reports[0])]
    calls.list_item_reports.return_value = reports
    calls.team_conversation_slugs_for_reports.return_value = {9: ["convaaaa", "convbbbb"]}

    entry = (await service.queue(HOLDER, None, None)).entries[0]

    calls.team_conversation_slugs_for_reports.assert_awaited_once_with(session, {9, 4})
    assert [view.slug for view in entry.open] == ["rep00009"]
    assert entry.open[0].reply_slugs == ["convaaaa", "convbbbb"]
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


@pytest.mark.parametrize(
    ("viewer", "revealed_at", "deleted_at", "name", "linked"),
    [
        (HOLDER, None, None, "a user", False),
        (HOLDER, EARLIER, None, "user9", True),
        (ADMIN, None, None, "user9", True),
        # "[deleted]" where the name would show
        (HOLDER, EARLIER, EARLIER, "[deleted]", False),
        (HOLDER, None, EARLIER, "a user", False),
    ],
    ids=["hidden", "revealed", "admin", "revealed_deleted", "hidden_deleted"],
)
async def test_queue_reporter_name(
    service: ReportService,
    calls: SimpleNamespace,
    post: Post,
    viewer: Viewer,
    revealed_at: datetime | None,
    deleted_at: datetime | None,
    name: str,
    linked: bool,
) -> None:
    reporter = make_user(id=29, username="user9", deleted_at=deleted_at)
    report = _report(9, post=post, reporter=reporter, reporter_revealed_at=revealed_at)
    calls.list_open_items.return_value = [_item(report)]
    calls.list_item_reports.return_value = [report]

    view = (await service.queue(viewer, None, None)).entries[0].open[0]

    assert (view.reporter_name, view.reporter_linked) == (name, linked)


@pytest.mark.parametrize(
    ("viewer", "fields"),
    [
        (HOLDER, {"removed_at": EARLIER}),
        (make_viewer(Grant.REPORTS, Grant.POST_REMOVE, id=8), {"deleted_at": EARLIER}),
    ],
    ids=["removed", "deleted"],
)
async def test_queue_comment_under_hidden_post(
    service: ReportService, calls: SimpleNamespace, viewer: Viewer, fields: dict[str, Any]
) -> None:
    comment = make_comment(post=make_post(**fields), text_html="<p>comment</p>")
    report = _report(9, comment=comment)
    calls.list_open_items.return_value = [_item(report)]
    calls.list_item_reports.return_value = [report]

    entry = (await service.queue(viewer, None, None)).entries[0]

    assert not entry.post_visible
    assert entry.content_html == "<p>comment</p>"


@pytest.mark.parametrize(
    ("grant", "see_removed_posts", "see_removed_comments"),
    [(Grant.POST_REMOVE, True, False), (Grant.COMMENT_REMOVE, False, True)],
    ids=["posts", "comments"],
)
async def test_queue_passes_removal_sight(
    service: ReportService,
    session: MagicMock,
    calls: SimpleNamespace,
    grant: Grant,
    see_removed_posts: bool,
    see_removed_comments: bool,
) -> None:
    await service.queue(make_viewer(Grant.REPORTS, grant, id=8), None, None)

    calls.list_open_items.assert_awaited_once_with(
        session,
        see_removed_posts=see_removed_posts,
        see_removed_comments=see_removed_comments,
        limit=REPORT_ENTRIES_PER_PAGE + 1,
        after_id=None,
        before_id=None,
    )


def _queue_reports(count: int) -> list[Report]:
    """`count` reports, newest first, each on its own post."""
    return [_report(100 - n, post=make_post(id=n + 1)) for n in range(count)]


async def test_queue_next_after(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    reports = _queue_reports(REPORT_ENTRIES_PER_PAGE + 1)
    calls.list_open_items.return_value = [_item(report) for report in reports]
    calls.list_item_reports.return_value = reports[:REPORT_ENTRIES_PER_PAGE]

    page = await service.queue(HOLDER, "rep00200", None)

    calls.report_id_for_cursor.assert_awaited_once_with(session, "rep00200")
    assert calls.list_open_items.call_args.kwargs["after_id"] == 50
    calls.list_item_reports.assert_awaited_once_with(
        session, [_item(report) for report in reports[:REPORT_ENTRIES_PER_PAGE]]
    )
    assert len(page.entries) == REPORT_ENTRIES_PER_PAGE
    assert page.next_after == reports[REPORT_ENTRIES_PER_PAGE - 1].slug


async def test_queue_after_sets_prev(service: ReportService, calls: SimpleNamespace) -> None:
    reports = _queue_reports(2)
    calls.list_open_items.return_value = [_item(report) for report in reports]
    calls.list_item_reports.return_value = reports

    page = await service.queue(HOLDER, "rep00200", None)

    assert page.next_after is None
    assert page.prev_before == reports[0].slug


async def test_queue_before(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    reports = _queue_reports(REPORT_ENTRIES_PER_PAGE + 1)
    calls.list_open_items.return_value = [_item(report) for report in reports]
    calls.list_item_reports.return_value = reports[1:]

    page = await service.queue(HOLDER, None, "rep00050")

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
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    reports = _queue_reports(REPORT_ENTRIES_PER_PAGE + 1)
    first_page = [_item(report) for report in reports]
    calls.list_open_items.side_effect = [first_page[:2], first_page]
    calls.list_item_reports.return_value = reports[:REPORT_ENTRIES_PER_PAGE]

    page = await service.queue(
        make_viewer(Grant.REPORTS, Grant.POST_REMOVE, id=8), None, "rep00050"
    )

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


@pytest.mark.parametrize(
    ("after", "before"), [("nope1234", None), (None, "nope1234")], ids=["after", "before"]
)
async def test_queue_unknown_cursor(
    service: ReportService, calls: SimpleNamespace, after: str | None, before: str | None
) -> None:
    calls.report_id_for_cursor.return_value = None

    with pytest.raises(ReportNotFound) as raised:
        await service.queue(HOLDER, after, before)

    assert raised.value.slug == "nope1234"
    calls.list_open_items.assert_not_awaited()


async def test_open_count_passthrough(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    assert await service.open_count(make_viewer(Grant.REPORTS, Grant.COMMENT_REMOVE, id=8)) == 4

    calls.count_open_items.assert_awaited_once_with(
        session, see_removed_posts=False, see_removed_comments=True
    )


# approving


async def _approve(
    service: ReportService, *, actor: Viewer = HOLDER, comment_slug: str | None = None
) -> tuple[Post, Comment | None]:
    return await service.approve(
        actor=actor, post_slug="abc12", comment_slug=comment_slug, origin=ORIGIN
    )


async def test_approve(service: ReportService, session: MagicMock, calls: SimpleNamespace) -> None:
    post = calls.get_post.return_value
    order = MagicMock()
    order.attach_mock(calls.close_open_reports, "close_open_reports")
    order.attach_mock(calls.record_mod_action, "record_mod_action")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")

    approved = await _approve(service, comment_slug="k3x9qa")

    assert approved == (post, calls.get_comment.return_value)
    calls.get_post.assert_awaited_once_with(session, "abc12")
    calls.get_comment.assert_awaited_once_with(session, post, "k3x9qa")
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


async def test_approve_post(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    assert await _approve(service) == (calls.get_post.return_value, None)

    calls.get_comment.assert_not_awaited()
    assert calls.close_open_reports.call_args.kwargs["post_id"] == 3
    assert calls.close_open_reports.call_args.kwargs["comment_id"] is None
    assert calls.record_mod_action.call_args.kwargs["comment_id"] is None
    assert calls.record_audit_event.call_args.kwargs["target_user_id"] == AUTHOR_ID
    session.commit.assert_awaited_once()


async def test_approve_nothing_open(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.close_open_reports.return_value = 0

    assert await _approve(service) == (calls.get_post.return_value, None)

    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_approve_needs_grant(service: ReportService, calls: SimpleNamespace) -> None:
    with pytest.raises(NotAllowed):
        await _approve(service, actor=make_viewer(Grant.POST_REMOVE, id=8))

    calls.get_post.assert_not_awaited()


@pytest.mark.parametrize(
    ("comment_slug", "read", "error"),
    [(None, "get_post", PostNotFound), ("k3x9qa", "get_comment", CommentNotFound)],
    ids=["post", "comment"],
)
async def test_approve_unknown_item(
    service: ReportService,
    calls: SimpleNamespace,
    comment_slug: str | None,
    read: str,
    error: type[Exception],
) -> None:
    getattr(calls, read).return_value = None

    with pytest.raises(error):
        await _approve(service, comment_slug=comment_slug)

    calls.close_open_reports.assert_not_awaited()


@pytest.mark.parametrize(
    ("comment_slug", "error"),
    [(None, PostNotFound), ("k3x9qa", CommentNotFound)],
    ids=["post", "comment"],
)
async def test_approve_unseen_item(
    service: ReportService, calls: SimpleNamespace, comment_slug: str | None, error: type[Exception]
) -> None:
    calls.get_post.return_value.removed_at = EARLIER
    calls.get_comment.return_value.removed_at = EARLIER

    with pytest.raises(error):
        await _approve(service, comment_slug=comment_slug)

    calls.close_open_reports.assert_not_awaited()


async def test_approve_own_item_allowed(service: ReportService, calls: SimpleNamespace) -> None:
    calls.get_post.return_value = make_post(user=make_user(id=8))

    await _approve(service)

    calls.close_open_reports.assert_awaited_once()


# reports on the item page and listings


@pytest.mark.parametrize("viewer", [None, make_viewer(Grant.POST_REMOVE, id=8)])
async def test_listing_reports_needs_grant(
    service: ReportService, calls: SimpleNamespace, post: Post, viewer: Viewer | None
) -> None:
    assert await service.listing_reports(viewer, [post]) == {}

    calls.list_reports_for_posts.assert_not_awaited()
    calls.team_conversation_slugs_for_reports.assert_not_awaited()


async def test_listing_reports_groups_by_post(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post, other, quiet = make_post(id=3), make_post(id=4), make_post(id=5)
    calls.list_reports_for_posts.return_value = [
        _report(9, post=other),
        _report(8, post=post),
        _report(5, post=post, closed_at=EARLIER, outcome="approved"),
    ]
    calls.team_conversation_slugs_for_reports.return_value = {9: ["convaaaa"]}

    result = await service.listing_reports(HOLDER, [post, other, quiet])

    # one query for the whole page
    calls.list_reports_for_posts.assert_awaited_once_with(session, [3, 4, 5])
    calls.team_conversation_slugs_for_reports.assert_awaited_once_with(session, {9, 8, 5})
    # a post without reports is absent
    assert set(result) == {3, 4}
    assert [view.slug for view in result[3].open] == ["rep00008"]
    assert [view.slug for view in result[3].closed] == ["rep00005"]
    assert result[4].open[0].reply_slugs == ["convaaaa"]


async def test_listing_reports_all_unseen(service: ReportService, calls: SimpleNamespace) -> None:
    assert await service.listing_reports(HOLDER, [make_post(removed_at=EARLIER)]) == {}

    calls.list_reports_for_posts.assert_not_awaited()


async def test_listing_reports_hides_unseen(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    removed = make_post(id=3, removed_at=EARLIER)
    visible = make_post(id=4)
    calls.list_reports_for_posts.return_value = [_report(8, post=visible)]

    result = await service.listing_reports(HOLDER, [removed, visible])

    calls.list_reports_for_posts.assert_awaited_once_with(session, [4])
    assert set(result) == {4}


@pytest.mark.parametrize("viewer", [None, make_viewer(Grant.POST_REMOVE, id=8)])
async def test_item_reports_needs_grant(
    service: ReportService, calls: SimpleNamespace, post: Post, viewer: Viewer | None
) -> None:
    assert await service.item_reports(viewer, post, []) == {}

    calls.list_post_reports.assert_not_awaited()
    calls.team_conversation_slugs_for_reports.assert_not_awaited()


async def test_item_reports_groups_by_item(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(id=3)
    comment = make_comment(id=11, slug="k3x9qa", post=post)
    quiet = make_comment(id=12, slug="m4p2rt", post=post)
    # the thread pruned it, so it isn't passed in
    pruned = make_comment(id=13, slug="w8y2bn", post=post)
    calls.list_post_reports.return_value = [
        _report(9, comment=comment),
        _report(8, post=post),
        _report(7, comment=pruned),
        _report(6, comment=comment, closed_at=EARLIER, outcome="removed"),
        _report(5, post=post, closed_at=EARLIER, outcome="approved"),
    ]
    calls.team_conversation_slugs_for_reports.return_value = {9: ["convaaaa"], 5: ["convbbbb"]}

    result = await service.item_reports(HOLDER, post, [comment, quiet])

    calls.list_post_reports.assert_awaited_once_with(session, 3)
    calls.team_conversation_slugs_for_reports.assert_awaited_once_with(session, {9, 8, 6, 5})
    # a comment without reports is absent
    assert set(result) == {"post", "k3x9qa"}
    assert [view.slug for view in result["post"].open] == ["rep00008"]
    assert [view.slug for view in result["post"].closed] == ["rep00005"]
    assert result["post"].closed[0].outcome == "approved"
    assert result["post"].closed[0].reply_slugs == ["convbbbb"]
    assert [view.slug for view in result["k3x9qa"].open] == ["rep00009"]
    assert [view.slug for view in result["k3x9qa"].closed] == ["rep00006"]
    assert result["k3x9qa"].open[0].reply_slugs == ["convaaaa"]
    assert (result["k3x9qa"].total, result["k3x9qa"].open_count) == (2, 1)


async def test_item_reports_closed_only(
    service: ReportService, calls: SimpleNamespace, post: Post
) -> None:
    calls.list_post_reports.return_value = [
        _report(5, post=post, closed_at=EARLIER, outcome="removed")
    ]

    result = await service.item_reports(HOLDER, post, [])

    assert (result["post"].total, result["post"].open_count) == (1, 0)


@pytest.mark.parametrize(
    ("viewer", "hidden", "shown"),
    [
        (HOLDER, "removed_at", set()),
        (
            make_viewer(Grant.REPORTS, Grant.POST_REMOVE, Grant.COMMENT_REMOVE, id=8),
            "removed_at",
            {"post", "k3x9qa"},
        ),
        # deleted items show only to admins
        (make_viewer(Grant.ALL, id=8), "deleted_at", set()),
    ],
    ids=["removed", "removed_with_grants", "deleted"],
)
async def test_item_reports_hidden_items(
    service: ReportService, calls: SimpleNamespace, viewer: Viewer, hidden: str, shown: set[str]
) -> None:
    post = make_post()
    comment = make_comment(slug="k3x9qa", post=post)
    setattr(post, hidden, EARLIER)
    setattr(comment, hidden, EARLIER)
    calls.list_post_reports.return_value = [
        _report(9, comment=comment),
        _report(8, post=post, closed_at=EARLIER, outcome="removed"),
    ]

    assert set(await service.item_reports(viewer, post, [comment])) == shown


async def test_item_reports_deleted_for_admin(
    service: ReportService, calls: SimpleNamespace
) -> None:
    post = make_post(deleted_at=EARLIER)
    comment = make_comment(slug="k3x9qa", post=post, deleted_at=EARLIER)
    calls.list_post_reports.return_value = [
        _report(9, comment=comment, closed_at=EARLIER, outcome="deleted"),
        _report(8, post=post, closed_at=EARLIER, outcome="removed"),
    ]

    result = await service.item_reports(ADMIN, post, [comment])

    assert set(result) == {"post", "k3x9qa"}
    assert result["k3x9qa"].closed[0].outcome == "deleted"
    # an admin sees reporters' names
    assert result["post"].closed[0].reporter_name == "user8"


async def test_item_reports_reporter_rule(
    service: ReportService, calls: SimpleNamespace, post: Post
) -> None:
    calls.list_post_reports.return_value = [
        _report(9, post=post, reporter_revealed_at=EARLIER),
        _report(8, post=post),
    ]

    result = await service.item_reports(HOLDER, post, [])

    assert [view.reporter_name for view in result["post"].open] == ["user9", "a user"]


async def test_item_reports_own_content(service: ReportService, calls: SimpleNamespace) -> None:
    holder = make_user(id=8)
    post = make_post(user=holder)
    comment = make_comment(slug="k3x9qa", post=post, user=holder)
    calls.list_post_reports.return_value = [_report(9, comment=comment), _report(8, post=post)]

    result = await service.item_reports(HOLDER, post, [comment])

    assert set(result) == {"post", "k3x9qa"}
    assert isinstance(result["post"], ItemReports)


# report reasons


def _reason_logged(
    session: MagicMock, calls: SimpleNamespace, action: ModAction, details: object
) -> None:
    calls.record_mod_action.assert_awaited_once_with(
        session, action=action, actor_id=8, details=details
    )
    calls.record_audit_event.assert_called_once_with(
        session,
        action=AuditAction(action.value),
        origin=ORIGIN,
        actor_id=8,
        details={"mod_action_id": 90},
    )
    session.commit.assert_awaited_once()


def _reason_nothing_written(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


def _three_reasons() -> list[ReportReason]:
    return [
        ReportReason(id=1, slug="spam", label="Spam", position=1),
        ReportReason(id=2, slug="abus", label="Abuse", position=2, retired_at=EARLIER),
        ReportReason(id=3, slug="offt", label="Off topic", position=3),
    ]


@pytest.mark.parametrize(
    ("method", "arguments"),
    [
        ("reasons", {}),
        ("add_reason", {"label": "Off topic", "description": "", "origin": ORIGIN}),
        (
            "edit_reason",
            {"slug": "offt", "label": "Off-topic", "description": "", "origin": ORIGIN},
        ),
        ("set_reason_retired", {"slug": "offt", "retired": True, "origin": ORIGIN}),
        ("move_reason", {"slug": "offt", "up": True, "origin": ORIGIN}),
    ],
    ids=["list", "add", "edit", "retire", "move"],
)
async def test_reason_routes_need_grant(
    service: ReportService,
    session: MagicMock,
    calls: SimpleNamespace,
    method: str,
    arguments: dict[str, Any],
) -> None:
    with pytest.raises(NotAllowed):
        await getattr(service, method)(actor=HOLDER, **arguments)

    calls.list_reasons.assert_not_awaited()
    calls.get_reason.assert_not_awaited()
    calls.create_reason.assert_not_awaited()
    _reason_nothing_written(session, calls)


@pytest.mark.parametrize(
    ("method", "arguments"),
    [
        ("edit_reason", {"label": "Off topic", "description": ""}),
        ("set_reason_retired", {"retired": True}),
        ("move_reason", {"up": True}),
    ],
    ids=["edit", "retire", "move"],
)
async def test_reason_unknown(
    service: ReportService,
    session: MagicMock,
    calls: SimpleNamespace,
    method: str,
    arguments: dict[str, Any],
) -> None:
    calls.get_reason.return_value = None
    calls.list_reasons.return_value = _three_reasons()

    with pytest.raises(ReportReasonNotFound):
        await getattr(service, method)(actor=EDITOR, slug="nope", origin=ORIGIN, **arguments)

    _reason_nothing_written(session, calls)


async def test_reasons(service: ReportService, session: MagicMock, calls: SimpleNamespace) -> None:
    assert await service.reasons(EDITOR) == [SPAM, ABUSE]

    calls.list_reasons.assert_awaited_once_with(session, include_retired=True)


async def test_add_reason(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    reason = await service.add_reason(
        actor=EDITOR, label="  Off topic ", description=" Not about anime ", origin=ORIGIN
    )

    assert reason is calls.create_reason.return_value
    calls.create_reason.assert_awaited_once_with(
        session, label="Off topic", description="Not about anime"
    )
    _reason_logged(session, calls, ModAction.REPORT_REASON_ADDED, {"label": "Off topic"})


async def test_add_reason_blank_description(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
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
    calls: SimpleNamespace,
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


async def test_add_reason_at_limits(service: ReportService, calls: SimpleNamespace) -> None:
    await service.add_reason(actor=EDITOR, label="x" * 100, description="y" * 300, origin=ORIGIN)

    calls.create_reason.assert_awaited_once()


async def test_edit_reason(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    reason = await service.edit_reason(
        actor=EDITOR, slug="OFFT", label=" Off-topic ", description="Elsewhere", origin=ORIGIN
    )

    assert reason is calls.get_reason.return_value
    assert reason.label == "Off-topic"
    assert reason.description == "Elsewhere"
    calls.get_reason.assert_awaited_once_with(session, "OFFT", lock=True)
    _reason_logged(session, calls, ModAction.REPORT_REASON_EDITED, {"label": "Off-topic"})


async def test_edit_reason_description_only(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    reason = await service.edit_reason(
        actor=EDITOR, slug="offt", label="Off topic", description="Elsewhere", origin=ORIGIN
    )

    assert reason.description == "Elsewhere"
    _reason_logged(session, calls, ModAction.REPORT_REASON_EDITED, {"label": "Off topic"})


async def test_edit_reason_unchanged(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    reason = await service.edit_reason(
        actor=EDITOR, slug="offt", label=" Off topic ", description=" ", origin=ORIGIN
    )

    assert reason is calls.get_reason.return_value
    _reason_nothing_written(session, calls)


async def test_edit_reason_retired_allowed(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_reason.return_value.retired_at = EARLIER

    reason = await service.edit_reason(
        actor=EDITOR, slug="offt", label="Off-topic", description="", origin=ORIGIN
    )

    assert reason.label == "Off-topic"
    assert reason.retired_at == EARLIER
    session.commit.assert_awaited_once()


async def test_edit_reason_invalid(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    with pytest.raises(ReasonInvalid) as raised:
        await service.edit_reason(
            actor=EDITOR, slug="offt", label=" ", description="", origin=ORIGIN
        )

    assert raised.value.errors == {"label": LABEL_BLANK}
    assert calls.get_reason.return_value.label == "Off topic"
    _reason_nothing_written(session, calls)


async def test_retire_reason(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    reason = await service.set_reason_retired(
        actor=EDITOR, slug="offt", retired=True, origin=ORIGIN
    )

    assert reason is calls.get_reason.return_value
    assert reason.retired_at is not None
    calls.get_reason.assert_awaited_once_with(session, "offt", lock=True)
    _reason_logged(session, calls, ModAction.REPORT_REASON_RETIRED, {"label": "Off topic"})


async def test_restore_reason(
    service: ReportService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_reason.return_value.retired_at = EARLIER

    reason = await service.set_reason_retired(
        actor=EDITOR, slug="offt", retired=False, origin=ORIGIN
    )

    assert reason.retired_at is None
    _reason_logged(session, calls, ModAction.REPORT_REASON_RESTORED, {"label": "Off topic"})


@pytest.mark.parametrize(
    ("retired", "retired_at"), [(True, EARLIER), (False, None)], ids=["retired", "active"]
)
async def test_set_reason_retired_unchanged(
    service: ReportService,
    session: MagicMock,
    calls: SimpleNamespace,
    retired: bool,
    retired_at: datetime | None,
) -> None:
    calls.get_reason.return_value.retired_at = retired_at

    reason = await service.set_reason_retired(
        actor=EDITOR, slug="offt", retired=retired, origin=ORIGIN
    )

    assert reason.retired_at == retired_at
    _reason_nothing_written(session, calls)


@pytest.mark.parametrize(
    ("slug", "up", "positions", "details"),
    [
        # the retired neighbour counts
        ("OFFT", True, [1, 3, 2], {"label": "Off topic", "moved": "up"}),
        ("spam", False, [2, 1, 3], {"label": "Spam", "moved": "down"}),
    ],
    ids=["up", "down"],
)
async def test_move_reason(
    service: ReportService,
    session: MagicMock,
    calls: SimpleNamespace,
    slug: str,
    up: bool,
    positions: list[int],
    details: dict[str, str],
) -> None:
    calls.list_reasons.return_value = reasons = _three_reasons()

    await service.move_reason(actor=EDITOR, slug=slug, up=up, origin=ORIGIN)

    assert [reason.position for reason in reasons] == positions
    calls.list_reasons.assert_awaited_once_with(session, include_retired=True, lock=True)
    _reason_logged(session, calls, ModAction.REPORT_REASON_EDITED, details)


@pytest.mark.parametrize(("slug", "up"), [("spam", True), ("offt", False)])
async def test_move_reason_at_end(
    service: ReportService, session: MagicMock, calls: SimpleNamespace, slug: str, up: bool
) -> None:
    calls.list_reasons.return_value = reasons = _three_reasons()

    await service.move_reason(actor=EDITOR, slug=slug, up=up, origin=ORIGIN)

    assert [reason.position for reason in reasons] == [1, 2, 3]
    _reason_nothing_written(session, calls)
