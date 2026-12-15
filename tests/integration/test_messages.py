import re
import secrets
from collections.abc import Callable
from typing import NamedTuple

import httpx2
import pytest

from tests.integration.conftest import Member


class Cast(NamedTuple):
    """A and B: the participants. C: another member."""

    a: Member
    b: Member
    c: Member


@pytest.fixture
def cast(register: Callable[[], Member]) -> Cast:
    return Cast(register(), register(), register())


def _start(sender: Member, recipient: Member, subject: str, text: str) -> httpx2.Response:
    return sender.client.post(
        f"/messages/to/{recipient.username}", data={"subject": subject, "text": text}
    )


def _started(sender: Member, recipient: Member) -> tuple[str, str]:
    """Start a conversation from `sender` to `recipient`; return its path and subject."""
    subject = f"Rewatch {secrets.token_hex(4)}"
    response = _start(sender, recipient, subject, "Want to rewatch Toradora?")
    assert response.status_code == 303
    return response.headers["location"], subject


def _list_row(member: Member, path: str) -> str:
    """Return the Messages list row linking to `path` as `member` sees it."""
    html = member.client.get("/messages").text
    match = re.search(
        rf'<li class="conversation-row[^"]*">\s*<a class="conversation-subject" href="{path}">'
        r".*?</li>",
        html,
        re.DOTALL,
    )
    assert match is not None
    return match.group(0)


def _unread_count(member: Member) -> str | None:
    match = re.search(r'<span class="unread-count">(\d+)</span>', member.client.get("/").text)
    return match.group(1) if match else None


def test_start_and_reply(cast: Cast) -> None:
    path, subject = _started(cast.a, cast.b)

    assert subject in _list_row(cast.a, path)
    assert "unread" not in _list_row(cast.a, path)
    assert "Unread" in _list_row(cast.b, path)
    assert _unread_count(cast.b) == "1"

    page = cast.b.client.get(path)
    assert page.status_code == 200
    assert subject in page.text
    assert "Want to rewatch Toradora?" in page.text
    assert 'class="unread-count"' not in page.text
    assert _unread_count(cast.b) is None

    reply = cast.b.client.post(f"{path}/reply", data={"text": "Sure, this weekend."})
    assert reply.status_code == 303
    assert reply.headers["location"].startswith(f"{path}#message-")
    assert "Unread" in _list_row(cast.a, path)
    assert "Unread" not in _list_row(cast.b, path)
    assert "Sure, this weekend." in cast.a.client.get(path).text


def test_unread_flow(cast: Cast) -> None:
    path, _ = _started(cast.a, cast.b)
    cast.b.client.get(path)

    assert cast.a.client.post(f"{path}/reply", data={"text": "One more thing."}).status_code == 303

    assert "Unread" not in _list_row(cast.a, path)
    assert _unread_count(cast.a) is None
    assert "Unread" in _list_row(cast.b, path)


def _without_next(html: str) -> str:
    """Return `html` without the footer forms' `next` fields, which hold the request's path."""
    return re.sub(r'<input type="hidden" name="next" value="[^"]*">', "", html)


def test_third_user_gets_404_everywhere(cast: Cast, client: httpx2.Client) -> None:
    path, subject = _started(cast.a, cast.b)

    view = cast.c.client.get(path)
    reply = cast.c.client.post(f"{path}/reply", data={"text": "Hello?"})
    unknown = cast.c.client.get("/messages/zzzzzzzz")

    for response in (view, reply):
        assert response.status_code == 404
        assert _without_next(response.text) == _without_next(unknown.text)
        assert subject not in response.text
        assert cast.a.username not in response.text
        assert cast.b.username not in response.text
    assert subject not in cast.c.client.get("/messages").text
    for response in (client.get(path), client.post(f"{path}/reply", data={"text": "Hello?"})):
        assert response.status_code == 303
        assert response.headers["location"] == "/login"


def test_start_with_self(cast: Cast) -> None:
    assert cast.a.client.get(f"/messages/to/{cast.a.username}").status_code == 403
    assert _start(cast.a, cast.a, "Notes", "To self").status_code == 403


def test_start_invalid(cast: Cast) -> None:
    response = _start(cast.a, cast.b, "   ", "Text that stays")

    assert response.status_code == 422
    assert "Subjects can&#39;t be blank." in response.text
    assert ">Text that stays</textarea>" in response.text


def test_start_limit(cast: Cast) -> None:
    path, _ = _started(cast.c, cast.b)
    for _ in range(9):
        _started(cast.c, cast.b)

    refused = _start(cast.c, cast.b, "Eleventh", "Text that stays")

    assert refused.status_code == 429
    assert "Too many attempts." in refused.text
    assert ">Text that stays</textarea>" in refused.text
    assert cast.c.client.post(f"{path}/reply", data={"text": "Still here."}).status_code == 303


def _message_slugs(member: Member, path: str) -> list[str]:
    """Return the slugs of the messages on the conversation page at `path`, oldest first."""
    return re.findall(r'<article id="message-([a-z0-9]+)"', member.client.get(path).text)


def _delete_account(member: Member, *, messages: str) -> None:
    data = {
        "password": member.password,
        "username": member.username,
        "content": "keep",
        "messages": messages,
    }
    response = member.client.post("/settings/delete-account", data=data)
    assert response.status_code == 303
    assert response.headers["location"] == "/account-deleted"


def test_delete_message(cast: Cast) -> None:
    path, _ = _started(cast.a, cast.b)
    assert "Unread" in _list_row(cast.b, path)
    [slug] = _message_slugs(cast.a, path)

    # B can't delete A's message; C, outside the conversation, gets 404
    assert cast.b.client.post(f"{path}/{slug}/delete").status_code == 403
    assert cast.c.client.post(f"{path}/{slug}/delete").status_code == 404
    other_path, _ = _started(cast.a, cast.c)
    assert cast.a.client.post(f"{other_path}/{slug}/delete").status_code == 404

    response = cast.a.client.post(f"{path}/{slug}/delete")
    assert response.status_code == 303
    assert response.headers["location"] == path

    for member in (cast.a, cast.b):
        page = member.client.get(path).text
        assert '<div class="message-text message-deleted">[deleted]</div>' in page
        assert "Want to rewatch Toradora?" not in page
        assert f'href="/user/{cast.a.username}">{cast.a.username}</a>' in page
    assert "Unread" not in _list_row(cast.b, path)
    refused = cast.a.client.post(f"{path}/reply", data={"text": "  "})
    assert refused.status_code == 422
    assert "Want to rewatch Toradora?" not in refused.text
    assert "Want to rewatch Toradora?" not in cast.b.client.get("/messages").text


def test_account_deletion_choices(register: Callable[[], Member]) -> None:
    a, b = register(), register()
    path, subject = _started(a, b)
    assert b.client.post(f"{path}/reply", data={"text": "Kept reply."}).status_code == 303

    _delete_account(b, messages="keep")

    page = a.client.get(path).text
    assert subject in page
    assert "Kept reply." in page
    assert 'With <span class="message-author">[deleted]</span>' in page
    assert b.username not in page
    assert "reply-form" not in page
    assert a.client.post(f"{path}/reply", data={"text": "Still there?"}).status_code == 403
    assert a.client.get(f"/messages/to/{b.username}").status_code == 404
    assert "[deleted]" in _list_row(a, path)

    c, d = register(), register()
    path, subject = _started(d, c)
    assert c.client.post(f"{path}/reply", data={"text": "Reply from C."}).status_code == 303
    assert d.client.post(f"{path}/reply", data={"text": "Reply from D."}).status_code == 303

    _delete_account(d, messages="delete")

    page = c.client.get(path).text
    assert subject not in page
    assert '<h1 class="heading-main">[deleted]</h1>' in page
    assert "Want to rewatch Toradora?" not in page
    assert "Reply from D." not in page
    assert "Reply from C." in page
    assert subject not in c.client.get("/messages").text


def test_message_the_moderators(cast: Cast) -> None:
    subject = f"Question {secrets.token_hex(4)}"
    response = cast.a.client.post(
        "/messages/mods", data={"subject": subject, "text": "Is this allowed?"}
    )
    assert response.status_code == 303
    path = response.headers["location"]

    row = _list_row(cast.a, path)
    assert subject in row
    assert '<span class="message-author">Moderation team</span>' in row
    assert "Unread" not in row
    page = cast.a.client.get(path).text
    assert "Is this allowed?" in page
    assert f'href="/user/{cast.a.username}">{cast.a.username}</a>' in page
    assert "delete-control" not in page

    [slug] = _message_slugs(cast.a, path)
    assert cast.a.client.post(f"{path}/{slug}/delete").status_code == 403
    assert "Is this allowed?" in cast.a.client.get(path).text
    assert cast.a.client.post(f"{path}/reply", data={"text": "One more."}).status_code == 303
    # nobody else is on the user side
    assert cast.b.client.get(path).status_code == 404
