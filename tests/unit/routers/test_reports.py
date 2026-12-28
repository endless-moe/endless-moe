"""The report routes in routers/item_actions.py and the Report control on the post page."""

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.comments import CommentNotFound
from endless_moe.data.posts import PostNotFound
from endless_moe.data.rate_limits import RateLimited
from endless_moe.errors import Banned, NotAllowed
from endless_moe.models import Post, Report, ReportReason
from endless_moe.models.audit_event import Origin
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.reports import ALREADY_REPORTED, ItemReports, ReportInvalid, ReportView
from tests.unit.builders import make_comment, make_post, make_thread, make_user, make_viewer
from tests.unit.routers.pages import (
    BOOKMARKS_BACK,
    HTMX,
    LISTING_BACK,
    ORIGIN,
    comments_section,
    post_article,
    referer,
)

POST_URL = "/~anime/abc123/report"
COMMENT_URL = "/~anime/abc123/comments/k3x9qa/report"
LISTING = referer("/~anime?sort=new")
POST_PAGE = referer("/~anime/abc123")
EARLIER = datetime(2026, 11, 17, tzinfo=UTC)
SPAM = ReportReason(id=1, slug="spam", label="Spam", position=1)
SPOILERS = ReportReason(
    id=2, slug="spoi", label="Untagged spoilers", description="Not tagged as such", position=2
)


@pytest.fixture
def reasons(report_service: MagicMock) -> list[ReportReason]:
    report_service.form_reasons.return_value = [SPAM, SPOILERS]
    report_service.submit.return_value = Report(id=41, slug="rep12345")
    return [SPAM, SPOILERS]


@pytest.mark.parametrize("url", [POST_URL, COMMENT_URL])
def test_report_logged_out(client: TestClient, report_service: MagicMock, url: str) -> None:
    response = client.post(url, data={"text": "x"})

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    report_service.submit.assert_not_awaited()


def test_report_post_calls_service(
    client: TestClient, report_service: MagicMock, post: Post, logged_in: Viewer, reasons: object
) -> None:
    client.post(
        "/~other/ABC123/report",
        data={"reasons": ["spam", "spoi"], "text": "bad"},
        headers={"user-agent": "UA"},
    )

    # found by slug only; the group in the URL is ignored
    report_service.submit.assert_awaited_once_with(
        actor=logged_in,
        post_slug="ABC123",
        comment_slug=None,
        reason_slugs=["spam", "spoi"],
        text="bad",
        origin=Origin("testclient", "UA"),
    )


def test_report_comment_calls_service(
    client: TestClient, report_service: MagicMock, post: Post, logged_in: Viewer, reasons: object
) -> None:
    client.post(COMMENT_URL, data={})

    report_service.submit.assert_awaited_once_with(
        actor=logged_in,
        post_slug="abc123",
        comment_slug="k3x9qa",
        reason_slugs=[],
        text="",
        origin=ORIGIN,
    )


def test_control_lists_reasons(
    client: TestClient, post: Post, logged_in: Viewer, reasons: object
) -> None:
    article = post_article(client.get(post.url_path).text)

    assert '<details class="report-control" name="actions-post">' in article
    assert "<summary>Report</summary>" in article
    assert 'action="/~anime/abc123/report#report-form-post"' in article
    assert 'hx-post="/~anime/abc123/report"' in article
    assert '<legend class="form-label">Reasons</legend>' in article
    spam = article.index('<label for="report-reason-post-spam">Spam</label>')
    spoilers = article.index('<label for="report-reason-post-spoi">Untagged spoilers</label>')
    assert spam < spoilers
    assert 'name="reasons" type="checkbox" value="spam">' in article
    assert 'aria-describedby="report-reason-post-spoi-hint"' in article
    assert '<p class="form-hint" id="report-reason-post-spoi-hint">Not tagged as such</p>' in (
        article
    )
    assert 'id="report-text-post" name="text" type="text" maxlength="500"' in article
    assert " checked" not in article


def test_form_without_reasons(client: TestClient, post: Post, logged_in: Viewer) -> None:
    article = post_article(client.get(post.url_path).text)

    assert 'id="report-form-post"' in article
    assert "<fieldset" not in article
    assert 'id="report-text-post"' in article


def test_render_post_reasons_logged_out(
    client: TestClient, report_service: MagicMock, post: Post
) -> None:
    text = client.get(post.url_path).text

    assert "report-control" not in text
    report_service.form_reasons.assert_not_awaited()


def test_control_absent_for_banned(
    client: TestClient,
    report_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    banned: Viewer,
    reasons: object,
) -> None:
    comment_service.thread.return_value = make_thread(make_comment(id=1, slug="other1"))

    text = client.get(post.url_path).text

    assert "report-control" not in text
    report_service.form_reasons.assert_not_awaited()


@pytest.mark.parametrize("url", [POST_URL, COMMENT_URL])
@pytest.mark.parametrize("headers", [{}, HTMX])
def test_report_banned(
    client: TestClient,
    report_service: MagicMock,
    post: Post,
    banned: Viewer,
    url: str,
    headers: dict[str, str],
) -> None:
    report_service.submit.side_effect = Banned

    response = client.post(url, data={"text": "x"}, headers=headers)

    assert response.status_code == 403
    assert '<h1 class="heading-main">Account banned</h1>' in response.text


def test_control_absent_on_own_post(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, reasons: object
) -> None:
    post = make_post(user=make_user(id=logged_in.id))
    post_service.post.return_value = post

    assert "report-control" not in client.get(post.url_path).text


def test_control_absent_on_deleted_post(
    client: TestClient, post_service: MagicMock, admin: Viewer, reasons: object
) -> None:
    # an admin sees a deleted post
    post = make_post(deleted_at=EARLIER)
    post_service.post.return_value = post

    assert "report-form-post" not in client.get(post.url_path).text


def test_control_on_removed_post_for_holder(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    reasons: object,
) -> None:
    log_in(make_viewer(Grant.POST_REMOVE))
    post = make_post(removed_at=EARLIER, removed_by=make_user(id=8))
    post_service.post.return_value = post

    assert 'id="report-form-post"' in client.get(post.url_path).text


def test_control_on_comments(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer, reasons: object
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(id=1, slug="other1"),
        make_comment(id=2, slug="own123", user=make_user(id=logged_in.id)),
        make_comment(id=3, slug="dele11", deleted_at=EARLIER),
        make_comment(id=4, slug="remo11", removed_at=EARLIER),
        hidden={3, 4},
    )

    page = client.get(post.url_path).text

    section = comments_section(page)
    assert '<details class="report-control" name="actions-other1">' in section
    assert 'action="/~anime/abc123/comments/other1/report#report-form-other1"' in section
    assert 'id="report-reason-other1-spam"' in section
    for slug in ("own123", "dele11", "remo11"):
        assert f"report-form-{slug}" not in section
    # the service returns {} for a non-holder whatever the item's reports; the page has the
    # plain control
    assert "<summary>Report</summary>" in page
    assert "<summary>Report (" not in page
    assert "report-count-open" not in page
    assert "report-list" not in page
    assert "item-approve" not in page


def test_ids_unique(
    client: TestClient, comment_service: MagicMock, post: Post, logged_in: Viewer, reasons: object
) -> None:
    # not the post's author either, so the post has a Report control too
    comment_service.thread.return_value = make_thread(
        make_comment(id=1, slug="other1"), make_comment(id=2, slug="other2")
    )

    ids = re.findall(r'\sid="([^"]+)"', client.get(post.url_path).text)

    assert len(ids) == len(set(ids))
    assert {"report-form-post", "report-form-other1", "report-form-other2"} <= set(ids)


@pytest.mark.parametrize(
    ("path", "status_code"), [("comments", 201), ("comments/other2/edit", 200)]
)
def test_comment_fragments_without_report_control(
    client: TestClient,
    comment_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    reasons: object,
    path: str,
    status_code: int,
) -> None:
    comment = make_comment(slug="other2")
    comment_service.submit.return_value = comment
    comment_service.edit_comment.return_value = comment

    response = client.post(f"/~anime/abc123/{path}", data={"text": "Hi"}, headers=HTMX)

    assert response.status_code == status_code
    assert "report-control" not in response.text


def test_post_article_fragment_without_report_control(
    client: TestClient, post_service: MagicMock, logged_in: Viewer, reasons: object
) -> None:
    post_service.edit_post.return_value = make_post(text="words")

    response = client.post("/~anime/abc123/edit", data={"text": "words"}, headers=HTMX)

    assert response.status_code == 200
    assert "report-control" not in response.text


def test_report_comment_sent_htmx(
    client: TestClient, post: Post, logged_in: Viewer, reasons: object
) -> None:
    response = client.post(COMMENT_URL, data={"reasons": "spam"}, headers=HTMX)

    assert response.status_code == 200
    assert response.text.strip() == (
        '<p id="report-form-k3x9qa" class="report-sent" role="status">Report sent.</p>'
    )


@pytest.mark.parametrize("headers", [{}, POST_PAGE])
def test_report_comment_sent(
    client: TestClient,
    comment_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    reasons: object,
    headers: dict[str, str],
) -> None:
    comment_service.thread.return_value = make_thread(
        make_comment(id=1, slug="k3x9qa"), make_comment(id=2, slug="other2")
    )

    response = client.post(
        "/~anime/abc123/comments/K3X9QA/report", data={"reasons": "spam"}, headers=headers
    )

    assert response.status_code == 200
    section = comments_section(response.text)
    assert '<details class="report-control" name="actions-k3x9qa" open>' in section
    assert (
        '<p id="report-form-k3x9qa" class="report-sent" role="status">Report sent.</p>' in section
    )
    assert '<details class="report-control" name="actions-other2">' in section
    # the post's control stays closed with its form
    assert '<details class="report-control" name="actions-post">' in response.text


@pytest.mark.parametrize("error", [None, ReportInvalid({"text": "", "reasons": []}, {"form": "x"})])
def test_report_post_gone(
    client: TestClient,
    report_service: MagicMock,
    post_service: MagicMock,
    logged_in: Viewer,
    error: Exception | None,
) -> None:
    # deleted and purged between the report, sent or refused, and the page render
    report_service.submit.side_effect = error
    post_service.post.return_value = None

    assert client.post(POST_URL, data={"text": "bad"}).status_code == 404


def test_report_invalid_htmx(
    client: TestClient, report_service: MagicMock, post: Post, logged_in: Viewer, reasons: object
) -> None:
    report_service.submit.side_effect = ReportInvalid(
        {"text": "x" * 501, "reasons": ["spoi"]}, {"text": "Details may be at most 500 characters."}
    )

    response = client.post(COMMENT_URL, data={"reasons": "spoi", "text": "x" * 501}, headers=HTMX)

    assert response.status_code == 422
    text = response.text
    assert text.lstrip().startswith('<form id="report-form-k3x9qa"')
    assert f'action="{COMMENT_URL}#report-form-k3x9qa"' in text
    assert f'hx-post="{COMMENT_URL}"' in text
    assert 'value="spoi" aria-describedby="report-reason-k3x9qa-spoi-hint" checked>' in text
    assert 'value="spam">' in text
    assert f'value="{"x" * 501}"' in text
    assert 'aria-invalid="true"' in text
    assert (
        '<p class="form-error" id="report-text-error-k3x9qa">'
        "Details may be at most 500 characters.</p>"
    ) in text
    assert "<html" not in text


def test_report_invalid(
    client: TestClient,
    report_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    reasons: object,
) -> None:
    comment_service.thread.return_value = make_thread(make_comment(id=1, slug="k3x9qa"))
    report_service.submit.side_effect = ReportInvalid(
        {"text": "again", "reasons": ["spam"]}, {"form": ALREADY_REPORTED}
    )

    response = client.post(COMMENT_URL, data={"reasons": "spam", "text": "again"})

    assert response.status_code == 422
    section = comments_section(response.text)
    assert '<details class="report-control" name="actions-k3x9qa" open>' in section
    assert '<p class="form-error" role="alert">You already reported this.</p>' in section
    assert (
        'id="report-reason-k3x9qa-spam" name="reasons" type="checkbox" value="spam" checked>'
        in (section)
    )
    assert 'value="again"' in section
    # the post's control isn't the target
    assert '<details class="report-control" name="actions-post">' in response.text


def test_report_invalid_post(
    client: TestClient, report_service: MagicMock, post: Post, logged_in: Viewer, reasons: object
) -> None:
    report_service.submit.side_effect = ReportInvalid(
        {"text": "", "reasons": []}, {"form": "Choose a reason or describe the problem."}
    )

    response = client.post(POST_URL, data={})

    assert response.status_code == 422
    article = post_article(response.text)
    assert '<details class="report-control" name="actions-post" open>' in article
    assert "Choose a reason or describe the problem." in article


def test_report_rate_limited_htmx(
    client: TestClient, report_service: MagicMock, post: Post, logged_in: Viewer, reasons: object
) -> None:
    report_service.submit.side_effect = RateLimited(timedelta(minutes=20))

    response = client.post(POST_URL, data={"reasons": "SPAM", "text": "bad"}, headers=HTMX)

    assert response.status_code == 429
    assert response.headers["retry-after"] == "1200"
    text = response.text
    assert text.lstrip().startswith('<form id="report-form-post"')
    assert "Too many attempts. Try again in 20 minutes." in text
    assert 'value="spam" checked>' in text
    assert 'value="bad"' in text


def test_report_rate_limited(
    client: TestClient, report_service: MagicMock, post: Post, logged_in: Viewer, reasons: object
) -> None:
    report_service.submit.side_effect = RateLimited(timedelta(minutes=1))

    response = client.post(POST_URL, data={"text": "bad"})

    assert response.status_code == 429
    assert response.headers["retry-after"] == "60"
    article = post_article(response.text)
    assert '<details class="report-control" name="actions-post" open>' in article
    assert "Too many attempts. Try again in 1 minute." in article
    assert 'value="bad"' in article


@pytest.mark.parametrize(
    ("error", "status_code"),
    [
        (NotAllowed("own"), 403),
        (PostNotFound("abc123"), 404),
        (CommentNotFound("k3x9qa"), 404),
    ],
)
def test_report_refused(
    client: TestClient,
    report_service: MagicMock,
    logged_in: Viewer,
    error: Exception,
    status_code: int,
) -> None:
    report_service.submit.side_effect = error

    assert client.post(COMMENT_URL, data={"text": "x"}).status_code == status_code


# reports on the item, for holders of the reports grant


def _history(
    open_count: int, closed_count: int, reply_slugs: list[str] | None = None
) -> ItemReports:
    def view(n: int, outcome: str | None) -> ReportView:
        return ReportView(
            slug=f"rep{n:05d}",
            created_at=EARLIER,
            reasons=["Spam"],
            text=f"report text {n}",
            reporter_name="a user",
            reporter_linked=False,
            outcome=outcome,
            closed_at=EARLIER if outcome else None,
            reply_slugs=reply_slugs or [],
        )

    return ItemReports(
        open=[view(n, None) for n in range(open_count)],
        closed=[view(100 + n, "removed") for n in range(closed_count)],
    )


@pytest.mark.parametrize(
    ("reports", "summary"),
    [
        ({}, "<summary>Report</summary>"),
        ({"post": _history(0, 3)}, "<summary>Report (3)</summary>"),
        (
            {"post": _history(2, 1)},
            '<summary>Report <span class="report-count-open">(3, 2 open)</span></summary>',
        ),
    ],
)
def test_item_reports_summary(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    report_service: MagicMock,
    post: Post,
    reasons: object,
    reports: dict[str, ItemReports],
    summary: str,
) -> None:
    holder = log_in(make_viewer(Grant.REPORTS))
    report_service.item_reports.return_value = reports

    article = post_article(client.get(post.url_path).text)

    assert summary in article
    report_service.item_reports.assert_awaited_once_with(holder, post, [])


def test_item_reports_open_and_approve(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    report_service: MagicMock,
    post: Post,
    reasons: object,
) -> None:
    log_in(make_viewer(Grant.REPORTS))
    report_service.item_reports.return_value = {"post": _history(2, 1)}

    article = post_article(client.get(post.url_path).text)

    assert '<p class="report-text">report text 0</p>' in article
    assert (
        '<form id="item-approve-post" class="item-approve" method="post"'
        ' action="/mod/reports/item/abc123/approve">'
    ) in article
    # Approve reads the post page out of Referer
    assert 'name="back"' not in article
    assert "<summary>Earlier reports (1)</summary>" in article
    assert '<span class="report-outcome">removed</span>' in article
    # the holder isn't the author: the form is there too, after the reports
    assert article.index("item-approve-post") < article.index('id="report-form-post"')


@pytest.mark.parametrize(
    ("viewer", "replies", "conversations"),
    [(make_viewer(Grant.REPORTS, Grant.MODMAIL), 1, 2), (make_viewer(Grant.REPORTS), 0, 0)],
)
def test_item_reports_reply_links(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    report_service: MagicMock,
    post: Post,
    reasons: object,
    viewer: Viewer,
    replies: int,
    conversations: int,
) -> None:
    log_in(viewer)
    report_service.item_reports.return_value = {"post": _history(1, 1, ["convaaaa"])}

    article = post_article(client.get(post.url_path).text)

    # Reply on the open report only; conversations on both
    assert article.count('<a href="/mod/reports/reply/rep00000">Reply</a>') == replies
    assert article.count("/mod/reports/reply/") == replies
    assert article.count('<a href="/mod/mail/convaaaa">Conversation</a>') == conversations
    assert article.count("/mod/mail/") == conversations


def test_item_reports_closed_no_approve(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    report_service: MagicMock,
    post: Post,
    reasons: object,
) -> None:
    log_in(make_viewer(Grant.REPORTS))
    report_service.item_reports.return_value = {"post": _history(0, 2)}

    article = post_article(client.get(post.url_path).text)

    assert "item-approve" not in article
    assert "<summary>Earlier reports (2)</summary>" in article


def test_item_reports_own_post_no_form(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    post_service: MagicMock,
    report_service: MagicMock,
    reasons: object,
) -> None:
    holder = log_in(make_viewer(Grant.REPORTS))
    post = make_post(user=make_user(id=holder.id))
    post_service.post.return_value = post
    report_service.item_reports.return_value = {"post": _history(1, 0)}

    article = post_article(client.get(post.url_path).text)

    assert '<summary>Report <span class="report-count-open">(1, 1 open)</span></summary>' in article
    assert "item-approve-post" in article
    assert "report-form-post" not in article


def test_item_reports_deleted_post_no_form(
    client: TestClient,
    post_service: MagicMock,
    report_service: MagicMock,
    admin: Viewer,
    reasons: object,
) -> None:
    post = make_post(deleted_at=EARLIER)
    post_service.post.return_value = post
    report_service.item_reports.return_value = {"post": _history(0, 1)}

    article = post_article(client.get(post.url_path).text)

    assert "<summary>Report (1)</summary>" in article
    assert "report-form-post" not in article


def test_item_reports_on_comments(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    report_service: MagicMock,
    post: Post,
    reasons: object,
) -> None:
    holder = log_in(make_viewer(Grant.REPORTS))
    comments = [
        make_comment(id=1, slug="other1"),
        make_comment(id=2, slug="own123", user=make_user(id=holder.id)),
    ]
    comment_service.thread.return_value = make_thread(*comments)
    report_service.item_reports.return_value = {
        "other1": _history(1, 0),
        "own123": _history(0, 1),
    }

    section = comments_section(client.get(post.url_path).text)

    report_service.item_reports.assert_awaited_once_with(holder, post, comments)
    assert '<summary>Report <span class="report-count-open">(1, 1 open)</span></summary>' in section
    assert 'action="/mod/reports/item/abc123/other1/approve"' in section
    assert 'id="report-form-other1"' in section
    # own comment: the reports without the form
    assert "<summary>Report (1)</summary>" in section
    assert "report-form-own123" not in section


def test_item_reports_ids_unique(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    comment_service: MagicMock,
    report_service: MagicMock,
    post: Post,
    reasons: object,
) -> None:
    log_in(make_viewer(Grant.REPORTS))
    comment_service.thread.return_value = make_thread(
        make_comment(id=1, slug="other1"), make_comment(id=2, slug="other2")
    )
    report_service.item_reports.return_value = {
        "post": _history(1, 1),
        "other1": _history(1, 1),
        "other2": _history(1, 1),
    }

    ids = re.findall(r'\sid="([^"]+)"', client.get(post.url_path).text)

    assert len(ids) == len(set(ids))
    assert {"item-approve-post", "item-approve-other1", "item-approve-other2"} <= set(ids)


def test_item_reports_fragments_empty(
    client: TestClient,
    comment_service: MagicMock,
    report_service: MagicMock,
    post: Post,
    log_in: Callable[[Viewer], Viewer],
    reasons: object,
) -> None:
    log_in(make_viewer(Grant.REPORTS))
    comment_service.edit_comment.return_value = make_comment(id=2, slug="other2")

    edited = client.post("/~anime/abc123/comments/other2/edit", data={"text": "Hi"}, headers=HTMX)

    assert edited.status_code == 200
    assert "report-control" not in edited.text
    report_service.item_reports.assert_not_awaited()


@pytest.mark.parametrize(
    ("path", "location"),
    [
        ("/~anime?sort=new", "/~anime?sort=new"),
        # an unknown query parameter is dropped
        ("/?sort=new&utm=x", "/?sort=new"),
    ],
)
def test_report_post_sent_origin_listing(
    client: TestClient,
    report_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    reasons: object,
    path: str,
    location: str,
) -> None:
    response = client.post(POST_URL, data={"text": "bad"}, headers=referer(path))

    assert response.status_code == 303
    assert response.headers["location"] == location
    report_service.submit.assert_awaited_once()


@pytest.mark.parametrize(
    "headers",
    [
        {},
        POST_PAGE,
        {"referer": "http://evil.example/~anime"},
        {"referer": "https://testserver/~anime"},
        referer("/~anime?sort=junk"),
    ],
)
def test_report_post_sent(
    client: TestClient,
    post: Post,
    logged_in: Viewer,
    reasons: object,
    headers: dict[str, str],
) -> None:
    response = client.post(POST_URL, data={"text": "bad"}, headers=headers)

    assert response.status_code == 200
    article = post_article(response.text)
    assert '<details class="report-control" name="actions-post" open>' in article
    assert "Report sent." in article


def test_report_post_sent_crafted_back(
    client: TestClient, post: Post, logged_in: Viewer, reasons: object
) -> None:
    # an invalid back gives no origin, not the Referer's
    response = client.post(
        POST_URL, data={"text": "bad", "back": "//evil.example"}, headers=LISTING
    )

    assert response.status_code == 200
    assert "Report sent." in post_article(response.text)


@pytest.mark.parametrize(("headers", "suffix"), [(LISTING, "post-abc123"), (POST_PAGE, "post")])
def test_report_post_sent_htmx_origin(
    client: TestClient,
    post: Post,
    logged_in: Viewer,
    reasons: object,
    headers: dict[str, str],
    suffix: str,
) -> None:
    response = client.post("/~anime/ABC123/report", data={"text": "bad"}, headers=HTMX | headers)

    assert response.status_code == 200
    assert "hx-retarget" not in response.headers
    assert response.text.strip() == (
        f'<p id="report-form-{suffix}" class="report-sent" role="status">Report sent.</p>'
    )


def test_report_invalid_origin_listing_renders_post(
    client: TestClient, report_service: MagicMock, post: Post, logged_in: Viewer, reasons: object
) -> None:
    report_service.submit.side_effect = ReportInvalid(
        {"text": "", "reasons": []}, {"form": "Choose a reason or describe the problem."}
    )

    response = client.post(POST_URL, data={}, headers=LISTING)

    # the post page: the listing has no room for the error
    assert response.status_code == 422
    article = post_article(response.text)
    assert '<details class="report-control" name="actions-post" open>' in article
    assert "Choose a reason or describe the problem." in article
    # a resubmit's Referer is this page's URL; the form carries the listing instead
    assert '<input type="hidden" name="back" value="/~anime?sort=new">' in article


def test_report_resubmit_with_back_returns_to_listing(
    client: TestClient, post: Post, logged_in: Viewer, reasons: object
) -> None:
    response = client.post(
        POST_URL,
        data={"text": "bad", "back": "/~anime?sort=new"},
        headers=referer(POST_URL),
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/~anime?sort=new"


@pytest.mark.parametrize("back", [LISTING_BACK, BOOKMARKS_BACK])
def test_report_post_invalid_htmx_origin_listing(
    client: TestClient,
    report_service: MagicMock,
    post: Post,
    logged_in: Viewer,
    reasons: object,
    back: str,
) -> None:
    report_service.submit.side_effect = ReportInvalid(
        {"text": "", "reasons": []}, {"form": "Choose a reason or describe the problem."}
    )

    response = client.post(POST_URL, data={}, headers=HTMX | referer(back))

    assert response.status_code == 422
    assert response.text.lstrip().startswith('<form id="report-form-post-abc123"')
    # swapped into the listing, whose URL stays the Referer
    assert 'name="back"' not in response.text


def test_report_comment_sent_origin_reports(
    client: TestClient, post: Post, logged_in: Viewer, reasons: object
) -> None:
    response = client.post(
        COMMENT_URL,
        data={"reasons": "spam"},
        headers=referer("/mod/reports?after=abc123"),
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports?after=abc123"
