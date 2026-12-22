import re
import secrets
from collections.abc import Callable
from typing import NamedTuple

import httpx2
import pytest

from tests.integration.conftest import BASE_URL, Member

HTMX = {"hx-request": "true"}
BANNED_PAGE = "<title>Account banned"
NOTICE = "Your account is banned"
_INVITE_CODE = re.compile(r'class="invite-code">([^<]+)<')


class Cast(NamedTuple):
    """A: banned. B and E: hold "Ban users". C: another member."""

    a: Member
    b: Member
    c: Member
    e: Member


def _grant(admin_client: httpx2.Client, username: str, *grants: str) -> None:
    response = admin_client.post(f"/user/{username}/grants", data={"grants": list(grants)})
    assert response.status_code == 303


@pytest.fixture
def cast(admin_client: httpx2.Client, register: Callable[[], Member]) -> Cast:
    a, b, c, e = register(), register(), register(), register()
    for holder in (b, e):
        _grant(admin_client, holder.username, "user.ban")
    return Cast(a, b, c, e)


def _flat(html: str) -> str:
    """Return `html` with each run of whitespace made one space."""
    return " ".join(html.split())


def _without_times(html: str) -> str:
    """Return `html` with the text of each <time> element dropped: ages change between loads."""
    return re.sub(r"(<time[^>]*>)[^<]*(</time>)", r"\1\2", html)


def _new_post(client: httpx2.Client) -> str:
    """Submit a text post to ~anime and return its titled path."""
    title = f"Bans post {secrets.token_hex(4)}"
    response = client.post("/submit", data={"group": "anime", "title": title, "text": "Words"})
    assert response.status_code == 303
    return response.headers["location"]


def _slugless(post_path: str) -> str:
    return post_path.rpartition("/")[0]


def _new_comment(client: httpx2.Client, post_path: str, text: str = "A comment") -> str:
    """Comment on the post and return the comment's slug."""
    response = client.post(f"{_slugless(post_path)}/comments", data={"text": text})
    assert response.status_code == 303
    return response.headers["location"].rpartition("#comment-")[2]


def _ban(client: httpx2.Client, username: str, duration: str = "7", **data: str) -> httpx2.Response:
    return client.post(f"/mod/bans/{username}", data={"duration": duration, **data})


def _banned(client: httpx2.Client, username: str, **data: str) -> None:
    response = _ban(client, username, **data)
    assert response.status_code == 303
    assert response.headers["location"] == f"/mod/bans/{username}"


def _codes(client: httpx2.Client) -> list[str]:
    return _INVITE_CODE.findall(client.get("/invites").text)


def test_banned_cannot(admin_client: httpx2.Client, cast: Cast) -> None:
    a, c = cast.a, cast.c
    post_path = _new_post(c.client)
    comment_slug = _new_comment(c.client, post_path)
    started = c.client.post(
        f"/messages/to/{a.username}", data={"subject": "Hi", "text": "Hello there."}
    )
    assert started.status_code == 303
    conversation = started.headers["location"]
    invites = admin_client.post(f"/user/{a.username}/invites", data={"invites_available": "2"})
    assert invites.status_code == 303
    _grant(admin_client, a.username, "post.remove")
    _banned(cast.b.client, a.username)
    marker = f"refused {secrets.token_hex(4)}"
    post_url = _slugless(post_path)

    assert BANNED_PAGE in a.client.get("/submit").text
    for headers in ({}, HTMX):
        refused = [
            a.client.post(
                "/submit",
                data={"group": "anime", "title": marker, "text": marker},
                headers=headers,
            ),
            a.client.post(f"{post_url}/comments", data={"text": marker}, headers=headers),
            a.client.post(
                f"{post_url}/comments",
                data={"text": marker, "parent": comment_slug},
                headers=headers,
            ),
            a.client.post(
                f"{post_url}/report", data={"reasons": ["spam"], "text": marker}, headers=headers
            ),
            a.client.post(
                f"{post_url}/comments/{comment_slug}/report",
                data={"reasons": ["spam"], "text": marker},
                headers=headers,
            ),
            a.client.post("/invites", headers=headers),
            a.client.get(f"/messages/to/{c.username}", headers=headers),
            a.client.post(
                f"/messages/to/{c.username}",
                data={"subject": marker, "text": marker},
                headers=headers,
            ),
            a.client.post(f"{conversation}/reply", data={"text": marker}, headers=headers),
        ]
        for response in refused:
            assert response.status_code == 403, response.request.url
            assert BANNED_PAGE in response.text
            assert NOTICE in response.text

    # nothing was written
    assert marker not in c.client.get(post_path).text
    assert marker not in c.client.get(conversation).text
    assert marker not in c.client.get(f"/user/{a.username}").text
    assert marker not in c.client.get("/messages").text
    assert _codes(a.client) == []
    # a grant route: the ordinary 403, which still carries the notice
    removal = a.client.post(f"{post_url}/mod/remove", data={"reason": ""})
    assert removal.status_code == 403
    assert BANNED_PAGE not in removal.text
    assert NOTICE in removal.text


def test_banned_can(cast: Cast) -> None:
    a, c = cast.a, cast.c
    post_path = _new_post(a.client)
    post_url = _slugless(post_path)
    comment_slug = _new_comment(a.client, post_path, "My comment")
    started = a.client.post(
        f"/messages/to/{c.username}", data={"subject": "Hi", "text": "Mine to delete."}
    )
    assert started.status_code == 303
    conversation = started.headers["location"]
    (message_slug,) = re.findall(
        r'<article id="message-([a-z0-9]+)"', a.client.get(conversation).text
    )
    _banned(cast.b.client, a.username, reason="internal words")

    # pages, each with the notice
    paths = ("/", post_path, "/messages", conversation, "/settings/account", f"/user/{a.username}")
    for path in paths:
        page = a.client.get(path)
        assert page.status_code == 200, path
        assert NOTICE in page.text
        assert "internal words" not in page.text
    # editing their own post locks it, reloading the author with their ban
    edited = a.client.post(f"{post_url}/edit", data={"text": "Edited words"})
    assert edited.status_code == 303
    assert NOTICE in a.client.get(post_path).text
    assert "Edited words" in c.client.get(post_path).text
    assert (
        a.client.post(f"{post_url}/comments/{comment_slug}/edit", data={"text": "Edited"})
    ).status_code == 303
    preview = a.client.post("/preview/markdown", data={"text": "**b**"}, headers=HTMX)
    assert preview.status_code == 200
    assert a.client.post(f"{conversation}/{message_slug}/delete").status_code == 303
    to_mods = a.client.post("/messages/mods", data={"subject": "My ban", "text": "Why?"})
    assert to_mods.status_code == 303
    assert (a.client.post(f"{post_url}/comments/{comment_slug}/delete")).status_code == 303
    assert a.client.post(f"{post_url}/delete").status_code == 303
    new_password = secrets.token_urlsafe(18)
    changed = a.client.post(
        "/settings/password",
        data={
            "current_password": a.password,
            "password": new_password,
            "password_confirm": new_password,
        },
    )
    assert changed.status_code == 303
    with httpx2.Client(base_url=BASE_URL) as second:
        login = second.post("/login", data={"username": a.username, "password": new_password})
        assert login.status_code == 303
        assert second.post("/logout").status_code == 303
    deleted = a.client.post(
        "/settings/delete-account",
        data={
            "password": new_password,
            "username": a.username,
            "content": "keep",
            "messages": "keep",
        },
    )
    assert deleted.status_code == 303
    assert deleted.headers["location"] == "/account-deleted"


def test_no_public_sign(cast: Cast) -> None:
    a = cast.a
    post_path = _new_post(a.client)
    _new_comment(a.client, post_path)
    paths = (post_path, f"/user/{a.username}")

    def views() -> list[str]:
        pages = [_without_times(cast.c.client.get(path).text) for path in paths]
        with httpx2.Client(base_url=BASE_URL) as visitor:
            pages.append(_without_times(visitor.get(post_path).text))
            assert visitor.get(f"/user/{a.username}").status_code == 404
        return pages

    before = views()
    _banned(cast.b.client, a.username)

    assert views() == before


def test_ban_revokes_invites(admin_client: httpx2.Client, cast: Cast) -> None:
    a = cast.a
    invites = admin_client.post(f"/user/{a.username}/invites", data={"invites_available": "1"})
    assert invites.status_code == 303
    assert a.client.post("/invites").status_code == 303
    (code,) = _codes(a.client)

    _banned(cast.b.client, a.username)

    assert _codes(a.client) == []
    with httpx2.Client(base_url=BASE_URL) as stranger:
        password = secrets.token_urlsafe(18)
        response = stranger.post(
            "/register",
            data={
                "invite_code": code,
                "username": f"it-{secrets.token_hex(4)}",
                "password": password,
                "password_confirm": password,
            },
        )
        assert response.status_code == 422
    assert cast.b.client.post(f"/mod/bans/{a.username}/unban").status_code == 303
    assert _codes(a.client) == []


def test_ban_writes_mod_note(admin_client: httpx2.Client, cast: Cast) -> None:
    _grant(admin_client, cast.b.username, "user.ban", "user.mod_notes")

    _banned(cast.b.client, cast.a.username, reason="spam links")

    page = cast.b.client.get(f"/user/{cast.a.username}").text
    assert f'class="mod-note-badge mod-note-ban" href="/mod/notes/{cast.a.username}"' in page
    assert "7 days: spam links" in page


def test_replace_and_history(cast: Cast) -> None:
    a, b = cast.a, cast.b
    reason = f"first {secrets.token_hex(4)}"
    _banned(b.client, a.username, reason=reason, message="Line one\nLine two")
    first = _flat(b.client.get(f"/mod/bans/{a.username}").text)
    assert "Active ban" in first
    assert reason in first
    assert "This replaces the current ban." in first

    _banned(b.client, a.username, duration="permanent", reason="second")

    page = b.client.get(f"/mod/bans/{a.username}").text
    flat = _flat(page)
    assert "<dt>Until</dt> <dd>Permanent</dd>" in flat
    assert f"Internal reason: {reason}" in flat
    assert f'lifted by <a class="log-user" href="/user/{b.username}">{b.username}</a>' in flat
    assert "Line one\nLine two" in page
    assert "Your account is banned permanently." in a.client.get("/").text
    log = _flat(b.client.get("/mod/log").text)
    assert (
        f'<span class="log-description">banned <a class="log-user" href="/mod/bans/{a.username}">'
        f"{a.username}</a> permanently (replacing an earlier ban)</span>"
    ) in log


def test_ban_returns_to_listing(cast: Cast) -> None:
    a, b, _, _ = cast
    after = _slugless(_new_post(a.client)).rpartition("/")[2]
    listing = f"/~anime?sort=new&after={after}"

    page = b.client.get(
        f"/mod/bans/{a.username}?post={after}", headers={"referer": f"{BASE_URL}{listing}"}
    ).text
    match = re.search(r'<input type="hidden" name="back" value="([^"]*)">', page)
    assert match is not None
    back = match.group(1).replace("&amp;", "&")
    assert back == listing

    response = _ban(b.client, a.username, post=after, back=back)
    assert response.status_code == 303
    assert response.headers["location"] == listing


def test_unban_restores(cast: Cast) -> None:
    a = cast.a
    post_path = _new_post(cast.c.client)
    _banned(cast.b.client, a.username)
    assert a.client.post(f"{_slugless(post_path)}/comments", data={"text": "x"}).status_code == 403

    unbanned = cast.b.client.post(f"/mod/bans/{a.username}/unban", data={"reason": "appeal"})

    assert unbanned.status_code == 303
    assert NOTICE not in a.client.get("/").text
    _new_comment(a.client, post_path, "Back again")
    log = _flat(cast.b.client.get("/mod/log").text)
    assert f'unbanned <a class="log-user" href="/mod/bans/{a.username}">' in log
    assert "Reason: appeal" in log


def test_holder_cannot_ban_holder(admin_client: httpx2.Client, cast: Cast) -> None:
    b, e = cast.b, cast.e

    assert _ban(b.client, e.username).status_code == 403
    assert NOTICE not in e.client.get("/").text

    _banned(admin_client, e.username)
    assert NOTICE in e.client.get("/").text
    assert b.client.post(f"/mod/bans/{e.username}/unban").status_code == 403
    assert admin_client.post(f"/mod/bans/{e.username}/unban").status_code == 303
    assert NOTICE not in e.client.get("/").text


def test_banned_holder_loses_grants(admin_client: httpx2.Client, cast: Cast) -> None:
    e = cast.e
    assert e.client.get(f"/mod/bans/{cast.a.username}").status_code == 200

    _banned(admin_client, e.username)

    assert e.client.get(f"/mod/bans/{cast.a.username}").status_code == 403
    assert e.client.get("/mod/log").status_code == 403
    assert _ban(e.client, cast.a.username).status_code == 403


def test_marker_needs_grant(admin_client: httpx2.Client, cast: Cast) -> None:
    post_path = _new_post(cast.a.client)
    _grant(admin_client, cast.c.username, "user.mod_notes", "post.remove")
    _banned(cast.b.client, cast.a.username)
    marker = '<span class="ban-marker">banned</span>'

    user_page = f"/user/{cast.a.username}"
    assert marker in cast.b.client.get(user_page).text
    assert marker not in cast.c.client.get(user_page).text
    # bylines carry no marker; the ban's mod note shows there for holders of "Mod notes"
    assert marker not in cast.b.client.get(post_path).text
    assert cast.c.client.get(f"/mod/bans/{cast.a.username}").status_code == 403


def _ban_conversation(member: Member) -> str:
    """Return the slug the notice links to as the ban conversation."""
    match = re.search(
        r'<a href="/messages/([a-z0-9]+)">Conversation with the moderators</a>',
        member.client.get("/").text,
    )
    assert match is not None
    return match.group(1)


def test_ban_message_and_reply(admin_client: httpx2.Client, cast: Cast) -> None:
    a, b = cast.a, cast.b
    _grant(admin_client, b.username, "user.ban", "modmail")
    reason = f"internal {secrets.token_hex(4)}"
    _banned(b.client, a.username, reason=reason, message="Please *stop*.\nSecond line.")

    slug = _ban_conversation(a)
    listing = a.client.get("/messages").text
    assert f'href="/messages/{slug}">Your account has been banned</a>' in listing
    assert "Moderation team" in listing
    page = a.client.get(f"/messages/{slug}").text
    assert "Your account is banned for 7 days, until " in page
    assert "Message from the moderators:" in page
    assert "<blockquote>\n<p>Please <em>stop</em>.\nSecond line.</p>\n</blockquote>" in page
    assert reason not in page
    assert b.username not in page

    reply = a.client.post(f"/messages/{slug}/reply", data={"text": "Can I appeal?"})
    assert reply.status_code == 303
    inbox = b.client.get("/mod/mail?state=in_progress").text
    assert f'href="/mod/mail/{slug}">Your account has been banned</a>' in inbox
    log = b.client.get("/mod/log").text
    assert f'<a class="log-ban-message" href="/mod/mail/{slug}">Ban message</a>' in log
    thread = _flat(b.client.get(f"/mod/mail/{slug}").text)
    assert '<h2 class="mail-reference-heading">Ban</h2>' in thread
    assert f"<dd>{reason}</dd>" in thread
    assert '<dd class="ban-state">Active</dd>' in thread
    assert f'<a href="/mod/bans/{a.username}">Bans</a>' in thread
    assert "Can I appeal?" in thread
    history = b.client.get(f"/mod/bans/{a.username}").text
    assert f'<a class="ban-conversation" href="/mod/mail/{slug}">Ban message</a>' in history


def test_replace_starts_new_conversation(cast: Cast) -> None:
    a = cast.a
    _banned(cast.b.client, a.username)
    first = _ban_conversation(a)

    _banned(cast.b.client, a.username, duration="permanent")

    second = _ban_conversation(a)
    assert second != first
    assert "Your account is banned permanently." in a.client.get(f"/messages/{second}").text
    assert a.client.get(f"/messages/{first}").status_code == 200


def test_banned_can_write_to_team(cast: Cast) -> None:
    a = cast.a
    _banned(cast.b.client, a.username)

    started = a.client.post("/messages/mods", data={"subject": "About my ban", "text": "Why?"})

    assert started.status_code == 303
    slug = started.headers["location"].rpartition("/")[2]
    assert a.client.post(f"/messages/{slug}/reply", data={"text": "Still here."}).status_code == 303
    assert "Still here." in a.client.get(f"/messages/{slug}").text
