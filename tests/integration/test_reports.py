import re
from collections.abc import Callable
from typing import NamedTuple

import httpx2
import pytest

from tests.integration.conftest import BASE_URL, Member

HTMX = {"HX-Request": "true"}


class Cast(NamedTuple):
    """A: author. B: another member. C: reporter."""

    a: Member
    b: Member
    c: Member


@pytest.fixture
def cast(register: Callable[[], Member]) -> Cast:
    return Cast(register(), register(), register())


def _new_post(client: httpx2.Client, title: str) -> str:
    """Submit a text post to ~anime and return its titled path."""
    response = client.post(
        "/submit", data={"group": "anime", "title": title, "text": "Body words", "tags": ""}
    )
    assert response.status_code == 303
    return response.headers["location"]


def _slugless(post_path: str) -> str:
    return post_path.rpartition("/")[0]


def _new_comment(client: httpx2.Client, post_path: str, text: str) -> str:
    """Comment on the post and return the comment's slug."""
    response = client.post(f"{_slugless(post_path)}/comments", data={"text": text, "tags": ""})
    assert response.status_code == 303
    return response.headers["location"].rpartition("#comment-")[2]


def _reason_slugs(html: str, suffix: str) -> list[str]:
    """Return the reason checkboxes' values in the report form with `suffix`."""
    return re.findall(
        rf'id="report-reason-{suffix}-[^"]+" name="reasons" type="checkbox" value="([^"]+)"', html
    )


def _without_times(html: str) -> str:
    """Return `html` with the text of each <time> element dropped: ages change between loads."""
    return re.sub(r"(<time[^>]*>)[^<]*(</time>)", r"\1\2", html)


@pytest.fixture
def reported(cast: Cast) -> tuple[str, str]:
    """A's post and A's comment on it; return the post path and the comment slug."""
    post_path = _new_post(cast.a.client, "Reports test post")
    return post_path, _new_comment(cast.a.client, post_path, "A comment to report")


def _grant(admin_client: httpx2.Client, username: str, *grants: str) -> None:
    response = admin_client.post(f"/user/{username}/grants", data={"grants": list(grants)})
    assert response.status_code == 303


def _queue_entry(client: httpx2.Client, item_url: str) -> str | None:
    """Return the queue entry linking to `item_url` on the first page, or None."""
    response = client.get("/mod/reports")
    assert response.status_code == 200
    for entry in response.text.split('<li class="report-entry">')[1:]:
        if f'<a href="{item_url}">View in place</a>' in entry:
            return entry
    return None


def _queue_count(client: httpx2.Client) -> int:
    """Return the open entry count beside the Reports link; 0 when none shows."""
    match = re.search(
        r'href="/mod/reports" aria-current="page">Reports</a>'
        r'(?: <span class="unread-count unread-count-mod">(\d+)</span>)?',
        client.get("/mod/reports").text,
    )
    assert match is not None
    return int(match.group(1) or 0)


def test_report_comment(cast: Cast, reported: tuple[str, str]) -> None:
    post_path, slug = reported
    page = cast.c.client.get(post_path).text
    reasons = _reason_slugs(page, slug)
    assert len(reasons) >= 2

    response = cast.c.client.post(
        f"{_slugless(post_path)}/comments/{slug}/report",
        data={"reasons": reasons[:2], "text": "Rude and spammy"},
    )

    assert response.status_code == 200
    assert f'<details class="report-control" name="actions-{slug}" open>' in response.text
    assert (
        f'<p id="report-form-{slug}" class="report-sent" role="status">Report sent.</p>'
        in response.text
    )


def test_report_comment_htmx(cast: Cast, reported: tuple[str, str]) -> None:
    post_path, slug = reported

    response = cast.c.client.post(
        f"{_slugless(post_path)}/comments/{slug}/report", data={"text": "Rude"}, headers=HTMX
    )

    assert response.status_code == 200
    assert response.text.strip() == (
        f'<p id="report-form-{slug}" class="report-sent" role="status">Report sent.</p>'
    )


def test_report_twice(cast: Cast, reported: tuple[str, str]) -> None:
    post_path, _ = reported
    url = f"{_slugless(post_path)}/report"

    assert cast.c.client.post(url, data={"text": "Off topic"}).status_code == 200
    response = cast.c.client.post(url, data={"text": "Still off topic"}, headers=HTMX)

    assert response.status_code == 422
    assert '<p class="form-error" role="alert">You already reported this.</p>' in response.text
    assert 'value="Still off topic"' in response.text


def test_report_own(cast: Cast, reported: tuple[str, str]) -> None:
    post_path, slug = reported

    assert "report-control" not in cast.a.client.get(post_path).text
    response = cast.a.client.post(
        f"{_slugless(post_path)}/comments/{slug}/report", data={"text": "x"}
    )

    assert response.status_code == 403


def test_no_trace_for_author(cast: Cast, reported: tuple[str, str]) -> None:
    post_path, slug = reported
    before_a = _without_times(cast.a.client.get(post_path).text)
    before_b = _without_times(cast.b.client.get(post_path).text)

    reasons = _reason_slugs(cast.c.client.get(post_path).text, slug)
    for url in (f"{_slugless(post_path)}/report", f"{_slugless(post_path)}/comments/{slug}/report"):
        response = cast.c.client.post(url, data={"reasons": reasons[:1], "text": "Report text"})
        assert response.status_code == 200

    assert _without_times(cast.a.client.get(post_path).text) == before_a
    assert _without_times(cast.b.client.get(post_path).text) == before_b


# the queue


def test_queue_flow(
    cast: Cast,
    reported: tuple[str, str],
    admin_client: httpx2.Client,
    register: Callable[[], Member],
) -> None:
    post_path, slug = reported
    _grant(admin_client, cast.b.username, "reports", "comment.remove")
    reporters = [cast.c, register(), register()]
    reasons = _reason_slugs(cast.c.client.get(post_path).text, slug)
    url = f"{_slugless(post_path)}/comments/{slug}/report"
    for reporter, chosen in zip(reporters, [reasons[:2], reasons[:1], []], strict=True):
        response = reporter.client.post(url, data={"reasons": chosen, "text": "Bad comment"})
        assert response.status_code == 200
    item_url = f"{post_path}#comment-{slug}"

    page = cast.b.client.get("/mod/reports").text
    entry = _queue_entry(cast.b.client, item_url)

    assert entry is not None
    assert '<p class="report-entry-count">3 reports</p>' in entry
    assert re.search(r"<li>[^<]+: 2</li><li>[^<]+: 1</li>", entry)
    for reporter in reporters:
        assert reporter.username not in page

    response = cast.b.client.post(
        f"{_slugless(post_path)}/comments/{slug}/mod/remove",
        data={"reason": "Abusive"},
        headers={"referer": f"{BASE_URL}/mod/reports"},
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports"
    assert _queue_entry(cast.b.client, item_url) is None
    assert "Removed by" in cast.b.client.get(post_path).text


def test_reply_reveals_reporter(
    cast: Cast, reported: tuple[str, str], admin_client: httpx2.Client
) -> None:
    post_path, slug = reported
    _grant(admin_client, cast.b.username, "reports", "modmail")
    response = cast.c.client.post(
        f"{_slugless(post_path)}/comments/{slug}/report", data={"text": "Rude"}
    )
    assert response.status_code == 200
    item_url = f"{post_path}#comment-{slug}"
    entry = _queue_entry(cast.b.client, item_url)
    assert entry is not None
    assert cast.c.username not in entry
    match = re.search(r'<a href="(/mod/reports/reply/[^"]+)">Reply</a>', entry)
    assert match is not None
    reply_url = match.group(1)
    assert cast.b.client.get(reply_url).status_code == 200

    response = cast.b.client.post(
        reply_url, data={"text": "Thanks, looking into it.", "kind": "team"}
    )

    assert response.status_code == 303
    conversation = response.headers["location"].removeprefix("/mod/mail/")
    messages = cast.c.client.get("/messages").text
    assert f'href="/messages/{conversation}">About your report</a>' in messages
    page = cast.c.client.get(f"/messages/{conversation}").text
    assert '<span class="message-author">Moderation team</span>' in page
    assert f'About your report of <a href="{item_url}" rel="nofollow ugc">this comment</a>:' in page
    assert "Thanks, looking into it." in page
    assert cast.b.username not in page
    entry = _queue_entry(cast.b.client, item_url)
    # still open, now with the reporter's name and the conversation
    assert entry is not None
    assert '<p class="report-entry-count">1 report</p>' in entry
    assert f'<a class="report-reporter" href="/user/{cast.c.username}">' in entry
    assert f'<a href="/mod/mail/{conversation}">Conversation</a>' in entry
    team_page = " ".join(cast.b.client.get(f"/mod/mail/{conversation}").text.split())
    assert '<h2 class="mail-reference-heading">Reported comment</h2>' in team_page
    assert '<p class="report-text">Rude</p>' in team_page
    assert f'action="/mod/reports/item/{post_path.split("/")[2]}/{slug}/approve"' in team_page


def test_approve_and_rereport(
    cast: Cast,
    reported: tuple[str, str],
    admin_client: httpx2.Client,
    register: Callable[[], Member],
) -> None:
    post_path, _ = reported
    _grant(admin_client, cast.b.username, "reports")
    url = f"{_slugless(post_path)}/report"
    assert cast.c.client.post(url, data={"text": "Wrong group"}).status_code == 200
    assert _queue_entry(cast.b.client, post_path) is not None

    post_slug = _slugless(post_path).rpartition("/")[2]
    response = cast.b.client.post(
        f"/mod/reports/item/{post_slug}/approve", headers={"referer": f"{BASE_URL}/mod/reports"}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports"
    assert _queue_entry(cast.b.client, post_path) is None

    assert register().client.post(url, data={"text": "Still wrong"}).status_code == 200
    entry = _queue_entry(cast.b.client, post_path)

    assert entry is not None
    assert '<p class="report-entry-count">1 report</p>' in entry
    assert "<summary>Earlier reports (1)</summary>" in entry
    assert '<span class="report-outcome">approved</span>' in entry


def test_lock_keeps_reports_open(
    cast: Cast, reported: tuple[str, str], admin_client: httpx2.Client
) -> None:
    post_path, _ = reported
    _grant(admin_client, cast.b.username, "reports", "post.lock")
    assert (
        cast.c.client.post(f"{_slugless(post_path)}/report", data={"text": "x"}).status_code == 200
    )

    response = cast.b.client.post(
        f"{_slugless(post_path)}/mod/lock",
        data={"reason": ""},
        headers={"referer": f"{BASE_URL}/mod/reports"},
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports"
    entry = _queue_entry(cast.b.client, post_path)
    assert entry is not None
    assert '<p class="locked-label">Locked</p>' in entry


def test_author_delete_clears_entry(
    cast: Cast, reported: tuple[str, str], admin_client: httpx2.Client
) -> None:
    post_path, slug = reported
    _grant(admin_client, cast.b.username, "reports")
    comment_url = f"{_slugless(post_path)}/comments/{slug}"
    assert cast.c.client.post(f"{comment_url}/report", data={"text": "x"}).status_code == 200
    item_url = f"{post_path}#comment-{slug}"
    assert _queue_entry(cast.b.client, item_url) is not None

    assert cast.a.client.post(f"{comment_url}/delete").status_code == 303

    assert _queue_entry(cast.b.client, item_url) is None


def test_removed_post_entry_needs_remove_grant(
    cast: Cast,
    reported: tuple[str, str],
    admin_client: httpx2.Client,
    register: Callable[[], Member],
) -> None:
    post_path, _ = reported
    d = register()
    _grant(admin_client, cast.b.username, "reports")
    _grant(admin_client, d.username, "reports", "post.remove")
    assert d.client.post(f"{_slugless(post_path)}/mod/remove").status_code == 303
    # a removed post's path drops the title; only those who can see it can report it
    removed_path = _slugless(post_path)
    assert d.client.post(f"{_slugless(post_path)}/report", data={"text": "x"}).status_code == 200

    assert _queue_entry(d.client, removed_path) is not None
    assert removed_path not in cast.b.client.get("/mod/reports").text


def test_queue_shows_own_reported_comment(
    cast: Cast, reported: tuple[str, str], admin_client: httpx2.Client
) -> None:
    post_path, _ = reported
    _grant(admin_client, cast.b.username, "reports")
    slug = _new_comment(cast.b.client, post_path, "B's own comment")
    before = _queue_count(cast.b.client)
    comment_url = f"{_slugless(post_path)}/comments/{slug}"

    assert cast.c.client.post(f"{comment_url}/report", data={"text": "x"}).status_code == 200

    item_url = f"{post_path}#comment-{slug}"
    assert _queue_entry(cast.b.client, item_url) is not None
    assert _queue_count(cast.b.client) == before + 1
    post_slug = _slugless(post_path).rpartition("/")[2]
    response = cast.b.client.post(f"/mod/reports/item/{post_slug}/{slug}/approve")
    assert response.status_code == 303
    assert _queue_entry(cast.b.client, item_url) is None


def test_queue_needs_grant(cast: Cast, reported: tuple[str, str]) -> None:
    post_path, slug = reported
    url = f"{_slugless(post_path)}/comments/{slug}/report"
    assert cast.c.client.post(url, data={"text": "x"}).status_code == 200

    assert cast.a.client.get("/mod/reports").status_code == 403
    assert cast.b.client.get("/mod/reports").status_code == 403


# reports on the item page


def _report_three_times(
    reported: tuple[str, str], cast: Cast, register: Callable[[], Member], text: str
) -> str:
    """Report A's comment from C and two new members; return the comment's report URL."""
    post_path, slug = reported
    url = f"{_slugless(post_path)}/comments/{slug}/report"
    for reporter in (cast.c, register(), register()):
        assert reporter.client.post(url, data={"text": text}).status_code == 200
    return url


def test_item_page_shows_closed_reports(
    cast: Cast,
    reported: tuple[str, str],
    admin_client: httpx2.Client,
    register: Callable[[], Member],
) -> None:
    post_path, slug = reported
    _grant(admin_client, cast.b.username, "reports", "comment.remove")
    _report_three_times(reported, cast, register, "Abusive")
    response = cast.b.client.post(
        f"{_slugless(post_path)}/comments/{slug}/mod/remove",
        headers={"referer": f"{BASE_URL}/mod/reports"},
    )
    assert response.status_code == 303

    page = cast.b.client.get(post_path).text

    assert f'<details class="report-control" name="actions-{slug}">' in page
    assert "<summary>Report (3)</summary>" in page
    assert page.count('<span class="report-outcome">removed</span>') == 3
    assert f"item-approve-{slug}" not in page


def test_item_page_approve(
    cast: Cast,
    reported: tuple[str, str],
    admin_client: httpx2.Client,
    register: Callable[[], Member],
) -> None:
    post_path, slug = reported
    _grant(admin_client, cast.b.username, "reports")
    _report_three_times(reported, cast, register, "Off topic")
    page = cast.b.client.get(post_path).text
    assert '<summary>Report <span class="report-count-open">(3, 3 open)</span></summary>' in page
    action = re.search(
        rf'id="item-approve-{slug}" class="item-approve" method="post" action="([^"]+)"', page
    )
    assert action is not None

    response = cast.b.client.post(action.group(1), headers={"referer": f"{BASE_URL}{post_path}"})

    assert response.status_code == 303
    assert response.headers["location"] == f"{post_path}#comment-{slug}"
    page = cast.b.client.get(post_path).text
    assert "<summary>Report (3)</summary>" in page
    assert page.count('<span class="report-outcome">approved</span>') == 3
    assert _queue_entry(cast.b.client, f"{post_path}#comment-{slug}") is None


def test_item_page_no_trace_for_non_holder(
    cast: Cast, reported: tuple[str, str], register: Callable[[], Member]
) -> None:
    post_path, _ = reported
    _report_three_times(reported, cast, register, "Distinctive report words")
    assert (
        cast.c.client.post(f"{_slugless(post_path)}/report", data={"text": "x"}).status_code == 200
    )

    for client in (cast.a.client, cast.b.client):
        page = client.get(post_path).text
        assert "<summary>Report (" not in page
        assert "report-count-open" not in page
        assert "Distinctive report words" not in page
        assert "report-list" not in page
        assert "report-reasons" not in page
        assert "item-approve" not in page


def _add_reason(client: httpx2.Client, label: str, description: str = "") -> str:
    """Add a report reason and return its slug."""
    response = client.post(
        "/mod/reports/reasons", data={"label": label, "description": description}
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/mod/reports/reasons"
    match = re.search(
        rf'<li class="report-reason-row" id="reason-([^"]+)">(?:(?!</li>).)*?value="{label}"',
        client.get("/mod/reports/reasons").text,
        re.S,
    )
    assert match is not None
    return match.group(1)


def test_add_reason_appears_in_form(
    cast: Cast, reported: tuple[str, str], admin_client: httpx2.Client
) -> None:
    post_path, slug = reported
    _grant(admin_client, cast.b.username, "report.reasons")
    label = f"Reason {cast.b.username}"
    assert cast.c.client.get("/mod/reports/reasons").status_code == 403

    reason = _add_reason(cast.b.client, label, "Shown under the label")

    page = cast.c.client.get(post_path).text
    assert _reason_slugs(page, slug)[-1] == reason
    assert f'<label for="report-reason-{slug}-{reason}">{label}</label>' in page
    assert "Shown under the label" in page
    log = cast.b.client.get("/mod/log").text
    assert f"added the report reason &#34;{label}&#34;" in log
    # retired, so later runs' forms don't grow
    response = cast.b.client.post(f"/mod/reports/reasons/{reason}/retire")
    assert response.status_code == 303


def test_retired_reason_hidden_but_kept_on_reports(
    cast: Cast, reported: tuple[str, str], admin_client: httpx2.Client
) -> None:
    post_path, slug = reported
    _grant(admin_client, cast.b.username, "reports", "report.reasons")
    label = f"Retiring {cast.b.username}"
    reason = _add_reason(cast.b.client, label)
    response = cast.c.client.post(
        f"{_slugless(post_path)}/comments/{slug}/report", data={"reasons": [reason]}
    )
    assert response.status_code == 200

    response = cast.b.client.post(f"/mod/reports/reasons/{reason}/retire")

    assert response.status_code == 303
    assert reason not in _reason_slugs(cast.c.client.get(post_path).text, slug)
    row = cast.b.client.get("/mod/reports/reasons").text
    assert re.search(rf'id="reason-{reason}">\s*<p class="retired-label">Retired</p>', row)
    entry = _queue_entry(cast.b.client, f"{post_path}#comment-{slug}")
    assert entry is not None
    assert f'<span class="report-reasons">{label}</span>' in entry
