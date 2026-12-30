import re
from collections.abc import Callable
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.posts import PostNotFound
from endless_moe.data.reports import ReportNotFound, ReportReasonNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import Comment, Conversation, Post, Report, ReportReason
from endless_moe.models.conversation import TeamKind
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.modmail import TeamMessageInvalid
from endless_moe.services.reports import (
    LABEL_BLANK,
    QueueEntry,
    QueuePage,
    ReasonInvalid,
    ReportView,
)
from tests.unit.builders import PostFields, make_comment, make_post, make_user, make_viewer
from tests.unit.routers.pages import HTMX, ORIGIN, page_header, page_part, referer

AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
# pages other than the item's own that Approve returns to
APPROVE_PAGES = ["/~anime?sort=new", "/mod/reports?after=abc123", "/mod/mail/cv2abc34", "/mod/log"]
REPLY_URL = "/mod/reports/reply/rep11111"


@pytest.fixture
def holder(log_in: Callable[[Viewer], Viewer]) -> Viewer:
    """Log in MyUser with only the reports grant."""
    return log_in(make_viewer(Grant.REPORTS))


@pytest.fixture
def editor(log_in: Callable[[Viewer], Viewer]) -> Viewer:
    """Log in MyUser with the grants for the queue and for editing report reasons."""
    return log_in(make_viewer(Grant.REPORTS, Grant.REPORT_REASONS))


@pytest.fixture
def replier(log_in: Callable[[Viewer], Viewer]) -> Viewer:
    """Log in MyUser with the grants for replying to reporters."""
    return log_in(make_viewer(Grant.REPORTS, Grant.MODMAIL))


def _view(slug: str = "rep11111", **values: object) -> ReportView:
    fields: dict[str, object] = {
        "slug": slug,
        "created_at": AT,
        "reasons": ["Spam", "Harassment or abuse"],
        "text": "rude reply",
        "reporter_name": "a user",
        "reporter_linked": False,
        "outcome": None,
        "closed_at": None,
        "reply_slugs": [],
    }
    return ReportView(**(fields | values))  # type: ignore[arg-type]


def _entry(
    post: Post | None = None, comment: Comment | None = None, **values: object
) -> QueueEntry:
    fields: dict[str, object] = {
        "post": post or make_post(),
        "comment": comment,
        "post_visible": True,
        "content_html": "<p>the text</p>",
        "open": [_view(), _view("rep22222", reasons=["Spam"], text=None)],
        "closed": [],
        "reason_counts": [("Spam", 2), ("Harassment or abuse", 1)],
    }
    return QueueEntry(**(fields | values))  # type: ignore[arg-type]


def test_queue_logged_out(client: TestClient, report_service: MagicMock) -> None:
    response = client.get("/mod/reports")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    report_service.queue.assert_not_awaited()


def test_queue_not_allowed(
    client: TestClient, logged_in: Viewer, report_service: MagicMock
) -> None:
    report_service.queue.side_effect = NotAllowed

    assert client.get("/mod/reports").status_code == 403


def test_queue_unknown_after(
    client: TestClient, logged_in: Viewer, report_service: MagicMock
) -> None:
    report_service.queue.side_effect = ReportNotFound("nope1234")

    assert client.get("/mod/reports?after=nope1234").status_code == 404
    report_service.queue.assert_awaited_once_with(logged_in, "nope1234", None)


def test_queue_both_cursors(
    client: TestClient, logged_in: Viewer, report_service: MagicMock
) -> None:
    assert client.get("/mod/reports?after=rep11111&before=rep22222").status_code == 404
    report_service.queue.assert_not_awaited()


def test_queue_empty(client: TestClient, holder: Viewer, report_service: MagicMock) -> None:
    response = client.get("/mod/reports")

    assert response.status_code == 200
    assert "<title>Reports" in response.text
    assert "No open reports." in response.text
    assert 'rel="next"' not in response.text
    assert '<li><a href="/mod/reports" aria-current="page">Reports</a></li>' in response.text
    report_service.queue.assert_awaited_once_with(holder, None, None)


def test_queue_page(client: TestClient, holder: Viewer, report_service: MagicMock) -> None:
    entry = _entry(open=[_view(reporter_name="a user", reporter_linked=False)])
    report_service.queue.return_value = QueuePage([entry], "rep22222")

    text = client.get("/mod/reports").text

    assert '<a href="?after=rep22222" rel="next">Next</a>' in text
    assert 'rel="prev"' not in text
    assert '<p class="report-entry-count">1 report</p>' in text
    assert 'class="report-reporter" href=' not in text
    assert "/mod/reports/reasons" not in text


def test_queue_prev_link(client: TestClient, holder: Viewer, report_service: MagicMock) -> None:
    report_service.queue.return_value = QueuePage([_entry()], "rep22222", "rep11111")

    response = client.get("/mod/reports?before=rep00000")

    assert (
        '<nav class="pagination"><a href="?before=rep11111" rel="prev">Prev</a>'
        '<a href="?after=rep22222" rel="next">Next</a></nav>'
    ) in response.text
    report_service.queue.assert_awaited_once_with(holder, None, "rep00000")


def test_queue_post_entry(client: TestClient, holder: Viewer, report_service: MagicMock) -> None:
    post = make_post(title="NGNL season 2 announced", link="https://example.com/a", tags=["news"])
    closed = _view("rep00001", outcome="approved", closed_at=AT, text="earlier")
    report_service.queue.return_value = QueuePage([_entry(post, closed=[closed])], None)

    text = client.get("/mod/reports").text

    assert f'<a href="{post.url_path}">NGNL season 2 announced</a>' in text
    assert '<a href="https://example.com/a" rel="nofollow ugc">' in text
    assert '<li><a href="/~anime?tag=news">news</a></li>' in text
    assert "<p>the text</p>" in text
    assert f'<a href="{post.url_path}">View in place</a>' in text
    assert "2 reports" in text
    assert "<li>Spam: 2</li><li>Harassment or abuse: 1</li>" in text
    assert '<span class="report-reasons">Spam, Harassment or abuse</span>' in text
    assert '<p class="report-text">rude reply</p>' in text
    assert '<span class="report-reporter">a user</span>' in text
    assert "<summary>Earlier reports (1)</summary>" in text
    assert '<span class="report-outcome">approved</span>' in text
    assert "earlier" in text


def test_queue_reporter_linked(
    client: TestClient, holder: Viewer, report_service: MagicMock
) -> None:
    view = _view(reporter_name="Reporter", reporter_linked=True)
    deleted = _view("rep33333", reporter_name="[deleted]")
    report_service.queue.return_value = QueuePage([_entry(open=[view, deleted])], None)

    response = client.get("/mod/reports")

    assert '<a class="report-reporter" href="/user/Reporter">Reporter</a>' in response.text
    assert '<span class="report-reporter">[deleted]</span>' in response.text


def test_queue_comment_entry(client: TestClient, holder: Viewer, report_service: MagicMock) -> None:
    post = make_post(title="NGNL season 2 announced")
    comment = make_comment(
        slug="k3x9qa", post=post, user=make_user(username="Author"), locked_at=AT
    )
    report_service.queue.return_value = QueuePage([_entry(post, comment)], None)

    text = client.get("/mod/reports").text

    assert f'Comment on <a href="{post.url_path}">NGNL season 2 announced</a>' in text
    assert '<a class="comment-author" href="/user/Author">Author</a>' in text
    assert f'<a href="{post.url_path}#comment-k3x9qa">View in place</a>' in text
    assert '<p class="locked-label">Locked</p>' in text
    assert '<p class="removed-label">Removed</p>' not in text


@pytest.mark.parametrize(
    ("post_fields", "placeholder"),
    [
        ({"title": "NGNL season 2 announced", "removed_at": AT}, "[removed]"),
        ({"title": "NGNL season 2 announced", "deleted_at": AT}, "[deleted]"),
    ],
)
def test_queue_comment_hidden_post(
    client: TestClient,
    holder: Viewer,
    report_service: MagicMock,
    post_fields: PostFields,
    placeholder: str,
) -> None:
    post = make_post(**post_fields)
    entry = _entry(post, make_comment(post=post, removed_at=AT), post_visible=False)
    report_service.queue.return_value = QueuePage([entry], None)

    response = client.get("/mod/reports")

    assert f"Comment on {placeholder}</p>" in response.text
    assert "NGNL" not in response.text
    assert '<p class="removed-label">Removed</p>' in response.text


def test_queue_buttons_reports_only(
    client: TestClient, holder: Viewer, report_service: MagicMock
) -> None:
    post = make_post(slug="abc123")
    comment = make_comment(slug="k3x9qa", post=post)
    report_service.queue.return_value = QueuePage([_entry(post), _entry(post, comment)], None)

    response = client.get("/mod/reports")

    assert "<summary>Remove</summary>" not in response.text
    assert "<summary>Lock</summary>" not in response.text
    assert '<form method="post" action="/mod/reports/item/abc123/approve">' in response.text
    assert '<form method="post" action="/mod/reports/item/abc123/k3x9qa/approve">' in response.text


def test_queue_buttons_with_grants(
    client: TestClient, log_in: Callable[[Viewer], Viewer], report_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.REPORTS, Grant.POST_REMOVE, Grant.POST_LOCK))
    report_service.queue.return_value = QueuePage([_entry(make_post(slug="abc123"))], None)

    text = client.get("/mod/reports").text

    assert '<form method="post" action="/~anime/abc123/mod/remove">' in text
    assert '<form method="post" action="/~anime/abc123/mod/lock">' in text
    # the item's routes read the queue page out of Referer
    assert 'name="back"' not in text
    assert 'id="queue-remove-reason-post-abc123"' in text
    assert 'id="queue-lock-reason-post-abc123"' in text
    # Move has its own grant
    assert "<summary>Move</summary>" not in text


def test_queue_buttons_removed_locked(
    client: TestClient, log_in: Callable[[Viewer], Viewer], report_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.REPORTS, Grant.COMMENT_REMOVE, Grant.COMMENT_LOCK))
    post = make_post(slug="abc123")
    comment = make_comment(slug="k3x9qa", post=post, removed_at=AT, locked_at=AT)
    report_service.queue.return_value = QueuePage([_entry(post, comment)], None)

    response = client.get("/mod/reports")

    # no Remove because it's already removed
    assert "<summary>Remove</summary>" not in response.text
    assert (
        '<form method="post" action="/~anime/abc123/comments/k3x9qa/mod/unlock">' in response.text
    )


def test_queue_forms_plain(
    client: TestClient, log_in: Callable[[Viewer], Viewer], report_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.ALL))
    post = make_post()
    report_service.queue.return_value = QueuePage(
        [_entry(post), _entry(post, make_comment(post=post))], None
    )

    response = client.get("/mod/reports")
    # the header's logout and the footer's preference controls aren't queue forms
    forms = [
        form
        for form in re.findall(r"<form[^>]*>", response.text)
        if 'action="/logout"' not in form and 'action="/preferences/' not in form
    ]

    assert len(forms) == 7
    assert not any("hx-" in form for form in forms)


def test_queue_form_ids_unique(
    client: TestClient, log_in: Callable[[Viewer], Viewer], report_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.ALL))
    first = make_post(slug="abc123")
    entries = [
        _entry(first),
        _entry(make_post(id=2, slug="def456")),
        _entry(first, make_comment(slug="k3x9qa", post=first)),
        _entry(first, make_comment(id=6, slug="m4p2rt", post=first)),
    ]
    report_service.queue.return_value = QueuePage(entries, None)

    response = client.get("/mod/reports")

    ids = re.findall(r'\bid="([^"]+)"', response.text)
    assert len(ids) == len(set(ids))
    assert sum(identifier.startswith("queue-") for identifier in ids) == 12


def test_queue_move(
    client: TestClient, log_in: Callable[[Viewer], Viewer], report_service: MagicMock
) -> None:
    log_in(make_viewer(Grant.REPORTS, Grant.POST_MOVE))
    post = make_post(slug="abc123")
    report_service.queue.return_value = QueuePage(
        [_entry(post), _entry(post, make_comment(post=post))], None
    )

    text = client.get("/mod/reports").text

    # only on the post's own entry. the other one is a comment on the same post
    assert text.count("<summary>Move</summary>") == 1
    form = page_part(text, '<form method="post" action="/~anime/abc123/mod/move">', "</form>")
    assert re.findall(r"<option.*</option>", form) == [
        '<option value=""></option>',
        '<option value="manga">~manga</option>',
    ]
    assert 'id="queue-move-reason-post-abc123" name="reason"' in form


def test_queue_reply_links(client: TestClient, replier: Viewer, report_service: MagicMock) -> None:
    entry = _entry(
        open=[_view("rep11111", reply_slugs=["convaaaa", "convbbbb"])],
        closed=[_view("rep00001", outcome="approved", closed_at=AT, reply_slugs=["convcccc"])],
    )
    report_service.queue.return_value = QueuePage([entry], None)

    text = client.get("/mod/reports").text

    links = [
        '<a href="/mod/reports/reply/rep11111">Reply</a>',
        '<a href="/mod/mail/convaaaa">Conversation</a>',
        '<a href="/mod/mail/convbbbb">Conversation</a>',
    ]
    positions = [text.index(link) for link in links]
    assert positions == sorted(positions)
    # closed reports can't be replied to but still link their conversations
    assert "/mod/reports/reply/rep00001" not in text
    assert '<a href="/mod/mail/convcccc">Conversation</a>' in text


def test_queue_no_reply_without_modmail(
    client: TestClient, holder: Viewer, report_service: MagicMock
) -> None:
    entry = _entry(open=[_view(reply_slugs=["convaaaa"])])
    report_service.queue.return_value = QueuePage([entry], None)

    text = client.get("/mod/reports").text

    assert "report-replies" not in text
    assert "/mod/mail/convaaaa" not in text


def test_queue_reasons_link(client: TestClient, editor: Viewer) -> None:
    response = client.get("/mod/reports")

    assert '<a href="/mod/reports/reasons">Report reasons</a>' in response.text


def test_nav_link_and_count(client: TestClient, holder: Viewer, report_service: MagicMock) -> None:
    report_service.open_count.return_value = 3

    response = client.get("/mod/reports")

    assert (
        '<li><a href="/mod/reports" aria-current="page">Reports</a>'
        ' <span class="unread-count unread-count-mod">3</span></li>'
    ) in response.text
    report_service.open_count.assert_awaited_once_with(holder)


def test_nav_no_link_for_member(
    client: TestClient, logged_in: Viewer, report_service: MagicMock
) -> None:
    response = client.get("/")

    assert 'href="/mod/reports"' not in response.text
    report_service.open_count.assert_not_awaited()


def test_approve_post(client: TestClient, holder: Viewer, report_service: MagicMock) -> None:
    post = make_post(slug="abc123")
    report_service.approve.return_value = (post, None)

    response = client.post("/mod/reports/item/abc123/approve")

    # without an origin it goes to the post instead of the queue
    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    report_service.approve.assert_awaited_once_with(
        actor=holder, post_slug="abc123", comment_slug=None, origin=ORIGIN
    )


def test_approve_comment(client: TestClient, holder: Viewer, report_service: MagicMock) -> None:
    post = make_post(slug="abc123")
    report_service.approve.return_value = (post, make_comment(slug="k3x9qa", post=post))

    response = client.post("/mod/reports/item/abc123/k3x9qa/approve")

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"
    report_service.approve.assert_awaited_once_with(
        actor=holder, post_slug="abc123", comment_slug="k3x9qa", origin=ORIGIN
    )


def test_approve_post_origin_post_page(
    client: TestClient, holder: Viewer, report_service: MagicMock
) -> None:
    post = make_post(slug="abc123")
    report_service.approve.return_value = (post, None)

    response = client.post("/mod/reports/item/ABC123/approve", headers=referer("/~anime/abc123"))

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path


def test_approve_comment_origin_post_page(
    client: TestClient, holder: Viewer, report_service: MagicMock
) -> None:
    post = make_post(slug="abc123")
    report_service.approve.return_value = (post, make_comment(slug="k3x9qa", post=post))

    response = client.post(
        "/mod/reports/item/abc123/K3X9QA/approve", headers=HTMX | referer("/~anime/abc123")
    )

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == f"{post.url_path}#comment-k3x9qa"


@pytest.mark.parametrize("location", APPROVE_PAGES)
def test_approve_post_origin(
    client: TestClient, holder: Viewer, report_service: MagicMock, location: str
) -> None:
    report_service.approve.return_value = (make_post(), None)

    response = client.post("/mod/reports/item/abc123/approve", headers=referer(location))

    assert response.status_code == 303
    assert response.headers["location"] == location


@pytest.mark.parametrize("location", APPROVE_PAGES)
def test_approve_comment_origin(
    client: TestClient, holder: Viewer, report_service: MagicMock, location: str
) -> None:
    post = make_post()
    report_service.approve.return_value = (post, make_comment(post=post))

    response = client.post("/mod/reports/item/abc123/cmt123/approve", headers=referer(location))

    assert response.status_code == 303
    assert response.headers["location"] == location


@pytest.mark.parametrize(
    "headers",
    [
        {"referer": "http://evil.example/mod/reports"},
        {"referer": "http://testserver/~anime?sort=junk"},
        {"referer": "http://testserver\\evil"},
    ],
)
def test_approve_crafted_origin(
    client: TestClient, holder: Viewer, report_service: MagicMock, headers: dict[str, str]
) -> None:
    post = make_post()
    report_service.approve.return_value = (post, None)

    response = client.post("/mod/reports/item/abc123/approve", headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path


def test_approve_ignores_back(
    client: TestClient, holder: Viewer, report_service: MagicMock
) -> None:
    report_service.approve.return_value = (make_post(), None)

    # the route only reads Referer
    response = client.post(
        "/mod/reports/item/abc123/approve",
        data={"back": "mail-cv2abc34"},
        headers=referer("/mod/reports"),
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports"


@pytest.mark.parametrize(
    "url", ["/mod/reports/item/abc123/approve", "/mod/reports/item/abc123/k3x9qa/approve"]
)
def test_approve_logged_out(client: TestClient, report_service: MagicMock, url: str) -> None:
    response = client.post(url)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    report_service.approve.assert_not_awaited()


@pytest.mark.parametrize(("error", "status"), [(NotAllowed(), 403), (PostNotFound("abc123"), 404)])
def test_approve_refused(
    client: TestClient,
    logged_in: Viewer,
    report_service: MagicMock,
    error: Exception,
    status: int,
) -> None:
    report_service.approve.side_effect = error

    assert client.post("/mod/reports/item/abc123/approve").status_code == status


# editing the reasons


def _reasons() -> list[ReportReason]:
    return [
        ReportReason(id=1, slug="spam", label="Spam", description=None, position=1),
        ReportReason(
            id=2, slug="abus", label="Abuse", description="Insults", position=2, retired_at=AT
        ),
        ReportReason(id=3, slug="offt", label="Off topic", description=None, position=3),
    ]


def _row(text: str, slug: str) -> str:
    match = re.search(rf'<li class="report-reason-row" id="reason-{slug}">(.*?)</li>', text, re.S)
    assert match is not None
    return match.group(1)


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("get", "/mod/reports/reasons"),
        ("post", "/mod/reports/reasons"),
        ("post", "/mod/reports/reasons/spam"),
        ("post", "/mod/reports/reasons/spam/up"),
    ],
)
def test_reasons_routes_logged_out(
    client: TestClient, report_service: MagicMock, method: str, url: str
) -> None:
    response = client.request(method, url)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    report_service.reasons.assert_not_awaited()
    report_service.add_reason.assert_not_awaited()
    report_service.edit_reason.assert_not_awaited()
    report_service.move_reason.assert_not_awaited()


@pytest.mark.parametrize(
    ("method", "url", "operation", "error", "status"),
    [
        ("get", "/mod/reports/reasons", "reasons", NotAllowed(), 403),
        ("post", "/mod/reports/reasons", "add_reason", NotAllowed(), 403),
        (
            "post",
            "/mod/reports/reasons/nope",
            "edit_reason",
            ReportReasonNotFound("nope"),
            404,
        ),
        ("post", "/mod/reports/reasons/spam/down", "move_reason", NotAllowed(), 403),
        (
            "post",
            "/mod/reports/reasons/nope/retire",
            "set_reason_retired",
            ReportReasonNotFound("nope"),
            404,
        ),
    ],
)
def test_reasons_routes_refused(
    client: TestClient,
    logged_in: Viewer,
    report_service: MagicMock,
    method: str,
    url: str,
    operation: str,
    error: Exception,
    status: int,
) -> None:
    getattr(report_service, operation).side_effect = error

    assert client.request(method, url).status_code == status


def test_reasons_page(client: TestClient, editor: Viewer, report_service: MagicMock) -> None:
    report_service.reasons.return_value = _reasons()

    response = client.get("/mod/reports/reasons")
    text = response.text

    assert response.status_code == 200
    assert "<title>Report reasons" in text
    assert '<a href="/mod/reports" aria-current="page">Reports</a>' in text
    assert '<h2 class="heading-mod">Report reasons</h2>' in text
    assert '<div class="site-header-context"></div>' in page_header(text)
    report_service.reasons.assert_awaited_once_with(editor)
    first, retired, last = _row(text, "spam"), _row(text, "abus"), _row(text, "offt")
    assert '<form method="post" action="/mod/reports/reasons/spam" novalidate>' in first
    assert 'id="label-spam" name="label" type="text" value="Spam"' in first
    assert 'id="description-spam" name="description" type="text"\n    value=""' in first
    assert 'maxlength="100"' in first
    assert 'maxlength="300"' in first
    assert "/up" not in first
    assert 'action="/mod/reports/reasons/spam/down"' in first
    assert 'action="/mod/reports/reasons/spam/retire"' in first
    assert "Retired" not in first
    assert '<p class="retired-label">Retired</p>' in retired
    assert 'value="Insults"' in retired
    assert 'action="/mod/reports/reasons/abus/up"' in retired
    assert 'action="/mod/reports/reasons/abus/down"' in retired
    assert 'action="/mod/reports/reasons/abus/restore"' in retired
    assert "/retire" not in retired
    assert 'action="/mod/reports/reasons/offt/up"' in last
    assert "/down" not in last
    assert '<form method="post" action="/mod/reports/reasons" novalidate>' in text
    assert 'id="label-new" name="label" type="text" value=""' in text
    assert "form-error" not in text
    ids = re.findall(r'\bid="([^"]+)"', text)
    assert len(ids) == len(set(ids))


def test_add_reason(client: TestClient, editor: Viewer, report_service: MagicMock) -> None:
    response = client.post(
        "/mod/reports/reasons", data={"label": "Off topic", "description": "Elsewhere"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports/reasons"
    report_service.add_reason.assert_awaited_once_with(
        actor=editor, label="Off topic", description="Elsewhere", origin=ORIGIN
    )


def test_add_reason_invalid(client: TestClient, editor: Viewer, report_service: MagicMock) -> None:
    report_service.reasons.return_value = _reasons()
    report_service.add_reason.side_effect = ReasonInvalid(
        {"label": "", "description": "Kept"}, {"label": LABEL_BLANK}
    )

    response = client.post("/mod/reports/reasons", data={"label": " ", "description": "Kept"})
    text = response.text

    assert response.status_code == 422
    assert (
        'id="label-new" name="label" type="text" value=""\n    required maxlength="100"\n    '
        'aria-invalid="true" aria-describedby="label-error-new">'
    ) in text
    assert '<p class="form-error" id="label-error-new">Labels can&#39;t be blank.</p>' in text
    assert 'id="description-new" name="description" type="text"\n    value="Kept"' in text
    # the rows keep their stored values
    assert 'value="Spam"' in _row(text, "spam")
    assert "form-error" not in _row(text, "spam")


def test_edit_reason(client: TestClient, editor: Viewer, report_service: MagicMock) -> None:
    response = client.post(
        "/mod/reports/reasons/spam", data={"label": "Spam or ads", "description": ""}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports/reasons"
    report_service.edit_reason.assert_awaited_once_with(
        actor=editor, slug="spam", label="Spam or ads", description="", origin=ORIGIN
    )


def test_edit_reason_invalid(client: TestClient, editor: Viewer, report_service: MagicMock) -> None:
    report_service.reasons.return_value = _reasons()
    report_service.edit_reason.side_effect = ReasonInvalid(
        {"label": "", "description": "Refused"}, {"label": LABEL_BLANK}
    )

    response = client.post(
        "/mod/reports/reasons/ABUS", data={"label": "", "description": "Refused"}
    )
    text = response.text

    assert response.status_code == 422
    refused = _row(text, "abus")
    assert 'id="label-abus" name="label" type="text" value=""' in refused
    assert '<p class="form-error" id="label-error-abus">Labels can&#39;t be blank.</p>' in refused
    assert 'value="Refused"' in refused
    assert "form-error" not in _row(text, "spam")
    # the add form stays empty
    assert 'id="label-new" name="label" type="text" value=""' in text
    assert 'id="label-error-new"' not in text


@pytest.mark.parametrize(("change", "retired"), [("retire", True), ("restore", False)])
def test_retire_routes(
    client: TestClient, editor: Viewer, report_service: MagicMock, change: str, retired: bool
) -> None:
    response = client.post(f"/mod/reports/reasons/spam/{change}")

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports/reasons"
    report_service.set_reason_retired.assert_awaited_once_with(
        actor=editor, slug="spam", retired=retired, origin=ORIGIN
    )
    report_service.move_reason.assert_not_awaited()


@pytest.mark.parametrize(("change", "up"), [("up", True), ("down", False)])
def test_move_routes(
    client: TestClient, editor: Viewer, report_service: MagicMock, change: str, up: bool
) -> None:
    response = client.post(f"/mod/reports/reasons/spam/{change}")

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports/reasons"
    report_service.move_reason.assert_awaited_once_with(
        actor=editor, slug="spam", up=up, origin=ORIGIN
    )
    report_service.set_reason_retired.assert_not_awaited()


def test_change_reason_uppercase(
    client: TestClient, editor: Viewer, report_service: MagicMock
) -> None:
    assert client.post("/mod/reports/reasons/spam/RETIRE").status_code == 404
    report_service.set_reason_retired.assert_not_awaited()
    report_service.move_reason.assert_not_awaited()


# replying to a reporter


def _report(post: Post | None = None, comment: Comment | None = None) -> Report:
    """Return Reporter's report of `post` or `comment`."""
    return Report(
        id=31,
        slug="rep11111",
        text="rude reply",
        reasons=[ReportReason(id=1, slug="spam", label="Spam", position=1)],
        post=post,
        comment=comment,
        reporter=make_user(id=21, username="Reporter"),
        reporter_id=21,
    )


@pytest.mark.parametrize("method", ["get", "post"])
def test_reply_logged_out(client: TestClient, modmail_service: MagicMock, method: str) -> None:
    response = client.request(method, REPLY_URL)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    modmail_service.report_reply_target.assert_not_awaited()
    modmail_service.reply_to_report.assert_not_awaited()


def test_reply_page(client: TestClient, replier: Viewer, modmail_service: MagicMock) -> None:
    post = make_post()
    modmail_service.report_reply_target.return_value = _report(post)

    response = client.get("/mod/reports/reply/REP11111")

    assert response.status_code == 200
    modmail_service.report_reply_target.assert_awaited_once_with(replier, "REP11111")
    text = response.text
    assert '<a href="/mod/reports" aria-current="page">Reports</a>' in text
    assert '<div class="site-header-context"></div>' in page_header(text)
    assert f'Report of <a href="{post.url_path}">this post</a>.' in text
    assert '<p class="report-reasons">Spam</p>' in text
    assert '<p class="report-text">rude reply</p>' in text
    assert 'action="/mod/reports/reply/rep11111"' in text
    assert 'id="kind-team" name="kind" type="radio" value="team" checked' in text
    assert 'value="team_named">' in text
    assert "private_note" not in text
    # the page doesn't name the reporter
    assert "Reporter" not in text


def test_reply_page_comment(
    client: TestClient, replier: Viewer, modmail_service: MagicMock
) -> None:
    post = make_post()
    comment = make_comment(slug="k3x9qa", post=post)
    modmail_service.report_reply_target.return_value = _report(comment=comment)

    text = client.get(REPLY_URL).text

    assert f'<a href="{post.url_path}#comment-k3x9qa">this comment</a>' in text


@pytest.mark.parametrize(
    ("error", "status"), [(NotAllowed(), 403), (ReportNotFound("rep11111"), 404)]
)
def test_reply_page_refused(
    client: TestClient,
    logged_in: Viewer,
    modmail_service: MagicMock,
    error: Exception,
    status: int,
) -> None:
    modmail_service.report_reply_target.side_effect = error

    assert client.get(REPLY_URL).status_code == status


@pytest.mark.parametrize(
    ("data", "kind"), [({"kind": "team_named"}, TeamKind.TEAM_NAMED), ({}, TeamKind.TEAM)]
)
def test_reply_send(
    client: TestClient,
    replier: Viewer,
    modmail_service: MagicMock,
    data: dict[str, str],
    kind: TeamKind,
) -> None:
    modmail_service.reply_to_report.return_value = Conversation(id=3, slug="convaaaa")

    response = client.post(REPLY_URL, data={"text": "Thanks", **data})

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/mail/convaaaa"
    modmail_service.reply_to_report.assert_awaited_once_with(
        actor=replier, report_slug="rep11111", text="Thanks", kind=kind, origin=ORIGIN
    )


@pytest.mark.parametrize("kind", ["private_note", "bogus"])
def test_reply_send_kind_refused(
    client: TestClient, replier: Viewer, modmail_service: MagicMock, kind: str
) -> None:
    response = client.post(REPLY_URL, data={"text": "Thanks", "kind": kind})

    assert response.status_code == 422
    modmail_service.reply_to_report.assert_not_awaited()


def test_reply_send_invalid(
    client: TestClient,
    replier: Viewer,
    modmail_service: MagicMock,
    preview_service: MagicMock,
) -> None:
    modmail_service.reply_to_report.side_effect = TeamMessageInvalid(
        {"text": "too long", "kind": "team_named"}, {"text": "Too long."}
    )
    modmail_service.report_reply_target.return_value = _report(make_post())
    preview_service.form_preview.return_value = "<p>too long</p>"

    response = client.post(REPLY_URL, data={"text": "too long", "kind": "team_named"})

    assert response.status_code == 422
    modmail_service.report_reply_target.assert_awaited_once_with(replier, "rep11111")
    preview_service.form_preview.assert_awaited_once_with("too long")
    text = response.text
    assert ">too long</textarea>" in text
    assert '<p class="form-error" id="text-error">Too long.</p>' in text
    assert 'value="team_named" checked' in text
    assert "<p>too long</p>" in text


@pytest.mark.parametrize(
    ("error", "status"), [(NotAllowed(), 403), (ReportNotFound("rep11111"), 404)]
)
def test_reply_send_refused(
    client: TestClient,
    logged_in: Viewer,
    modmail_service: MagicMock,
    error: Exception,
    status: int,
) -> None:
    modmail_service.reply_to_report.side_effect = error

    assert client.post(REPLY_URL, data={"text": "x"}).status_code == status
