import re
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.data.posts import PostNotFound
from endless_moe.data.reports import ReportNotFound, ReportReasonNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import (
    Comment,
    Conversation,
    Group,
    Post,
    Report,
    ReportReason,
    User,
)
from endless_moe.models.audit_event import Origin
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

AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
ORIGIN = Origin("testclient", "testclient")
HTMX = {"HX-Request": "true"}


def _log_in(client: TestClient, auth: MagicMock, *grants: Grant, admin: bool = False) -> Viewer:
    user = Viewer(id=9, username="Helper", is_admin=admin, grants=frozenset(grants), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def _post(slug: str = "abc123", **values: object) -> Post:
    post = Post(
        id=1,
        slug=slug,
        title="NGNL season 2 announced",
        link=None,
        tags=["news"],
        created_at=AT,
        group=Group(id=1, path="anime"),
        user=User(id=7, username="Author"),
        removed_at=None,
        locked_at=None,
        deleted_at=None,
        user_id=7,
    )
    for name, value in values.items():
        setattr(post, name, value)
    return post


def _comment(post: Post, slug: str = "k3x9qa", **values: object) -> Comment:
    comment = Comment(
        id=11,
        slug=slug,
        post_id=post.id,
        user_id=7,
        text="words",
        created_at=AT,
        user=User(id=7, username="Author"),
        removed_at=None,
        locked_at=None,
    )
    for name, value in values.items():
        setattr(comment, name, value)
    return comment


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
        "post": post or _post(),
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


def test_queue_empty(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    holder = _log_in(client, auth, Grant.REPORTS)

    response = client.get("/mod/reports")

    assert response.status_code == 200
    assert "<title>Reports" in response.text
    assert "No open reports." in response.text
    assert 'rel="next"' not in response.text
    report_service.queue.assert_awaited_once_with(holder, None, None)


def test_queue_next_link(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    _log_in(client, auth, Grant.REPORTS)
    report_service.queue.return_value = QueuePage([_entry()], "rep22222")

    response = client.get("/mod/reports")

    assert '<a href="?after=rep22222" rel="next">Next</a>' in response.text
    assert 'rel="prev"' not in response.text


def test_queue_prev_link(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    holder = _log_in(client, auth, Grant.REPORTS)
    report_service.queue.return_value = QueuePage([_entry()], "rep22222", "rep11111")

    response = client.get("/mod/reports?before=rep00000")

    assert (
        '<nav class="pagination"><a href="?before=rep11111" rel="prev">Prev</a>'
        '<a href="?after=rep22222" rel="next">Next</a></nav>'
    ) in response.text
    report_service.queue.assert_awaited_once_with(holder, None, "rep00000")


def test_queue_both_cursors(
    client: TestClient, logged_in: Viewer, report_service: MagicMock
) -> None:
    assert client.get("/mod/reports?after=rep11111&before=rep22222").status_code == 404
    report_service.queue.assert_not_awaited()


def test_queue_post_entry(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    _log_in(client, auth, Grant.REPORTS)
    post = _post(link="https://example.com/a")
    closed = _view("rep00001", outcome="approved", closed_at=AT, text="earlier")
    report_service.queue.return_value = QueuePage([_entry(post, closed=[closed])], None)

    response = client.get("/mod/reports")
    text = response.text

    assert f'<a href="{post.url_path}">NGNL season 2 announced</a>' in text
    assert '<a href="https://example.com/a" rel="nofollow ugc">' in text
    assert "<li>news</li>" in text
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


def test_queue_hidden_reporter_no_name(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    # the view names nobody; the page carries no reporter link
    _log_in(client, auth, Grant.REPORTS)
    report_service.queue.return_value = QueuePage([_entry()], None)

    response = client.get("/mod/reports")

    assert 'class="report-reporter" href=' not in response.text


def test_queue_reporter_linked(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORTS)
    view = _view(reporter_name="Reporter", reporter_linked=True)
    deleted = _view("rep33333", reporter_name="[deleted]")
    report_service.queue.return_value = QueuePage([_entry(open=[view, deleted])], None)

    response = client.get("/mod/reports")

    assert '<a class="report-reporter" href="/user/Reporter">Reporter</a>' in response.text
    assert '<span class="report-reporter">[deleted]</span>' in response.text


def test_queue_one_report(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    _log_in(client, auth, Grant.REPORTS)
    report_service.queue.return_value = QueuePage([_entry(open=[_view()])], None)

    response = client.get("/mod/reports")

    assert '<p class="report-entry-count">1 report</p>' in response.text


def test_queue_comment_entry(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORTS)
    post = _post()
    comment = _comment(post, locked_at=AT)
    report_service.queue.return_value = QueuePage([_entry(post, comment)], None)

    response = client.get("/mod/reports")
    text = response.text

    assert f'Comment on <a href="{post.url_path}">NGNL season 2 announced</a>' in text
    assert '<a class="comment-author" href="/user/Author">Author</a>' in text
    assert f'<a href="{post.url_path}#comment-k3x9qa">View in place</a>' in text
    assert '<p class="locked-label">Locked</p>' in text
    assert '<p class="removed-label">Removed</p>' not in text


@pytest.mark.parametrize(
    ("post_values", "placeholder"),
    [({"removed_at": AT}, "[removed]"), ({"deleted_at": AT}, "[deleted]")],
)
def test_queue_comment_hidden_post(
    client: TestClient,
    auth: MagicMock,
    report_service: MagicMock,
    post_values: dict[str, object],
    placeholder: str,
) -> None:
    _log_in(client, auth, Grant.REPORTS)
    post = _post()
    for name, value in post_values.items():
        setattr(post, name, value)
    entry = _entry(post, _comment(post, removed_at=AT), post_visible=False)
    report_service.queue.return_value = QueuePage([entry], None)

    response = client.get("/mod/reports")

    assert f"Comment on {placeholder}</p>" in response.text
    assert "NGNL" not in response.text
    assert '<p class="removed-label">Removed</p>' in response.text


def test_queue_buttons_reports_only(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORTS)
    post = _post()
    report_service.queue.return_value = QueuePage(
        [_entry(post), _entry(post, _comment(post))], None
    )

    response = client.get("/mod/reports")

    assert "<summary>Remove</summary>" not in response.text
    assert "<summary>Lock</summary>" not in response.text
    assert '<form method="post" action="/mod/reports/item/abc123/approve">' in response.text
    assert '<form method="post" action="/mod/reports/item/abc123/k3x9qa/approve">' in response.text


def test_queue_buttons_with_grants(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORTS, Grant.POST_REMOVE, Grant.POST_LOCK)
    report_service.queue.return_value = QueuePage([_entry()], None)

    response = client.get("/mod/reports")
    text = response.text

    assert '<form method="post" action="/~anime/abc123/mod/remove">' in text
    assert '<form method="post" action="/~anime/abc123/mod/lock">' in text
    # the item's routes read the queue page out of Referer
    assert 'name="back"' not in text
    assert 'id="queue-remove-reason-post-abc123"' in text
    assert 'id="queue-lock-reason-post-abc123"' in text


def test_queue_buttons_removed_locked(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORTS, Grant.COMMENT_REMOVE, Grant.COMMENT_LOCK)
    post = _post()
    comment = _comment(post, removed_at=AT, locked_at=AT)
    report_service.queue.return_value = QueuePage([_entry(post, comment)], None)

    response = client.get("/mod/reports")

    # already removed: no Remove; locked: Unlock
    assert "<summary>Remove</summary>" not in response.text
    assert (
        '<form method="post" action="/~anime/abc123/comments/k3x9qa/mod/unlock">' in response.text
    )


def test_queue_forms_plain(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    _log_in(client, auth, Grant.ALL)
    post = _post()
    report_service.queue.return_value = QueuePage(
        [_entry(post), _entry(post, _comment(post))], None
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
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.ALL)
    first = _post()
    second = _post("def456")
    entries = [
        _entry(first),
        _entry(second),
        _entry(first, _comment(first)),
        _entry(first, _comment(first, "m4p2rt")),
    ]
    report_service.queue.return_value = QueuePage(entries, None)

    response = client.get("/mod/reports")

    ids = re.findall(r'\bid="([^"]+)"', response.text)
    assert len(ids) == len(set(ids))
    assert sum(identifier.startswith("queue-") for identifier in ids) == 12


def test_queue_move(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    _log_in(client, auth, Grant.REPORTS, Grant.POST_MOVE)
    post = _post()
    report_service.queue.return_value = QueuePage(
        [_entry(post), _entry(post, _comment(post))], None
    )

    text = client.get("/mod/reports").text

    # the post's entry alone, though the comment's is on the same post
    assert text.count("<summary>Move</summary>") == 1
    form = text[text.index('<form method="post" action="/~anime/abc123/mod/move">') :]
    form = form[: form.index("</form>")]
    assert re.findall(r"<option.*</option>", form) == [
        '<option value=""></option>',
        '<option value="manga">~manga</option>',
    ]
    assert 'id="queue-move-reason-post-abc123" name="reason"' in form


def test_queue_move_needs_grant(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORTS, Grant.POST_REMOVE, Grant.POST_LOCK)
    report_service.queue.return_value = QueuePage([_entry()], None)

    assert "<summary>Move</summary>" not in client.get("/mod/reports").text


def test_queue_reply_links(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    _log_in(client, auth, Grant.REPORTS, Grant.MODMAIL)
    entry = _entry(
        open=[_view(reply_slugs=["convaaaa", "convbbbb"])],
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
    # a closed report: its conversations, no Reply
    assert "/mod/reports/reply/rep00001" not in text
    assert '<a href="/mod/mail/convcccc">Conversation</a>' in text


def test_queue_no_reply_without_modmail(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORTS)
    entry = _entry(open=[_view(reply_slugs=["convaaaa"])])
    report_service.queue.return_value = QueuePage([entry], None)

    text = client.get("/mod/reports").text

    assert "report-replies" not in text
    assert "/mod/mail/convaaaa" not in text


def test_approve_post(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    holder = _log_in(client, auth, Grant.REPORTS)
    report_service.approve.return_value = (_post(), None)

    response = client.post("/mod/reports/item/abc123/approve")

    # no origin: the post, not the queue
    assert response.status_code == 303
    assert response.headers["location"] == _post().url_path
    report_service.approve.assert_awaited_once_with(
        actor=holder, post_slug="abc123", comment_slug=None, origin=ORIGIN
    )


def test_approve_comment(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    holder = _log_in(client, auth, Grant.REPORTS)
    post = _post()
    report_service.approve.return_value = (post, _comment(post))

    response = client.post("/mod/reports/item/abc123/k3x9qa/approve")

    assert response.status_code == 303
    assert response.headers["location"] == f"{post.url_path}#comment-k3x9qa"
    report_service.approve.assert_awaited_once_with(
        actor=holder, post_slug="abc123", comment_slug="k3x9qa", origin=ORIGIN
    )


def test_approve_post_origin_post_page(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORTS)
    post = _post()
    report_service.approve.return_value = (post, None)

    response = client.post(
        "/mod/reports/item/ABC123/approve", headers={"referer": "http://testserver/~anime/abc123"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path


def test_approve_comment_origin_post_page(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORTS)
    post = _post()
    report_service.approve.return_value = (post, _comment(post))

    response = client.post(
        "/mod/reports/item/abc123/K3X9QA/approve",
        headers=HTMX | {"referer": "http://testserver/~anime/abc123"},
    )

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == f"{post.url_path}#comment-k3x9qa"


@pytest.mark.parametrize(
    ("url", "comment"),
    [
        ("/mod/reports/item/abc123/approve", False),
        ("/mod/reports/item/abc123/k3x9qa/approve", True),
    ],
)
@pytest.mark.parametrize(
    "location",
    ["/~anime?sort=new", "/mod/reports?after=abc123", "/mod/mail/cv2abc34", "/mod/log"],
)
def test_approve_origin(
    client: TestClient,
    auth: MagicMock,
    report_service: MagicMock,
    url: str,
    comment: bool,
    location: str,
) -> None:
    _log_in(client, auth, Grant.REPORTS)
    post = _post()
    report_service.approve.return_value = (post, _comment(post) if comment else None)

    response = client.post(url, headers={"referer": f"http://testserver{location}"})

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
    client: TestClient, auth: MagicMock, report_service: MagicMock, headers: dict[str, str]
) -> None:
    _log_in(client, auth, Grant.REPORTS)
    post = _post()
    report_service.approve.return_value = (post, None)

    response = client.post("/mod/reports/item/abc123/approve", headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path


def test_approve_ignores_back(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORTS)
    post = _post()
    report_service.approve.return_value = (post, None)

    # the old token; the route reads only Referer
    response = client.post(
        "/mod/reports/item/abc123/approve",
        data={"back": "mail-cv2abc34"},
        headers={"referer": "http://testserver/mod/reports"},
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


def test_approve_refused(client: TestClient, logged_in: Viewer, report_service: MagicMock) -> None:
    report_service.approve.side_effect = NotAllowed
    assert client.post("/mod/reports/item/abc123/approve").status_code == 403

    report_service.approve.side_effect = PostNotFound("abc123")
    assert client.post("/mod/reports/item/abc123/approve").status_code == 404


def test_nav_link_and_count(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    holder = _log_in(client, auth, Grant.REPORTS)
    report_service.open_count.return_value = 3

    response = client.get("/mod/reports")

    assert (
        '<li><a href="/mod/reports" aria-current="page">Reports</a>'
        ' <span class="unread-count unread-count-mod">3</span></li>'
    ) in response.text
    report_service.open_count.assert_awaited_once_with(holder)


def test_nav_link_no_count(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    _log_in(client, auth, Grant.REPORTS)

    response = client.get("/mod/reports")

    assert '<li><a href="/mod/reports" aria-current="page">Reports</a></li>' in response.text


def test_nav_no_link_for_member(
    client: TestClient, logged_in: Viewer, report_service: MagicMock
) -> None:
    response = client.get("/")

    assert 'href="/mod/reports"' not in response.text
    report_service.open_count.assert_not_awaited()


def test_queue_reasons_link(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    _log_in(client, auth, Grant.REPORTS, Grant.REPORT_REASONS)

    response = client.get("/mod/reports")

    assert '<a href="/mod/reports/reasons">Report reasons</a>' in response.text


def test_queue_no_reasons_link(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORTS)

    response = client.get("/mod/reports")

    assert "/mod/reports/reasons" not in response.text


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


def test_reasons_logged_out(client: TestClient, report_service: MagicMock) -> None:
    response = client.get("/mod/reports/reasons")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    report_service.reasons.assert_not_awaited()


def test_reasons_not_allowed(
    client: TestClient, logged_in: Viewer, report_service: MagicMock
) -> None:
    report_service.reasons.side_effect = NotAllowed

    assert client.get("/mod/reports/reasons").status_code == 403


def test_reasons_page(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    editor = _log_in(client, auth, Grant.REPORT_REASONS)
    report_service.reasons.return_value = _reasons()

    response = client.get("/mod/reports/reasons")
    text = response.text

    assert response.status_code == 200
    assert "<title>Report reasons" in text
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


def test_reasons_page_ids_unique(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORT_REASONS)
    report_service.reasons.return_value = _reasons()

    response = client.get("/mod/reports/reasons")

    ids = re.findall(r'\bid="([^"]+)"', response.text)
    assert len(ids) == len(set(ids))


def test_add_reason(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    editor = _log_in(client, auth, Grant.REPORT_REASONS)

    response = client.post(
        "/mod/reports/reasons", data={"label": "Off topic", "description": "Elsewhere"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports/reasons"
    report_service.add_reason.assert_awaited_once_with(
        actor=editor, label="Off topic", description="Elsewhere", origin=ORIGIN
    )


def test_add_reason_logged_out(client: TestClient, report_service: MagicMock) -> None:
    response = client.post("/mod/reports/reasons", data={"label": "Off topic"})

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    report_service.add_reason.assert_not_awaited()


def test_add_reason_not_allowed(
    client: TestClient, logged_in: Viewer, report_service: MagicMock
) -> None:
    report_service.add_reason.side_effect = NotAllowed

    assert client.post("/mod/reports/reasons", data={"label": "x"}).status_code == 403


def test_add_reason_invalid(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    _log_in(client, auth, Grant.REPORT_REASONS)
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


def test_edit_reason(client: TestClient, auth: MagicMock, report_service: MagicMock) -> None:
    editor = _log_in(client, auth, Grant.REPORT_REASONS)

    response = client.post(
        "/mod/reports/reasons/spam", data={"label": "Spam or ads", "description": ""}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports/reasons"
    report_service.edit_reason.assert_awaited_once_with(
        actor=editor, slug="spam", label="Spam or ads", description="", origin=ORIGIN
    )


def test_edit_reason_logged_out(client: TestClient, report_service: MagicMock) -> None:
    response = client.post("/mod/reports/reasons/spam", data={"label": "x"})

    assert response.headers["location"] == "/login"
    report_service.edit_reason.assert_not_awaited()


def test_edit_reason_unknown(
    client: TestClient, logged_in: Viewer, report_service: MagicMock
) -> None:
    report_service.edit_reason.side_effect = ReportReasonNotFound("nope")

    assert client.post("/mod/reports/reasons/nope", data={"label": "x"}).status_code == 404


def test_edit_reason_invalid(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORT_REASONS)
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


@pytest.mark.parametrize(
    ("change", "retired"), [("retire", True), ("restore", False), ("RETIRE", None)]
)
def test_retire_routes(
    client: TestClient,
    auth: MagicMock,
    report_service: MagicMock,
    change: str,
    retired: bool | None,
) -> None:
    editor = _log_in(client, auth, Grant.REPORT_REASONS)

    response = client.post(f"/mod/reports/reasons/spam/{change}")

    if retired is None:
        assert response.status_code == 404
        report_service.set_reason_retired.assert_not_awaited()
        return
    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports/reasons"
    report_service.set_reason_retired.assert_awaited_once_with(
        actor=editor, slug="spam", retired=retired, origin=ORIGIN
    )
    report_service.move_reason.assert_not_awaited()


@pytest.mark.parametrize(("change", "up"), [("up", True), ("down", False)])
def test_move_routes(
    client: TestClient, auth: MagicMock, report_service: MagicMock, change: str, up: bool
) -> None:
    editor = _log_in(client, auth, Grant.REPORT_REASONS)

    response = client.post(f"/mod/reports/reasons/spam/{change}")

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports/reasons"
    report_service.move_reason.assert_awaited_once_with(
        actor=editor, slug="spam", up=up, origin=ORIGIN
    )
    report_service.set_reason_retired.assert_not_awaited()


def test_change_reason_logged_out(client: TestClient, report_service: MagicMock) -> None:
    response = client.post("/mod/reports/reasons/spam/up")

    assert response.headers["location"] == "/login"
    report_service.move_reason.assert_not_awaited()


def test_change_reason_not_allowed(
    client: TestClient, logged_in: Viewer, report_service: MagicMock
) -> None:
    report_service.move_reason.side_effect = NotAllowed

    assert client.post("/mod/reports/reasons/spam/down").status_code == 403


def test_change_reason_unknown(
    client: TestClient, logged_in: Viewer, report_service: MagicMock
) -> None:
    report_service.set_reason_retired.side_effect = ReportReasonNotFound("nope")

    assert client.post("/mod/reports/reasons/nope/retire").status_code == 404


# replying to a reporter

REPLY_URL = "/mod/reports/reply/rep11111"


def _target(comment: bool = False) -> Report:
    post = _post()
    report = Report(id=31, slug="rep11111", text="rude reply", reporter_id=21)
    set_committed_value(
        report, "reasons", [ReportReason(id=1, slug="spam", label="Spam", position=1)]
    )
    set_committed_value(report, "post", None if comment else post)
    set_committed_value(report, "comment", _comment(post) if comment else None)
    if comment:
        set_committed_value(report.comment, "post", post)
    set_committed_value(report, "reporter", User(id=21, username="Reporter"))
    return report


@pytest.mark.parametrize("method", ["get", "post"])
def test_reply_logged_out(client: TestClient, modmail_service: MagicMock, method: str) -> None:
    response = client.request(method, REPLY_URL)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    modmail_service.report_reply_target.assert_not_awaited()
    modmail_service.reply_to_report.assert_not_awaited()


def test_reply_page(client: TestClient, auth: MagicMock, modmail_service: MagicMock) -> None:
    holder = _log_in(client, auth, Grant.REPORTS, Grant.MODMAIL)
    report = _target()
    modmail_service.report_reply_target.return_value = report

    response = client.get("/mod/reports/reply/REP11111")

    assert response.status_code == 200
    modmail_service.report_reply_target.assert_awaited_once_with(holder, "REP11111")
    text = response.text
    assert f'Report of <a href="{report.post.url_path}">this post</a>.' in text  # type: ignore[union-attr]
    assert '<p class="report-reasons">Spam</p>' in text
    assert '<p class="report-text">rude reply</p>' in text
    assert 'action="/mod/reports/reply/rep11111"' in text
    assert 'id="kind-team" name="kind" type="radio" value="team" checked' in text
    assert 'value="team_named">' in text
    assert "private_note" not in text
    # the page doesn't name the reporter
    assert "Reporter" not in text


def test_reply_page_comment(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORTS, Grant.MODMAIL)
    report = _target(comment=True)
    modmail_service.report_reply_target.return_value = report

    text = client.get(REPLY_URL).text

    assert f'<a href="{_post().url_path}#comment-k3x9qa">this comment</a>' in text


def test_reply_page_refused(
    client: TestClient, logged_in: Viewer, modmail_service: MagicMock
) -> None:
    modmail_service.report_reply_target.side_effect = NotAllowed
    assert client.get(REPLY_URL).status_code == 403

    modmail_service.report_reply_target.side_effect = ReportNotFound("rep11111")
    assert client.get(REPLY_URL).status_code == 404


def test_reply_send(client: TestClient, auth: MagicMock, modmail_service: MagicMock) -> None:
    holder = _log_in(client, auth, Grant.REPORTS, Grant.MODMAIL)
    modmail_service.reply_to_report.return_value = Conversation(id=3, slug="convaaaa")

    response = client.post(REPLY_URL, data={"text": "Thanks", "kind": "team_named"})

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/mail/convaaaa"
    modmail_service.reply_to_report.assert_awaited_once_with(
        actor=holder,
        report_slug="rep11111",
        text="Thanks",
        kind=TeamKind.TEAM_NAMED,
        origin=ORIGIN,
    )


def test_reply_send_default_kind(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORTS, Grant.MODMAIL)
    modmail_service.reply_to_report.return_value = Conversation(id=3, slug="convaaaa")

    client.post(REPLY_URL, data={"text": "Thanks"})

    assert modmail_service.reply_to_report.await_args is not None
    assert modmail_service.reply_to_report.await_args.kwargs["kind"] == TeamKind.TEAM


@pytest.mark.parametrize("kind", ["private_note", "bogus"])
def test_reply_send_kind_refused(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock, kind: str
) -> None:
    _log_in(client, auth, Grant.REPORTS, Grant.MODMAIL)

    response = client.post(REPLY_URL, data={"text": "Thanks", "kind": kind})

    assert response.status_code == 422
    modmail_service.reply_to_report.assert_not_awaited()


def test_reply_send_invalid(
    client: TestClient,
    auth: MagicMock,
    modmail_service: MagicMock,
    preview_service: MagicMock,
) -> None:
    holder = _log_in(client, auth, Grant.REPORTS, Grant.MODMAIL)
    modmail_service.reply_to_report.side_effect = TeamMessageInvalid(
        {"text": "too long", "kind": "team_named"}, {"text": "Too long."}
    )
    modmail_service.report_reply_target.return_value = _target()
    preview_service.form_preview.return_value = "<p>too long</p>"

    response = client.post(REPLY_URL, data={"text": "too long", "kind": "team_named"})

    assert response.status_code == 422
    modmail_service.report_reply_target.assert_awaited_once_with(holder, "rep11111")
    preview_service.form_preview.assert_awaited_once_with("too long")
    text = response.text
    assert ">too long</textarea>" in text
    assert '<p class="form-error" id="text-error">Too long.</p>' in text
    assert 'value="team_named" checked' in text
    assert "<p>too long</p>" in text


def test_reply_send_refused(
    client: TestClient, logged_in: Viewer, modmail_service: MagicMock
) -> None:
    modmail_service.reply_to_report.side_effect = NotAllowed
    assert client.post(REPLY_URL, data={"text": "x"}).status_code == 403

    modmail_service.reply_to_report.side_effect = ReportNotFound("rep11111")
    assert client.post(REPLY_URL, data={"text": "x"}).status_code == 404


def _header(html: str) -> str:
    start = html.index('<header id="site-header">')
    return html[start : html.index("</header>", start)]


def test_reasons_page_reports_tab(
    client: TestClient, auth: MagicMock, report_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORT_REASONS, Grant.REPORTS)
    report_service.reasons.return_value = _reasons()

    text = client.get("/mod/reports/reasons").text

    assert '<a href="/mod/reports" aria-current="page">Reports</a>' in text
    assert '<h2 class="heading-mod">Report reasons</h2>' in text
    assert '<div class="site-header-context"></div>' in _header(text)


def test_reply_page_reports_tab(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    _log_in(client, auth, Grant.REPORTS, Grant.MODMAIL)
    modmail_service.report_reply_target.return_value = _target()

    text = client.get("/mod/reports/reply/REP11111").text

    assert '<a href="/mod/reports" aria-current="page">Reports</a>' in text
    assert '<div class="site-header-context"></div>' in _header(text)
