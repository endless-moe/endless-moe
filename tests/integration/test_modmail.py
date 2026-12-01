import re
import secrets
from collections.abc import Callable
from typing import NamedTuple

import httpx2
import pytest

from tests.integration.conftest import Member


class Cast(NamedTuple):
    """A: a member. B and D: hold "Modmail". C: another member."""

    a: Member
    b: Member
    c: Member
    d: Member


@pytest.fixture
def cast(admin_client: httpx2.Client, register: Callable[[], Member]) -> Cast:
    a, b, c, d = register(), register(), register(), register()
    for holder in (b, d):
        response = admin_client.post(
            f"/user/{holder.username}/grants", data={"grants": ["modmail"]}
        )
        assert response.status_code == 303
    return Cast(a, b, c, d)


def _flat(html: str) -> str:
    """Return `html` with each run of whitespace made one space."""
    return " ".join(html.split())


def _to_team(member: Member, text: str = "Why was my post removed?") -> tuple[str, str]:
    """Start a conversation from `member` to the team; return its slug and subject."""
    subject = f"Question {secrets.token_hex(4)}"
    response = member.client.post("/messages/mods", data={"subject": subject, "text": text})
    assert response.status_code == 303
    return response.headers["location"].removeprefix("/messages/"), subject


def _team_reply(holder: Member, slug: str, text: str, kind: str = "team") -> None:
    response = holder.client.post(f"/mod/mail/{slug}/reply", data={"text": text, "kind": kind})
    assert response.status_code == 303


def _modmail_count(member: Member) -> int:
    """Return the unread count beside `member`'s Modmail link; the link must be there."""
    match = re.search(
        r'<a class="logged-in-user-modmail" href="/mod/mail">Modmail</a>'
        r'(?: <span class="unread-count unread-count-mod">(\d+)</span>)?',
        member.client.get("/").text,
    )
    assert match is not None
    return int(match.group(1) or 0)


def _messages_count(member: Member) -> int:
    match = re.search(
        r'<a class="logged-in-user-messages" href="/messages">Messages</a>'
        r'(?: <span class="unread-count unread-count-mod">(\d+)</span>)?',
        member.client.get("/").text,
    )
    assert match is not None
    return int(match.group(1) or 0)


def _inbox_row(holder: Member, state: str, slug: str) -> str | None:
    """Return the team inbox row for `slug` under `state` as `holder` sees it, if listed."""
    html = holder.client.get(f"/mod/mail?state={state}").text
    match = re.search(
        rf'<li class="conversation-row[^"]*">\s*<a class="conversation-subject"'
        rf' href="/mod/mail/{slug}">.*?</li>',
        html,
        re.DOTALL,
    )
    return match.group(0) if match else None


def _list_row(member: Member, slug: str) -> str:
    """Return the Messages list row for `slug` as `member` sees it."""
    html = member.client.get("/messages").text
    match = re.search(
        rf'<li class="conversation-row[^"]*">\s*<a class="conversation-subject"'
        rf' href="/messages/{slug}">.*?</li>',
        html,
        re.DOTALL,
    )
    assert match is not None
    return match.group(0)


def _delete_account(member: Member, *, messages: str) -> None:
    data = {
        "password": member.password,
        "username": member.username,
        "content": "keep",
        "messages": messages,
    }
    response = member.client.post("/settings/delete-account", data=data)
    assert response.status_code == 303


def test_user_to_team_flow(cast: Cast) -> None:
    before = _modmail_count(cast.b)

    slug, subject = _to_team(cast.a)

    row = _inbox_row(cast.b, "new", slug)
    assert row is not None
    assert subject in row
    assert "Unread" in row
    assert cast.a.username in row
    assert _modmail_count(cast.b) == before + 1

    page = cast.b.client.get(f"/mod/mail/{slug}").text
    assert "Why was my post removed?" in page
    assert _modmail_count(cast.b) == before

    _team_reply(cast.b, slug, "It broke rule 3.")

    page = cast.a.client.get(f"/messages/{slug}").text
    assert "It broke rule 3." in page
    assert '<span class="message-author">Moderation team</span>' in page
    assert cast.b.username not in page
    assert cast.d.username not in page
    assert _inbox_row(cast.b, "new", slug) is None
    assert _inbox_row(cast.b, "in_progress", slug) is not None


def test_anonymous_reply_hides_moderator(cast: Cast) -> None:
    slug, _ = _to_team(cast.a)

    _team_reply(cast.b, slug, "Anonymous answer.")

    page = cast.a.client.get(f"/messages/{slug}").text
    assert "Anonymous answer." in page
    assert cast.b.username not in page
    assert cast.b.username not in cast.a.client.get("/messages").text
    holder_page = _flat(cast.d.client.get(f"/mod/mail/{slug}").text)
    assert f'(sent by <a class="message-author" href="/user/{cast.b.username}">' in holder_page


def test_named_reply_shows_name(cast: Cast) -> None:
    slug, _ = _to_team(cast.a)

    _team_reply(cast.b, slug, "Named answer.", kind="team_named")

    page = cast.a.client.get(f"/messages/{slug}").text
    assert "Named answer." in page
    assert f'<span class="message-author">Moderation team ({cast.b.username})</span>' in page


def test_private_note_invisible_to_user(cast: Cast) -> None:
    slug, _ = _to_team(cast.a)
    _team_reply(cast.b, slug, "Looking into it.")
    later, _ = _to_team(cast.a, "Another question.")
    cast.a.client.get(f"/messages/{slug}")
    cast.a.client.get(f"/messages/{later}")
    page_before = cast.a.client.get(f"/messages/{slug}").text
    holder_before = _modmail_count(cast.b)
    note = f"Repeat offender {secrets.token_hex(4)}"

    _team_reply(cast.d, slug, note, kind="private_note")

    assert "Unread" not in _list_row(cast.a, slug)
    assert _messages_count(cast.a) == 0
    listing = cast.a.client.get("/messages").text
    assert listing.index(later) < listing.index(slug)
    page = cast.a.client.get(f"/messages/{slug}").text
    assert note not in page
    assert page.count("<article ") == page_before.count("<article ")
    assert cast.d.username not in page

    assert _modmail_count(cast.b) == holder_before + 1
    holder_page = _flat(cast.b.client.get(f"/mod/mail/{slug}").text)
    assert note in holder_page
    assert (
        '<span class="private-note-label">Private note</span>'
        f' <a class="message-author" href="/user/{cast.d.username}">{cast.d.username}</a>'
    ) in holder_page
    assert 'class="message private-note"' in holder_page


def test_archive_and_reopen(cast: Cast) -> None:
    slug, _ = _to_team(cast.a)
    before = _modmail_count(cast.b)

    response = cast.b.client.post(f"/mod/mail/{slug}/archive")

    assert response.status_code == 303
    assert response.headers["location"] == f"/mod/mail/{slug}"
    assert _inbox_row(cast.b, "archived", slug) is not None
    assert _inbox_row(cast.b, "new", slug) is None
    assert _modmail_count(cast.b) == before - 1

    reply = cast.a.client.post(f"/messages/{slug}/reply", data={"text": "Any news?"})
    assert reply.status_code == 303

    assert _inbox_row(cast.b, "in_progress", slug) is not None
    assert _inbox_row(cast.b, "archived", slug) is None
    assert _modmail_count(cast.b) == before

    assert cast.b.client.post(f"/mod/mail/{slug}/archive").status_code == 303
    assert cast.b.client.post(f"/mod/mail/{slug}/unarchive").status_code == 303
    assert _inbox_row(cast.b, "in_progress", slug) is not None


def test_team_to_user(cast: Cast) -> None:
    user_page = cast.b.client.get(f"/user/{cast.a.username}").text
    assert f'href="/mod/mail/to/{cast.a.username}">Message as moderators</a>' in user_page
    subject = f"About your post {secrets.token_hex(4)}"

    response = cast.b.client.post(
        f"/mod/mail/to/{cast.a.username}",
        data={"subject": subject, "text": "Please add a source.", "kind": "team"},
    )

    assert response.status_code == 303
    slug = response.headers["location"].removeprefix("/mod/mail/")
    row = _list_row(cast.a, slug)
    assert subject in row
    assert "Unread" in row
    assert _inbox_row(cast.b, "in_progress", slug) is not None
    page = cast.a.client.get(f"/messages/{slug}").text
    assert "Please add a source." in page
    assert cast.b.username not in page

    refused = cast.b.client.post(
        f"/mod/mail/to/{cast.a.username}",
        data={"subject": subject, "text": "Hidden", "kind": "private_note"},
    )
    assert refused.status_code == 422
    assert cast.b.client.get(f"/mod/mail/to/{cast.b.username}").status_code == 403


def test_inboxes_do_not_mix(cast: Cast) -> None:
    slug, _ = _to_team(cast.a)
    messages_before = _messages_count(cast.b)

    assert cast.b.client.get(f"/mod/mail/{slug}").status_code == 200

    assert slug not in cast.b.client.get("/messages").text
    assert _messages_count(cast.b) == messages_before
    assert cast.b.client.get(f"/messages/{slug}").status_code == 404

    for method, path in [
        ("get", "/mod/mail"),
        ("get", f"/mod/mail/{slug}"),
        ("post", f"/mod/mail/{slug}/reply"),
        ("post", f"/mod/mail/{slug}/archive"),
        ("post", f"/mod/mail/{slug}/unarchive"),
        ("get", f"/mod/mail/to/{cast.a.username}"),
        ("post", f"/mod/mail/to/{cast.a.username}"),
    ]:
        response = cast.c.client.request(method, path, data={"subject": "x", "text": "x"})
        assert response.status_code == 403, (method, path)
    assert "logged-in-user-modmail" not in cast.c.client.get("/").text

    ordinary = cast.a.client.post(
        f"/messages/to/{cast.c.username}", data={"subject": "Hi", "text": "Hello"}
    )
    ordinary_slug = ordinary.headers["location"].removeprefix("/messages/")
    assert cast.b.client.get(f"/mod/mail/{ordinary_slug}").status_code == 404


def test_no_delete_in_team_thread(cast: Cast) -> None:
    slug, _ = _to_team(cast.a)
    _team_reply(cast.b, slug, "Team answer.")
    user_slugs = re.findall(
        r'<article id="message-([a-z0-9]+)"', cast.a.client.get(f"/messages/{slug}").text
    )
    assert len(user_slugs) == 2

    for message_slug in user_slugs:
        assert cast.a.client.post(f"/messages/{slug}/{message_slug}/delete").status_code == 403
        # the holder isn't on the user side
        assert cast.b.client.post(f"/messages/{slug}/{message_slug}/delete").status_code == 404
    page = cast.a.client.get(f"/messages/{slug}").text
    assert "Why was my post removed?" in page
    assert "Team answer." in page


def test_user_account_deletion(cast: Cast) -> None:
    slug, subject = _to_team(cast.a)
    _team_reply(cast.b, slug, "Team answer.")

    _delete_account(cast.a, messages="delete")

    page = _flat(cast.b.client.get(f"/mod/mail/{slug}").text)
    assert 'With <span class="message-author">[deleted]</span>' in page
    assert '<h1 class="heading-main">[deleted]</h1>' in page
    assert subject not in page
    assert "Why was my post removed?" not in page
    assert '<div class="message-text message-deleted">[deleted]</div>' in page
    assert "Team answer." in page
    assert "reply-form" not in page
    for kind in ("team", "team_named", "private_note"):
        response = cast.b.client.post(
            f"/mod/mail/{slug}/reply", data={"text": "Still there?", "kind": kind}
        )
        assert response.status_code == 403
    row = _inbox_row(cast.b, "in_progress", slug)
    assert row is not None
    assert "[deleted]" in row


def test_moderator_account_deletion(cast: Cast) -> None:
    slug, _ = _to_team(cast.a)
    _team_reply(cast.d, slug, "Named by D.", kind="team_named")
    _team_reply(cast.d, slug, "Note by D.", kind="private_note")
    team_subject = f"From the team {secrets.token_hex(4)}"
    started = cast.d.client.post(
        f"/mod/mail/to/{cast.a.username}", data={"subject": team_subject, "text": "Hello A."}
    )
    team_slug = started.headers["location"].removeprefix("/mod/mail/")
    ordinary = cast.d.client.post(
        f"/messages/to/{cast.c.username}",
        data={"subject": "Ordinary", "text": "Ordinary from D."},
    )
    ordinary_path = ordinary.headers["location"]

    _delete_account(cast.d, messages="delete")

    holder_page = _flat(cast.b.client.get(f"/mod/mail/{slug}").text)
    assert "Named by D." in holder_page
    assert "Note by D." in holder_page
    assert '<span class="message-author">Moderation team ([deleted])</span>' in holder_page
    assert (
        '<span class="private-note-label">Private note</span>'
        ' <span class="message-author">[deleted]</span>'
    ) in holder_page
    assert cast.d.username not in holder_page
    assert "reply-form" in holder_page

    user_page = cast.a.client.get(f"/messages/{slug}").text
    assert "Named by D." in user_page
    assert '<span class="message-author">Moderation team ([deleted])</span>' in user_page
    assert "Note by D." not in user_page

    assert team_subject in _list_row(cast.a, team_slug)
    assert "Hello A." in cast.a.client.get(f"/messages/{team_slug}").text

    ordinary_page = cast.c.client.get(ordinary_path).text
    assert "Ordinary from D." not in ordinary_page
    assert '<div class="message-text message-deleted">[deleted]</div>' in ordinary_page
