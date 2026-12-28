from collections.abc import Callable
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.mod_actions import ModActionNotFound
from endless_moe.data.post_log import PostLogEntryNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import PostLogEntry
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.mod_log import ModLogPage
from tests.unit.builders import make_comment, make_log_entry, make_post, make_user, make_viewer
from tests.unit.routers.pages import ORIGIN, referer

AT = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
REDACT_URL = "/mod/post-log/ent111/redact"

MEMBER = make_viewer()
ADMIN = make_viewer(is_admin=True)


def test_mod_log_logged_out(client: TestClient, mod_log_service: MagicMock) -> None:
    response = client.get("/mod/log")

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    mod_log_service.mod_log.assert_not_awaited()


def test_mod_log_not_allowed(
    client: TestClient, logged_in: Viewer, mod_log_service: MagicMock
) -> None:
    mod_log_service.mod_log.side_effect = NotAllowed

    assert client.get("/mod/log").status_code == 403


def test_mod_log_not_allowed_banned_holder(
    client: TestClient, banned: Viewer, mod_log_service: MagicMock
) -> None:
    mod_log_service.mod_log.side_effect = NotAllowed

    response = client.get("/mod/log")

    # the ordinary 403 page, with the notice
    assert response.status_code == 403
    assert "403 Forbidden" in response.text
    assert "Account banned" not in response.text
    assert "ban-notice" in response.text


def test_modlog_bad_after(
    client: TestClient, logged_in: Viewer, mod_log_service: MagicMock
) -> None:
    mod_log_service.mod_log.side_effect = ModActionNotFound("nope00")

    assert client.get("/mod/log?after=nope00").status_code == 404
    mod_log_service.mod_log.assert_awaited_once_with(logged_in, "nope00", None)


def test_mod_log_entry(
    client: TestClient, log_in: Callable[[Viewer], Viewer], mod_log_service: MagicMock
) -> None:
    holder = log_in(make_viewer(Grant.EDIT_TAGS))
    post = make_post(title="A post")
    entry = make_log_entry(
        created_at=AT,
        actor=make_user(username="Holder"),
        description="added tag 'spoilers'",
        reason="Spoiler for episode 3",
        redact_slug="ent111",
        post=post,
    )
    mod_log_service.mod_log.return_value = ModLogPage([entry], None)

    response = client.get("/mod/log")

    assert response.status_code == 200
    assert "<title>Moderation log" in response.text
    assert f'datetime="{AT.isoformat()}"' in response.text
    assert '<a class="log-user" href="/user/Holder">Holder</a>' in response.text
    assert "added tag &#39;spoilers&#39;" in response.text
    assert "Reason: Spoiler for episode 3" in response.text
    assert f'<a class="log-post" href="{post.url_path}">A post</a>' in response.text
    assert 'rel="next"' not in response.text
    # a grant-holder never gets it
    assert "redact-control" not in response.text
    mod_log_service.mod_log.assert_awaited_once_with(holder, None, None)


def test_mod_log_empty(client: TestClient, admin: Viewer) -> None:
    text = client.get("/mod/log").text

    assert '<h1 class="heading-main">Moderation</h1>' in text
    assert '<a href="/mod/log" aria-current="page">Log</a>' in text
    assert '<a href="/moderators">Moderators</a>' in text
    assert "heading-mod" not in text
    assert "No moderation actions yet." in text


def test_mod_log_entry_without_target(
    client: TestClient, logged_in: Viewer, mod_log_service: MagicMock
) -> None:
    entry = make_log_entry(post=None, target_user=None)
    mod_log_service.mod_log.return_value = ModLogPage([entry], None)

    response = client.get("/mod/log")

    assert 'class="log-post"' not in response.text
    # the actor alone
    assert response.text.count('class="log-user"') == 1


def test_mod_log_grant_targets(
    client: TestClient, logged_in: Viewer, mod_log_service: MagicMock
) -> None:
    target = make_user(username="Author")
    added = make_log_entry(
        action="grant_added", description='gave the grant "Edit tags"', target_user=target
    )
    removed = make_log_entry(
        action="grant_removed", description='took away the grant "All"', target_user=target
    )
    mod_log_service.mod_log.return_value = ModLogPage([added, removed], None)

    text = " ".join(client.get("/mod/log").text.split())

    assert '&#34;Edit tags&#34;</span> to <a class="log-user" href="/user/Author">' in text
    assert '&#34;All&#34;</span> from <a class="log-user" href="/user/Author">' in text


def test_mod_log_next_link(
    client: TestClient, logged_in: Viewer, mod_log_service: MagicMock
) -> None:
    mod_log_service.mod_log.return_value = ModLogPage([make_log_entry()], "mod111")

    text = client.get("/mod/log").text

    assert '<a href="?after=mod111" rel="next">Next</a>' in text
    assert 'rel="prev"' not in text


def test_mod_log_prev_link(
    client: TestClient, logged_in: Viewer, mod_log_service: MagicMock
) -> None:
    mod_log_service.mod_log.return_value = ModLogPage([make_log_entry()], "mod222", "mod111")

    text = client.get("/mod/log?before=mod000").text

    assert (
        '<nav class="pagination"><a href="?before=mod111" rel="prev">Prev</a>'
        '<a href="?after=mod222" rel="next">Next</a></nav>'
    ) in text
    mod_log_service.mod_log.assert_awaited_once_with(logged_in, None, "mod000")


def test_mod_log_both_cursors(
    client: TestClient, logged_in: Viewer, mod_log_service: MagicMock
) -> None:
    assert client.get("/mod/log?after=mod111&before=mod222").status_code == 404
    mod_log_service.mod_log.assert_not_awaited()


@pytest.mark.parametrize(
    ("viewer", "shown"), [(MEMBER, "[deleted]"), (ADMIN, "[deleted user]")], ids=["member", "admin"]
)
def test_mod_log_deleted_actor(
    client: TestClient,
    log_in: Callable[[Viewer], Viewer],
    mod_log_service: MagicMock,
    viewer: Viewer,
    shown: str,
) -> None:
    log_in(viewer)
    entry = make_log_entry(actor=make_user(username=None, deleted_at=AT))
    mod_log_service.mod_log.return_value = ModLogPage([entry], None)

    assert f'<span class="log-user">{shown}</span>' in client.get("/mod/log").text


def test_mod_log_redacted_entry(
    client: TestClient, logged_in: Viewer, mod_log_service: MagicMock
) -> None:
    stub = "changed the title (details removed by an admin)"
    entry = make_log_entry(
        action="post_title_edited",
        description=stub,
        reason=None,
        redact_slug=None,
        post=make_post(),
    )
    mod_log_service.mod_log.return_value = ModLogPage([entry], None)

    text = client.get("/mod/log").text

    assert stub in text
    assert "Reason:" not in text


def test_redact_logged_out(client: TestClient, mod_log_service: MagicMock) -> None:
    response = client.post(REDACT_URL)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    mod_log_service.redact.assert_not_awaited()


def test_redact_not_admin(
    client: TestClient, logged_in: Viewer, mod_log_service: MagicMock
) -> None:
    assert client.post(REDACT_URL, data={"reason": "x"}).status_code == 403
    mod_log_service.redact.assert_not_awaited()


def test_redact_back_to_mod_log(
    client: TestClient, admin: Viewer, mod_log_service: MagicMock
) -> None:
    mod_log_service.redact.return_value = PostLogEntry(post=make_post())

    response = client.post(
        REDACT_URL, data={"reason": "Doxxing"}, headers=referer("/mod/log?after=abc123")
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/log?after=abc123"
    mod_log_service.redact.assert_awaited_once_with(
        actor=admin, slug="ent111", reason="Doxxing", origin=ORIGIN
    )


@pytest.mark.parametrize(
    ("data", "headers"),
    [
        ({}, {}),
        ({}, referer("/~anime/abc123")),
        # the removed field is ignored
        ({"back": "modlog"}, {}),
        ({}, {"referer": "http://evil.example/mod/log"}),
    ],
)
def test_redact_back_to_post(
    client: TestClient,
    admin: Viewer,
    mod_log_service: MagicMock,
    data: dict[str, str],
    headers: dict[str, str],
) -> None:
    post = make_post()
    mod_log_service.redact.return_value = PostLogEntry(post=post)

    response = client.post(REDACT_URL, data=data, headers=headers)

    assert response.status_code == 303
    assert response.headers["location"] == post.url_path
    assert mod_log_service.redact.await_args.kwargs["reason"] == ""


@pytest.mark.parametrize(
    ("reason", "error", "status"),
    [
        ("", PostLogEntryNotFound("ent111"), 404),
        ("x" * 501, ValueError("Reasons may be at most 500 characters."), 422),
    ],
    ids=["unknown", "reason-too-long"],
)
def test_redact_refused(
    client: TestClient,
    admin: Viewer,
    mod_log_service: MagicMock,
    reason: str,
    error: Exception,
    status: int,
) -> None:
    mod_log_service.redact.side_effect = error

    assert client.post(REDACT_URL, data={"reason": reason}).status_code == status


def test_mod_log_redact_control_for_admin(
    client: TestClient, admin: Viewer, mod_log_service: MagicMock
) -> None:
    # the form posts the post log entry's slug, not the row's own
    entry = make_log_entry(slug="mod111", redact_slug="ent111", post=make_post())
    mod_log_service.mod_log.return_value = ModLogPage([entry], None)

    text = client.get("/mod/log").text

    assert '<details class="redact-control">' in text
    assert f'action="{REDACT_URL}"' in text
    assert 'name="reason" type="text"\n      maxlength="500"' in text
    assert 'name="back"' not in text
    assert '<button class="btn btn-danger" type="submit">Remove details</button>' in text


def test_mod_log_redact_control_absent(
    client: TestClient, admin: Viewer, mod_log_service: MagicMock
) -> None:
    entries = [
        make_log_entry(redact_slug=None, post=make_post()),
        make_log_entry(action="grant_added", redact_slug=None, target_user=make_user()),
        make_log_entry(action="log_redacted", redact_slug=None, post=make_post()),
    ]
    mod_log_service.mod_log.return_value = ModLogPage(entries, None)

    assert "redact-control" not in client.get("/mod/log").text


def test_mod_log_removed_post_title_hidden(
    client: TestClient, logged_in: Viewer, mod_log_service: MagicMock
) -> None:
    removed = make_post(slug="abc123", title="Secret title", removed_at=AT)
    entry = make_log_entry(action="post_removed", description="removed the post", post=removed)
    mod_log_service.mod_log.return_value = ModLogPage([entry], None)

    response = client.get("/mod/log")

    assert '<a class="log-post" href="/~anime/abc123">[removed]</a>' in response.text
    assert "Secret title" not in response.text


def test_mod_log_removed_post_title_for_admin(
    client: TestClient, admin: Viewer, mod_log_service: MagicMock
) -> None:
    removed = make_post(slug="abc123", title="Secret title", removed_at=AT)
    mod_log_service.mod_log.return_value = ModLogPage([make_log_entry(post=removed)], None)

    assert (
        '<a class="log-post" href="/~anime/abc123">Secret title</a>' in client.get("/mod/log").text
    )


def test_mod_log_comment_link(
    client: TestClient, logged_in: Viewer, mod_log_service: MagicMock
) -> None:
    post = make_post()
    entry = make_log_entry(
        action="comment_removed",
        description="removed a comment",
        post=post,
        comment=make_comment(slug="k3x9qa", post=post),
    )
    mod_log_service.mod_log.return_value = ModLogPage([entry], None)

    response = client.get("/mod/log")

    assert (
        f'<span class="log-description">removed <a href="{post.url_path}#comment-k3x9qa">'
        "a comment</a></span>" in response.text
    )


def test_mod_log_note_entry_names_subject(
    client: TestClient, logged_in: Viewer, mod_log_service: MagicMock
) -> None:
    entry = make_log_entry(
        action="mod_note_added",
        description="added a mod note (Spam warning)",
        reason=None,
        redact_slug=None,
        comment=make_comment(slug="k3x9qa"),
        post=make_post(),
        target_user=make_user(username="Author"),
    )
    mod_log_service.mod_log.return_value = ModLogPage([entry], None)

    response = client.get("/mod/log")

    text = " ".join(response.text.split())
    assert (
        '<span class="log-description">added a mod note (Spam warning)</span> about '
        '<a class="log-user" href="/mod/notes/Author">Author</a>'
    ) in text
    assert "#comment-k3x9qa" not in text
    assert 'class="log-post"' not in text


def test_mod_log_note_entry_deleted_subject(
    client: TestClient, logged_in: Viewer, mod_log_service: MagicMock
) -> None:
    entry = make_log_entry(
        action="mod_note_deleted",
        description="deleted a mod note (Ban)",
        reason=None,
        redact_slug=None,
        target_user=make_user(username=None, deleted_at=AT),
    )
    mod_log_service.mod_log.return_value = ModLogPage([entry], None)

    response = client.get("/mod/log")

    text = " ".join(response.text.split())
    assert 'about <span class="log-user">[deleted]</span>' in text
    assert "/mod/notes/" not in text


@pytest.mark.parametrize(
    ("action", "description", "words"),
    [
        (
            "user_banned",
            "banned the user for 7 days (replacing an earlier ban)",
            ("banned ", " for 7 days (replacing an earlier ban)"),
        ),
        ("user_unbanned", "unbanned the user", ("unbanned ", "")),
    ],
)
def test_mod_log_ban_entry_names_user(
    client: TestClient,
    logged_in: Viewer,
    mod_log_service: MagicMock,
    action: str,
    description: str,
    words: tuple[str, str],
) -> None:
    entry = make_log_entry(
        action=action,
        description=description,
        reason="spam",
        redact_slug=None,
        comment=make_comment(slug="k3x9qa"),
        post=make_post(),
        target_user=make_user(username="Author"),
    )
    mod_log_service.mod_log.return_value = ModLogPage([entry], None)

    response = client.get("/mod/log")

    text = " ".join(response.text.split())
    assert (
        f'<span class="log-description">{words[0]}'
        f'<a class="log-user" href="/mod/bans/Author">Author</a>{words[1]}</span>'
    ) in text
    assert "/mod/notes/" not in text
    assert "#comment-k3x9qa" not in text
    assert 'class="log-post"' not in text
    assert "Reason: spam" in text


def test_mod_log_ban_entry_deleted_user(
    client: TestClient, logged_in: Viewer, mod_log_service: MagicMock
) -> None:
    entry = make_log_entry(
        action="user_banned",
        description="banned the user permanently",
        reason=None,
        redact_slug=None,
        target_user=make_user(username=None, deleted_at=AT),
    )
    mod_log_service.mod_log.return_value = ModLogPage([entry], None)

    response = client.get("/mod/log")

    text = " ".join(response.text.split())
    assert (
        '<span class="log-description">banned <span class="log-user">[deleted]</span>'
        " permanently</span>"
    ) in text
    assert "/mod/bans/" not in text


def test_mod_log_ban_message_link(
    client: TestClient, logged_in: Viewer, mod_log_service: MagicMock
) -> None:
    entries = [
        make_log_entry(
            slug="mod222",
            action="user_banned",
            description="banned the user for 7 days",
            redact_slug=None,
            target_user=make_user(),
            conversation_slug="convaaaa",
        ),
        make_log_entry(
            slug="mod111",
            action="user_banned",
            description="banned the user permanently",
            redact_slug=None,
            target_user=make_user(),
        ),
    ]
    mod_log_service.mod_log.return_value = ModLogPage(entries, None)

    response = client.get("/mod/log")

    assert '<a class="log-ban-message" href="/mod/mail/convaaaa">Ban message</a>' in response.text
    assert response.text.count("Ban message") == 1
