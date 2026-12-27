"""The report routes in routers/item_actions.py and the Report control on the post page."""

from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.comments import CommentNotFound
from endless_moe.data.posts import PostNotFound
from endless_moe.data.rate_limits import RateLimited
from endless_moe.errors import Banned, NotAllowed
from endless_moe.models import Comment, Post, Report, ReportReason, User
from endless_moe.models.audit_event import Origin
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.comment_tree import build_tree, flatten_tree
from endless_moe.services.comments import Thread
from endless_moe.services.reports import ALREADY_REPORTED, ItemReports, ReportInvalid, ReportView

COMMENTER = User(id=8, username="Commenter")
REPORTER = User(id=9, username="Reporter")
REPORTER_VIEWER = Viewer(id=9, username="Reporter", is_admin=False, grants=frozenset(), ban=None)
POST_URL = "/~anime/abc123/report"
COMMENT_URL = "/~anime/abc123/comments/k3x9qa/report"
HTMX = {"HX-Request": "true"}
EARLIER = datetime(2026, 11, 17, tzinfo=UTC)
SPAM = ReportReason(id=1, slug="spam", label="Spam", position=1)
SPOILERS = ReportReason(
    id=2, slug="spoi", label="Untagged spoilers", description="Not tagged as such", position=2
)


def _comment(id: int, slug: str, *, user: User = COMMENTER, **values: object) -> Comment:
    comment = Comment(
        id=id,
        slug=slug,
        user_id=user.id,
        text="x",
        text_html="<p>x</p>",
        tags=[],
        created_at=datetime(2026, 10, 18, 13, 0, tzinfo=UTC),
        user=user,
    )
    for name, value in values.items():
        setattr(comment, name, value)
    return comment


def _thread(comments: list[Comment]) -> Thread:
    # deleted and removed comments are hidden, as for a viewer without the grants
    roots = build_tree(
        comments,
        {c.id: None if c.deleted_at or c.removed_at else c.text_html or "" for c in comments},
    )
    return Thread(None, flatten_tree(roots), len(comments))


class _Ids(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.ids.extend(value for name, value in attrs if name == "id" and value)


def _log_in(client: TestClient, auth: MagicMock, viewer: Viewer = REPORTER_VIEWER) -> Viewer:
    client.cookies.set("session", "token")
    auth.current_user.return_value = viewer
    return viewer


def _holder(*grants: Grant) -> Viewer:
    user = Viewer(id=9, username="Mod", is_admin=False, grants=frozenset(grants), ban=None)
    return user


def _article(html: str) -> str:
    start = html.index('<article id="post"')
    return html[start : html.index("</article>", start)]


def _section(html: str) -> str:
    start = html.index('<section class="comments"')
    return html[start : html.index("</section>", start)]


@pytest.fixture
def post(post_service: MagicMock, make_post: Callable[..., Post]) -> Post:
    post = make_post()
    post_service.post.return_value = post
    return post


@pytest.fixture
def reporter(client: TestClient, auth: MagicMock) -> Viewer:
    return _log_in(client, auth)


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
    client: TestClient, report_service: MagicMock, post: Post, reporter: Viewer, reasons: object
) -> None:
    client.post(
        "/~other/ABC123/report",
        data={"reasons": ["spam", "spoi"], "text": "bad"},
        headers={"user-agent": "UA"},
    )

    # found by slug only; the group in the URL is ignored
    report_service.submit.assert_awaited_once_with(
        actor=reporter,
        post_slug="ABC123",
        comment_slug=None,
        reason_slugs=["spam", "spoi"],
        text="bad",
        origin=Origin(ip="testclient", user_agent="UA"),
    )


def test_report_comment_calls_service(
    client: TestClient, report_service: MagicMock, post: Post, reporter: Viewer, reasons: object
) -> None:
    client.post(COMMENT_URL, data={})

    report_service.submit.assert_awaited_once_with(
        actor=reporter,
        post_slug="abc123",
        comment_slug="k3x9qa",
        reason_slugs=[],
        text="",
        origin=Origin(ip="testclient", user_agent="testclient"),
    )


def test_control_lists_reasons(
    client: TestClient, comment_service: MagicMock, post: Post, reporter: Viewer, reasons: object
) -> None:
    article = _article(client.get(post.url_path).text)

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


def test_form_without_reasons(
    client: TestClient, report_service: MagicMock, post: Post, reporter: Viewer
) -> None:
    article = _article(client.get(post.url_path).text)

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
    comment_service.thread.return_value = _thread([_comment(1, "other1")])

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
    client: TestClient, report_service: MagicMock, post: Post, logged_in: Viewer
) -> None:
    post.user_id = logged_in.id

    assert "report-control" not in client.get(post.url_path).text


def test_control_absent_on_deleted_post(
    client: TestClient, auth: MagicMock, post: Post, reasons: object
) -> None:
    # an admin sees a deleted post
    _log_in(
        client, auth, Viewer(id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None)
    )
    post.deleted_at = EARLIER

    assert "report-form-post" not in client.get(post.url_path).text


def test_control_on_removed_post_for_holder(
    client: TestClient, auth: MagicMock, post: Post, reasons: object
) -> None:
    _log_in(client, auth, _holder(Grant.POST_REMOVE))
    post.removed_at = EARLIER
    post.removed_by = COMMENTER

    assert 'id="report-form-post"' in client.get(post.url_path).text


def test_control_on_comments(
    client: TestClient, comment_service: MagicMock, post: Post, reporter: Viewer, reasons: object
) -> None:
    comment_service.thread.return_value = _thread(
        [
            _comment(1, "other1"),
            _comment(2, "own123", user=REPORTER),
            _comment(3, "dele11", deleted_at=EARLIER),
            _comment(4, "remo11", removed_at=EARLIER),
        ]
    )

    section = _section(client.get(post.url_path).text)

    assert '<details class="report-control" name="actions-other1">' in section
    assert 'action="/~anime/abc123/comments/other1/report#report-form-other1"' in section
    assert 'id="report-reason-other1-spam"' in section
    for slug in ("own123", "dele11", "remo11"):
        assert f"report-form-{slug}" not in section


def test_ids_unique(
    client: TestClient, comment_service: MagicMock, post: Post, auth: MagicMock, reasons: object
) -> None:
    # not the post's author either, so the post has a Report control too
    _log_in(client, auth)
    comment_service.thread.return_value = _thread([_comment(1, "other1"), _comment(2, "other2")])
    page = _Ids()

    page.feed(client.get(post.url_path).text)

    assert [id for id, n in Counter(page.ids).items() if n > 1] == []
    assert {"report-form-post", "report-form-other1", "report-form-other2"} <= set(page.ids)


def test_comment_fragments_without_report_control(
    client: TestClient,
    comment_service: MagicMock,
    post_service: MagicMock,
    post: Post,
    auth: MagicMock,
    reasons: object,
) -> None:
    _log_in(client, auth)
    comment_service.submit.return_value = _comment(2, "other2")
    comment_service.edit_comment.return_value = _comment(2, "other2")

    created = client.post("/~anime/abc123/comments", data={"text": "Hi"}, headers=HTMX)
    edited = client.post("/~anime/abc123/comments/other2/edit", data={"text": "Hi"}, headers=HTMX)

    assert created.status_code == 201
    assert edited.status_code == 200
    assert "report-control" not in created.text
    assert "report-control" not in edited.text


def test_post_article_fragment_without_report_control(
    client: TestClient,
    post_service: MagicMock,
    make_post: Callable[..., Post],
    auth: MagicMock,
    reasons: object,
) -> None:
    _log_in(client, auth)
    post_service.edit_post.return_value = make_post(text="words")

    response = client.post("/~anime/abc123/edit", data={"text": "words"}, headers=HTMX)

    assert response.status_code == 200
    assert "report-control" not in response.text


def test_report_htmx_sent(
    client: TestClient, report_service: MagicMock, post: Post, reporter: Viewer, reasons: object
) -> None:
    response = client.post(COMMENT_URL, data={"reasons": "spam"}, headers=HTMX)

    assert response.status_code == 200
    assert response.text.strip() == (
        '<p id="report-form-k3x9qa" class="report-sent" role="status">Report sent.</p>'
    )


def test_report_sent(
    client: TestClient,
    report_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    reporter: Viewer,
    reasons: object,
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "k3x9qa"), _comment(2, "other2")])

    response = client.post("/~anime/abc123/comments/K3X9QA/report", data={"reasons": "spam"})

    assert response.status_code == 200
    section = _section(response.text)
    assert '<details class="report-control" name="actions-k3x9qa" open>' in section
    assert (
        '<p id="report-form-k3x9qa" class="report-sent" role="status">Report sent.</p>' in section
    )
    assert "report-form-k3x9qa" in section
    assert '<details class="report-control" name="actions-other2">' in section
    # the post's control stays closed with its form
    assert '<details class="report-control" name="actions-post">' in response.text


def test_report_post_sent(
    client: TestClient, report_service: MagicMock, post: Post, reporter: Viewer, reasons: object
) -> None:
    response = client.post(POST_URL, data={"text": "bad"})

    article = _article(response.text)
    assert '<details class="report-control" name="actions-post" open>' in article
    assert "Report sent." in article


def test_report_sent_post_gone(
    client: TestClient, report_service: MagicMock, post_service: MagicMock, reporter: Viewer
) -> None:
    # deleted and purged between the report and the page render
    post_service.post.return_value = None

    assert client.post(POST_URL, data={"text": "bad"}).status_code == 404


def test_report_invalid_htmx(
    client: TestClient, report_service: MagicMock, post: Post, reporter: Viewer, reasons: object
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
    reporter: Viewer,
    reasons: object,
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "k3x9qa")])
    report_service.submit.side_effect = ReportInvalid(
        {"text": "again", "reasons": ["spam"]}, {"form": ALREADY_REPORTED}
    )

    response = client.post(COMMENT_URL, data={"reasons": "spam", "text": "again"})

    assert response.status_code == 422
    section = _section(response.text)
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
    client: TestClient, report_service: MagicMock, post: Post, reporter: Viewer, reasons: object
) -> None:
    report_service.submit.side_effect = ReportInvalid(
        {"text": "", "reasons": []}, {"form": "Choose a reason or describe the problem."}
    )

    response = client.post(POST_URL, data={})

    assert response.status_code == 422
    article = _article(response.text)
    assert '<details class="report-control" name="actions-post" open>' in article
    assert "Choose a reason or describe the problem." in article


def test_report_rate_limited_htmx(
    client: TestClient, report_service: MagicMock, post: Post, reporter: Viewer, reasons: object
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
    client: TestClient, report_service: MagicMock, post: Post, reporter: Viewer, reasons: object
) -> None:
    report_service.submit.side_effect = RateLimited(timedelta(minutes=1))

    response = client.post(POST_URL, data={"text": "bad"})

    assert response.status_code == 429
    assert response.headers["retry-after"] == "60"
    article = _article(response.text)
    assert '<details class="report-control" name="actions-post" open>' in article
    assert "Too many attempts. Try again in 1 minute." in article
    assert 'value="bad"' in article


def test_report_refused_post_gone(
    client: TestClient, report_service: MagicMock, post_service: MagicMock, reporter: Viewer
) -> None:
    report_service.submit.side_effect = ReportInvalid({"text": "", "reasons": []}, {"form": "x"})
    post_service.post.return_value = None

    assert client.post(POST_URL, data={}).status_code == 404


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
    reporter: Viewer,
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
    ("history", "summary"),
    [
        (None, "<summary>Report</summary>"),
        (_history(0, 3), "<summary>Report (3)</summary>"),
        (
            _history(2, 1),
            '<summary>Report <span class="report-count-open">(3, 2 open)</span></summary>',
        ),
    ],
)
def test_item_reports_summary(
    client: TestClient,
    auth: MagicMock,
    report_service: MagicMock,
    post: Post,
    reasons: object,
    history: ItemReports | None,
    summary: str,
) -> None:
    holder = _log_in(client, auth, _holder(Grant.REPORTS))
    report_service.item_reports.return_value = {"post": history} if history else {}

    article = _article(client.get(post.url_path).text)

    assert summary in article
    report_service.item_reports.assert_awaited_once_with(holder, post, [])


def test_item_reports_open_and_approve(
    client: TestClient, auth: MagicMock, report_service: MagicMock, post: Post, reasons: object
) -> None:
    _log_in(client, auth, _holder(Grant.REPORTS))
    report_service.item_reports.return_value = {"post": _history(2, 1)}

    article = _article(client.get(post.url_path).text)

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


def test_item_reports_reply_links(
    client: TestClient, auth: MagicMock, report_service: MagicMock, post: Post, reasons: object
) -> None:
    _log_in(client, auth, _holder(Grant.REPORTS, Grant.MODMAIL))
    report_service.item_reports.return_value = {"post": _history(1, 1, ["convaaaa"])}

    article = _article(client.get(post.url_path).text)

    # Reply on the open report only; conversations on both
    assert article.count('<a href="/mod/reports/reply/rep00000">Reply</a>') == 1
    assert "/mod/reports/reply/rep00100" not in article
    assert article.count('<a href="/mod/mail/convaaaa">Conversation</a>') == 2


def test_item_reports_no_reply_without_modmail(
    client: TestClient, auth: MagicMock, report_service: MagicMock, post: Post, reasons: object
) -> None:
    _log_in(client, auth, _holder(Grant.REPORTS))
    report_service.item_reports.return_value = {"post": _history(1, 1, ["convaaaa"])}

    article = _article(client.get(post.url_path).text)

    assert "/mod/reports/reply/" not in article
    assert "/mod/mail/" not in article


def test_item_reports_closed_no_approve(
    client: TestClient, auth: MagicMock, report_service: MagicMock, post: Post, reasons: object
) -> None:
    _log_in(client, auth, _holder(Grant.REPORTS))
    report_service.item_reports.return_value = {"post": _history(0, 2)}

    article = _article(client.get(post.url_path).text)

    assert "item-approve" not in article
    assert "<summary>Earlier reports (2)</summary>" in article


def test_item_reports_own_post_no_form(
    client: TestClient, auth: MagicMock, report_service: MagicMock, post: Post, reasons: object
) -> None:
    holder = _log_in(client, auth, _holder(Grant.REPORTS))
    post.user_id = holder.id
    report_service.item_reports.return_value = {"post": _history(1, 0)}

    article = _article(client.get(post.url_path).text)

    assert '<summary>Report <span class="report-count-open">(1, 1 open)</span></summary>' in article
    assert "item-approve-post" in article
    assert "report-form-post" not in article


def test_item_reports_deleted_post_no_form(
    client: TestClient, auth: MagicMock, report_service: MagicMock, post: Post, reasons: object
) -> None:
    _log_in(
        client, auth, Viewer(id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None)
    )
    post.deleted_at = EARLIER
    report_service.item_reports.return_value = {"post": _history(0, 1)}

    article = _article(client.get(post.url_path).text)

    assert "<summary>Report (1)</summary>" in article
    assert "report-form-post" not in article


def test_item_reports_on_comments(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    report_service: MagicMock,
    post: Post,
    reasons: object,
) -> None:
    holder = _log_in(client, auth, _holder(Grant.REPORTS))
    comments = [
        _comment(1, "other1"),
        _comment(2, "own123", user=User(id=holder.id, username=holder.username)),
    ]
    comment_service.thread.return_value = _thread(comments)
    report_service.item_reports.return_value = {
        "other1": _history(1, 0),
        "own123": _history(0, 1),
    }

    section = _section(client.get(post.url_path).text)

    report_service.item_reports.assert_awaited_once_with(holder, post, comments)
    assert '<summary>Report <span class="report-count-open">(1, 1 open)</span></summary>' in section
    assert 'action="/mod/reports/item/abc123/other1/approve"' in section
    assert 'id="report-form-other1"' in section
    # own comment: the reports without the form
    assert "<summary>Report (1)</summary>" in section
    assert "report-form-own123" not in section


def test_item_reports_ids_unique(
    client: TestClient,
    auth: MagicMock,
    comment_service: MagicMock,
    report_service: MagicMock,
    post: Post,
    reasons: object,
) -> None:
    _log_in(client, auth, _holder(Grant.REPORTS))
    comment_service.thread.return_value = _thread([_comment(1, "other1"), _comment(2, "other2")])
    report_service.item_reports.return_value = {
        "post": _history(1, 1),
        "other1": _history(1, 1),
        "other2": _history(1, 1),
    }
    page = _Ids()

    page.feed(client.get(post.url_path).text)

    assert [id for id, n in Counter(page.ids).items() if n > 1] == []
    assert {"item-approve-post", "item-approve-other1", "item-approve-other2"} <= set(page.ids)


def test_item_reports_non_holder_markup(
    client: TestClient, comment_service: MagicMock, post: Post, reporter: Viewer, reasons: object
) -> None:
    # the service returns {} for a non-holder whatever the item's reports; the page is the
    # plain control
    comment_service.thread.return_value = _thread([_comment(1, "other1")])

    page = client.get(post.url_path).text

    assert "<summary>Report</summary>" in page
    assert "<summary>Report (" not in page
    assert "report-count-open" not in page
    assert "report-list" not in page
    assert "item-approve" not in page


def test_item_reports_fragments_empty(
    client: TestClient,
    comment_service: MagicMock,
    report_service: MagicMock,
    post: Post,
    auth: MagicMock,
    reasons: object,
) -> None:
    _log_in(client, auth, _holder(Grant.REPORTS))
    comment_service.edit_comment.return_value = _comment(2, "other2")

    edited = client.post("/~anime/abc123/comments/other2/edit", data={"text": "Hi"}, headers=HTMX)

    assert edited.status_code == 200
    assert "report-control" not in edited.text
    report_service.item_reports.assert_not_awaited()


LISTING = {"referer": "http://testserver/~anime?sort=new"}
POST_PAGE = {"referer": "http://testserver/~anime/abc123"}
LISTING_BACK = '<input type="hidden" name="back" value="/~anime?sort=new">'


def test_report_post_sent_origin_listing(
    client: TestClient, report_service: MagicMock, post: Post, reporter: Viewer, reasons: object
) -> None:
    response = client.post(POST_URL, data={"text": "bad"}, headers=LISTING)

    assert response.status_code == 303
    assert response.headers["location"] == "/~anime?sort=new"
    report_service.submit.assert_awaited_once()


@pytest.mark.parametrize(
    "headers",
    [
        POST_PAGE,
        {"referer": "http://evil.example/~anime"},
        {"referer": "https://testserver/~anime"},
        {"referer": "http://testserver/~anime?sort=junk"},
    ],
)
def test_report_post_sent_origin_post_page_or_crafted(
    client: TestClient,
    report_service: MagicMock,
    post: Post,
    reporter: Viewer,
    reasons: object,
    headers: dict[str, str],
) -> None:
    response = client.post(POST_URL, data={"text": "bad"}, headers=headers)

    assert response.status_code == 200
    assert "Report sent." in _article(response.text)


def test_report_post_sent_crafted_back(
    client: TestClient, report_service: MagicMock, post: Post, reporter: Viewer, reasons: object
) -> None:
    # an invalid back gives no origin, not the Referer's
    response = client.post(
        POST_URL, data={"text": "bad", "back": "//evil.example"}, headers=LISTING
    )

    assert response.status_code == 200
    assert "Report sent." in _article(response.text)


@pytest.mark.parametrize(("headers", "suffix"), [(LISTING, "post-abc123"), (POST_PAGE, "post")])
def test_report_post_sent_htmx_origin(
    client: TestClient,
    report_service: MagicMock,
    post: Post,
    reporter: Viewer,
    reasons: object,
    headers: dict[str, str],
    suffix: str,
) -> None:
    response = client.post(POST_URL, data={"text": "bad"}, headers=HTMX | headers)

    assert response.status_code == 200
    assert response.text.strip() == (
        f'<p id="report-form-{suffix}" class="report-sent" role="status">Report sent.</p>'
    )


def test_report_invalid_origin_listing_renders_post(
    client: TestClient, report_service: MagicMock, post: Post, reporter: Viewer, reasons: object
) -> None:
    report_service.submit.side_effect = ReportInvalid(
        {"text": "", "reasons": []}, {"form": "Choose a reason or describe the problem."}
    )

    response = client.post(POST_URL, data={}, headers=LISTING)

    # the post page: the listing has no room for the error
    assert response.status_code == 422
    article = _article(response.text)
    assert '<details class="report-control" name="actions-post" open>' in article
    assert "Choose a reason or describe the problem." in article
    # a resubmit's Referer is this page's URL; the form carries the listing instead
    assert LISTING_BACK in article


def test_report_resubmit_with_back_returns_to_listing(
    client: TestClient, report_service: MagicMock, post: Post, reporter: Viewer, reasons: object
) -> None:
    response = client.post(
        POST_URL,
        data={"text": "bad", "back": "/~anime?sort=new"},
        headers={"referer": f"http://testserver{POST_URL}"},
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/~anime?sort=new"


def test_report_invalid_htmx_no_back(
    client: TestClient, report_service: MagicMock, post: Post, reporter: Viewer, reasons: object
) -> None:
    report_service.submit.side_effect = ReportInvalid(
        {"text": "", "reasons": []}, {"form": "Choose a reason or describe the problem."}
    )

    response = client.post(POST_URL, data={}, headers=HTMX | LISTING)

    assert response.status_code == 422
    assert response.text.lstrip().startswith('<form id="report-form-post-abc123"')
    assert 'name="back"' not in response.text


def test_report_comment_sent_origin_post_page(
    client: TestClient,
    report_service: MagicMock,
    comment_service: MagicMock,
    post: Post,
    reporter: Viewer,
    reasons: object,
) -> None:
    comment_service.thread.return_value = _thread([_comment(1, "k3x9qa")])

    response = client.post(COMMENT_URL, data={"reasons": "spam"}, headers=POST_PAGE)

    assert response.status_code == 200
    assert (
        '<p id="report-form-k3x9qa" class="report-sent" role="status">Report sent.</p>'
        in _section(response.text)
    )


def test_report_comment_sent_origin_reports(
    client: TestClient, report_service: MagicMock, post: Post, reporter: Viewer, reasons: object
) -> None:
    response = client.post(
        COMMENT_URL,
        data={"reasons": "spam"},
        headers={"referer": "http://testserver/mod/reports?after=abc123"},
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports?after=abc123"
