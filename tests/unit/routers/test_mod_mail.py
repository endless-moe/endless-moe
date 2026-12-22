import re
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.conversations import ConversationNotFound, TeamInboxRow
from endless_moe.data.users import UserNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import (
    Ban,
    Comment,
    Conversation,
    Group,
    Message,
    Post,
    Report,
    ReportReason,
    User,
)
from endless_moe.models.audit_event import Origin
from endless_moe.models.conversation import TeamKind, TeamState
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.modmail import (
    Reference,
    TeamConversationInvalid,
    TeamConversationView,
    TeamInboxPage,
    TeamMessageInvalid,
    TeamMessageView,
)

# TestClient's request.client.host and default User-Agent
ORIGIN = Origin("testclient", "testclient")
AT = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
HTMX = {"hx-request": "true"}
MEMBER = User(id=3, username="SomeOne")
MOD = User(id=8, username="ModOne")
DELETED = User(id=9, username=None, deleted_at=AT)


@pytest.fixture
def holder(client: TestClient, auth: MagicMock) -> Viewer:
    user = Viewer(
        id=7, username="MyUser", is_admin=False, grants=frozenset({Grant.MODMAIL}), ban=None
    )
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def _conversation(**values: object) -> Conversation:
    fields: dict[str, object] = {
        "id": 5,
        "slug": "cv2abc34",
        "subject": "About my removed post",
        "creator_id": 3,
        "created_at": AT,
        "last_activity_at": AT,
        "team_state": TeamState.IN_PROGRESS,
    }
    return Conversation(**(fields | values))


def _message_view(slug: str, author: User, kind: str | None, **values: object) -> TeamMessageView:
    fields: dict[str, object] = {
        "slug": slug,
        "created_at": AT,
        "kind": kind,
        "author": author,
        "deleted": False,
        "text_html": f"<p>text of {slug}</p>\n",
    }
    return TeamMessageView(**(fields | values))  # type: ignore[arg-type]


def _view(*, can_send: bool = True, **conversation: object) -> TeamConversationView:
    return TeamConversationView(
        _conversation(**conversation),
        MEMBER,
        [
            _message_view("ms1abcde", MEMBER, None),
            _message_view("ms2abcde", MOD, TeamKind.TEAM),
            _message_view("ms3abcde", MOD, TeamKind.TEAM_NAMED),
            _message_view("ms4abcde", MOD, TeamKind.PRIVATE_NOTE),
        ],
        can_send,
    )


ROUTES = [
    ("get", "/mod/mail"),
    ("get", "/mod/mail/cv2abc34"),
    ("post", "/mod/mail/cv2abc34/reply"),
    ("post", "/mod/mail/cv2abc34/archive"),
    ("post", "/mod/mail/cv2abc34/unarchive"),
    ("get", "/mod/mail/to/SomeOne"),
    ("post", "/mod/mail/to/SomeOne"),
]


@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_logged_out_redirects_to_login(
    client: TestClient, modmail_service: MagicMock, method: str, path: str
) -> None:
    response = client.request(method, path)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert modmail_service.method_calls == []


@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_team_routes_refused(
    client: TestClient, logged_in: Viewer, modmail_service: MagicMock, method: str, path: str
) -> None:
    for name in ("inbox", "conversation", "reply", "set_archived", "compose_target", "start"):
        getattr(modmail_service, name).side_effect = NotAllowed("refused")

    response = client.request(method, path, data={"subject": "Hi", "text": "Hello"})

    assert response.status_code == 403


def test_inbox(client: TestClient, holder: Viewer, modmail_service: MagicMock) -> None:
    modmail_service.inbox.return_value = TeamInboxPage(
        [
            TeamInboxRow(_conversation(), MEMBER, True),
            TeamInboxRow(
                _conversation(id=6, slug="cv3abc34", subject=None, subject_deleted_at=AT),
                DELETED,
                False,
            ),
        ],
        "cv3abc34",
        "cv2abc34",
    )

    response = client.get("/mod/mail?state=archived&after=cv1abc34")

    assert response.status_code == 200
    modmail_service.inbox.assert_awaited_once_with(holder, TeamState.ARCHIVED, "cv1abc34", None)
    text = response.text
    assert '<a href="/mod/mail?state=new">New</a>' in text
    assert '<a href="/mod/mail?state=in_progress">In progress</a>' in text
    assert '<a href="/mod/mail?state=archived" aria-current="page">Archived</a>' in text
    assert '<li class="conversation-row unread">' in text
    assert '<li class="conversation-row">' in text
    assert text.count("Unread</span>") == 1
    assert (
        '<a class="conversation-subject" href="/mod/mail/cv2abc34">About my removed post</a>'
        in text
    )
    assert '<a class="conversation-subject" href="/mod/mail/cv3abc34">[deleted]</a>' in text
    assert '<a class="message-author" href="/user/SomeOne">SomeOne</a>' in text
    assert '<span class="message-author">[deleted]</span>' in text
    assert (
        '<nav class="pagination"><a href="?state=archived&amp;before=cv2abc34" rel="prev">Prev</a>'
        '<a href="?state=archived&amp;after=cv3abc34" rel="next">Next</a></nav>'
    ) in text


def test_inbox_before(client: TestClient, holder: Viewer, modmail_service: MagicMock) -> None:
    modmail_service.inbox.return_value = TeamInboxPage([], None)

    response = client.get("/mod/mail?state=in_progress&before=cv1abc34")

    assert response.status_code == 200
    modmail_service.inbox.assert_awaited_once_with(holder, TeamState.IN_PROGRESS, None, "cv1abc34")


def test_inbox_both_cursors(client: TestClient, holder: Viewer, modmail_service: MagicMock) -> None:
    response = client.get("/mod/mail?after=cv1abc34&before=cv2abc34")

    assert response.status_code == 404
    modmail_service.inbox.assert_not_called()


def test_inbox_reference_labels(
    client: TestClient, holder: Viewer, modmail_service: MagicMock
) -> None:
    modmail_service.inbox.return_value = TeamInboxPage(
        [
            TeamInboxRow(_conversation(id=1, slug="cv1abc34", post_id=2), MEMBER, False),
            TeamInboxRow(_conversation(id=2, slug="cv2abc34", comment_id=3), MEMBER, False),
            TeamInboxRow(_conversation(id=3, slug="cv3abc34", ban_id=4), MEMBER, False),
            TeamInboxRow(_conversation(id=4, slug="cv4abc34", report_id=5), MEMBER, False),
            TeamInboxRow(_conversation(id=5, slug="cv5abc34"), MEMBER, False),
        ],
        None,
    )

    text = client.get("/mod/mail").text

    labels = re.findall(r'<span class="reference-label">(\w+)</span>', text)
    assert labels == ["Appeal", "Appeal", "Ban", "Report"]


def test_inbox_defaults_to_new_and_empty(
    client: TestClient, holder: Viewer, modmail_service: MagicMock
) -> None:
    modmail_service.inbox.return_value = TeamInboxPage([], None)

    text = client.get("/mod/mail").text

    modmail_service.inbox.assert_awaited_once_with(holder, TeamState.NEW, None, None)
    assert '<a href="/mod/mail?state=new" aria-current="page">New</a>' in text
    assert "Nothing here." in text
    assert 'class="pagination"' not in text


def test_inbox_unknown_state(
    client: TestClient, holder: Viewer, modmail_service: MagicMock
) -> None:
    response = client.get("/mod/mail?state=open")

    assert response.status_code == 404
    modmail_service.inbox.assert_not_called()


def test_nav_link_and_count_for_holder(
    client: TestClient, holder: Viewer, modmail_service: MagicMock
) -> None:
    modmail_service.unread_count.return_value = 4

    text = client.get("/").text

    modmail_service.unread_count.assert_awaited_once_with(holder)
    assert (
        '<li><a href="/mod/mail">Modmail</a>'
        ' <span class="unread-count unread-count-mod">4</span></li>'
    ) in text


def test_nav_link_without_count(client: TestClient, holder: Viewer) -> None:
    text = client.get("/").text

    assert '<li><a href="/mod/mail">Modmail</a></li>' in text


def test_nav_link_absent_for_member(
    client: TestClient, logged_in: Viewer, modmail_service: MagicMock
) -> None:
    text = client.get("/").text

    assert 'href="/mod/mail"' not in text
    modmail_service.unread_count.assert_not_called()


def test_conversation_page(client: TestClient, holder: Viewer, modmail_service: MagicMock) -> None:
    modmail_service.conversation.return_value = _view()
    # the first count is current_viewer's, before the view marked the conversation read
    modmail_service.unread_count.side_effect = [3, 2]

    response = client.get("/mod/mail/cv2abc34")

    assert response.status_code == 200
    modmail_service.conversation.assert_awaited_once_with(holder, "cv2abc34")
    text = response.text
    assert '<h1 class="heading-main">Moderation</h1>' in text
    assert '<h2 class="heading-mod">About my removed post</h2>' in text
    assert 'With <a class="message-author" href="/user/SomeOne">SomeOne</a>' in text
    assert '<article id="message-ms1abcde" class="message">' in text
    assert '<article id="message-ms2abcde" class="message official official-moderator">' in text
    assert (
        '<span class="message-author">Moderation team</span>'
        ' <span class="official-label">Moderator</span>'
        ' <span class="message-sent-by">(sent by'
        ' <a class="message-author" href="/user/ModOne">ModOne</a>)</span>'
    ) in text
    assert '<article id="message-ms3abcde" class="message official official-moderator">' in text
    assert '<span class="message-author">Moderation team (ModOne)</span>' in text
    assert '<article id="message-ms4abcde" class="message private-note">' in text
    assert (
        '<span class="private-note-label">Private note</span>'
        ' <a class="message-author" href="/user/ModOne">ModOne</a>'
    ) in text
    for slug in ("ms1abcde", "ms2abcde", "ms3abcde", "ms4abcde"):
        assert f"<p>text of {slug}</p>" in text
    assert 'action="/mod/mail/cv2abc34/reply#reply-form"' in text
    assert 'id="kind-team" name="kind" type="radio" value="team" checked' in text
    assert 'value="private_note">' in text
    assert '<p class="mail-state">In progress</p>' in text
    assert 'action="/mod/mail/cv2abc34/archive"' in text
    assert "/unarchive" not in text
    assert "delete-control" not in text
    assert '<span class="unread-count unread-count-mod">2</span>' in text
    assert "mail-reference" not in text


def _login(client: TestClient, auth: MagicMock, *grants: Grant, is_admin: bool = False) -> Viewer:
    user = Viewer(id=7, username="MyUser", is_admin=is_admin, grants=frozenset(grants), ban=None)
    client.cookies.set("session", "token")
    auth.current_user.return_value = user
    return user


def _post(**values: object) -> Post:
    fields: dict[str, object] = {
        "id": 1,
        "slug": "abc123",
        "title": "NGNL season 2 announced",
        "user_id": 3,
        "created_at": AT,
        "tags": [],
        "group": Group(id=1, path="anime"),
        "user": MEMBER,
        "removed_by": None,
    }
    return Post(**(fields | values))


def _removed() -> dict[str, Any]:
    return {"removed_at": AT, "removed_by_id": 8, "removed_by": MOD, "removal_reason": "Spam"}


def _comment(*, post: Post | None = None, **values: object) -> Comment:
    fields: dict[str, object] = {
        "id": 11,
        "slug": "k3x9qa",
        "post_id": 1,
        "user_id": 3,
        "text": "the comment",
        "created_at": AT,
        "post": post or _post(),
        "user": MEMBER,
        "removed_by": None,
    }
    return Comment(**(fields | values))


def _referring(reference: Reference) -> TeamConversationView:
    return replace(_view(), reference=reference)


REMOVE_POST_ACTION = 'action="/~anime/abc123/mod/remove"'
RESTORE_POST_ACTION = 'action="/~anime/abc123/mod/restore"'
BACK = 'name="back"'


def test_reference_post_with_remove_grant(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    _login(client, auth, Grant.MODMAIL, Grant.POST_REMOVE)
    post = _post(**_removed())
    modmail_service.conversation.return_value = _referring(
        Reference(
            "post", post=post, item_visible=True, post_visible=True, content_html="<p>body</p>"
        )
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert '<h2 class="mail-reference-heading">Appealed post</h2>' in text
    assert (
        '<p class="mail-reference-title"><a href="/~anime/abc123">NGNL season 2 announced</a></p>'
        in text
    )
    assert '<p class="removed-label">Removed by ModOne: Spam</p>' in text
    assert '<div class="post-text" hx-ignore><p>body</p></div>' in text
    assert '<a href="/~anime/abc123">View in place</a>' in text
    assert RESTORE_POST_ACTION in text
    assert REMOVE_POST_ACTION not in text
    # Remove and Restore read this page out of Referer
    assert BACK not in text


@pytest.mark.parametrize(
    ("grants", "control"),
    [((Grant.MODMAIL,), False), ((Grant.MODMAIL, Grant.POST_REMOVE), True)],
)
def test_reference_controls_by_grant(
    client: TestClient,
    auth: MagicMock,
    modmail_service: MagicMock,
    grants: tuple[Grant, ...],
    control: bool,
) -> None:
    _login(client, auth, *grants)
    modmail_service.conversation.return_value = _referring(
        Reference("post", post=_post(), item_visible=True, post_visible=True)
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert "NGNL season 2 announced" in text
    assert (REMOVE_POST_ACTION in text) is control
    assert BACK not in text
    assert RESTORE_POST_ACTION not in text


def test_reference_removed_by_author_holder(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    # a holder sees their own removed post without the remove grant, but not who removed it
    _login(client, auth, Grant.MODMAIL)
    modmail_service.conversation.return_value = _referring(
        Reference("post", post=_post(**_removed()), item_visible=True, post_visible=True)
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert '<p class="removed-label">Removed</p>' in text
    assert "Spam" not in text
    assert RESTORE_POST_ACTION not in text


def test_reference_item_not_visible(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    _login(client, auth, Grant.MODMAIL)
    modmail_service.conversation.return_value = _referring(
        Reference("post", post=_post(**_removed()))
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert '<p class="mail-reference-hidden">A removed post</p>' in text
    for hidden in ("NGNL", "Removed by", "Spam", "View in place", BACK):
        assert hidden not in text


@pytest.mark.parametrize(
    ("grants", "notice"),
    [((Grant.MODMAIL,), False), ((Grant.MODMAIL, Grant.POST_REMOVE), True)],
)
def test_reference_item_deleted(
    client: TestClient,
    auth: MagicMock,
    modmail_service: MagicMock,
    grants: tuple[Grant, ...],
    notice: bool,
) -> None:
    _login(client, auth, *grants)
    post = _post(deleted_at=AT, admin_deleted=True, **_removed())
    modmail_service.conversation.return_value = _referring(Reference("post", post=post))

    text = client.get("/mod/mail/cv2abc34").text

    assert '<p class="mail-reference-hidden">[deleted]</p>' in text
    assert ('<p class="deleted-label">Deleted by an admin</p>' in text) is notice
    for hidden in ("NGNL", "A removed post", BACK):
        assert hidden not in text


def test_reference_item_author_deleted(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    _login(client, auth, Grant.MODMAIL, Grant.POST_REMOVE)
    modmail_service.conversation.return_value = _referring(
        Reference("post", post=_post(deleted_at=AT))
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert '<p class="mail-reference-hidden">[deleted]</p>' in text
    assert "deleted-label" not in text


@pytest.mark.parametrize(
    ("admin_deleted", "label"), [(True, "Deleted by an admin"), (False, "Deleted")]
)
def test_reference_admin_sees_deleted(
    client: TestClient,
    auth: MagicMock,
    modmail_service: MagicMock,
    admin_deleted: bool,
    label: str,
) -> None:
    _login(client, auth, is_admin=True)
    post = _post(deleted_at=AT, admin_deleted=admin_deleted)
    modmail_service.conversation.return_value = _referring(
        Reference(
            "post", post=post, item_visible=True, post_visible=True, content_html="<p>body</p>"
        )
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert f'<p class="deleted-label">{label}</p>' in text
    assert "<p>body</p>" in text
    assert BACK not in text


def test_reference_comment(client: TestClient, auth: MagicMock, modmail_service: MagicMock) -> None:
    _login(client, auth, Grant.MODMAIL, Grant.COMMENT_REMOVE)
    comment = _comment(**_removed())
    modmail_service.conversation.return_value = _referring(
        Reference(
            "comment",
            post=comment.post,
            comment=comment,
            item_visible=True,
            post_visible=True,
            content_html="<p>the comment</p>",
        )
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert '<h2 class="mail-reference-heading">Appealed comment</h2>' in text
    assert (
        '<p class="mail-reference-title">Comment on'
        ' <a href="/~anime/abc123/ngnl_season_2_announced">NGNL season 2 announced</a></p>'
    ) in text
    assert '<a class="comment-author" href="/user/SomeOne">SomeOne</a>' in text
    assert '<p class="removed-label">Removed by ModOne: Spam</p>' in text
    assert '<div class="comment-text" hx-ignore><p>the comment</p></div>' in text
    assert (
        '<a href="/~anime/abc123/ngnl_season_2_announced#comment-k3x9qa">View in place</a>' in text
    )
    assert 'action="/~anime/abc123/comments/k3x9qa/mod/restore"' in text
    assert BACK not in text


@pytest.mark.parametrize(
    ("values", "shown"),
    [({"removed_at": AT, "removed_by_id": 8}, "[removed]"), ({"deleted_at": AT}, "[deleted]")],
)
def test_reference_comment_on_hidden_post(
    client: TestClient,
    auth: MagicMock,
    modmail_service: MagicMock,
    values: dict[str, object],
    shown: str,
) -> None:
    _login(client, auth, Grant.MODMAIL)
    comment = _comment(post=_post(**values))
    modmail_service.conversation.return_value = _referring(
        Reference("comment", post=comment.post, comment=comment, item_visible=True)
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert f'<p class="mail-reference-title">Comment on {shown}</p>' in text
    assert "NGNL" not in text


def test_reference_comment_not_visible(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    _login(client, auth, Grant.MODMAIL)
    comment = _comment(**_removed())
    modmail_service.conversation.return_value = _referring(
        Reference("comment", post=comment.post, comment=comment, post_visible=True)
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert '<p class="mail-reference-hidden">A removed comment</p>' in text
    assert "NGNL" not in text
    assert "the comment" not in text


def _ban(**values: object) -> Ban:
    fields: dict[str, object] = {
        "id": 52,
        "user_id": 3,
        "banned_by_id": 8,
        "created_at": AT,
        "expires_at": None,
        "reason": "Repeated spam",
        "lifted_at": None,
    }
    return Ban(**(fields | values))


UNBAN_ACTION = 'action="/mod/bans/SomeOne/unban"'
BANS_LINK = '<a href="/mod/bans/SomeOne">Bans</a>'


def test_reference_ban_active(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    _login(client, auth, Grant.MODMAIL, Grant.USER_BAN)
    modmail_service.conversation.return_value = _referring(
        Reference("ban", ban=_ban(), ban_active=True)
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert '<h2 class="mail-reference-heading">Ban</h2>' in text
    assert '<dd><time datetime="2026-11-22T12:00:00+00:00">2026-11-22 12:00 UTC</time></dd>' in text
    assert "<dd>Permanent</dd>" in text
    assert "<dd>Repeated spam</dd>" in text
    assert '<dd class="ban-state">Active</dd>' in text
    assert UNBAN_ACTION in text
    # Unban reads this page out of Referer
    assert BACK not in text
    assert BANS_LINK in text


def test_reference_ban_without_grant(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    _login(client, auth, Grant.MODMAIL)
    modmail_service.conversation.return_value = _referring(
        Reference("ban", ban=_ban(), ban_active=True)
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert '<dd class="ban-state">Active</dd>' in text
    assert "Repeated spam" not in text
    assert UNBAN_ACTION not in text
    assert "/mod/bans/" not in text


LATER = datetime(2026, 11, 25, 9, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("values", "until", "state"),
    [
        (
            {"lifted_at": LATER},
            "<dd>Permanent</dd>",
            'Lifted <time datetime="2026-11-25T09:30:00+00:00">2026-11-25 09:30 UTC</time>',
        ),
        (
            {"expires_at": LATER},
            '<dd><time datetime="2026-11-25T09:30:00+00:00">2026-11-25 09:30 UTC</time></dd>',
            'Expired <time datetime="2026-11-25T09:30:00+00:00">2026-11-25 09:30 UTC</time>',
        ),
    ],
)
def test_reference_ban_ended(
    client: TestClient,
    auth: MagicMock,
    modmail_service: MagicMock,
    values: dict[str, object],
    until: str,
    state: str,
) -> None:
    _login(client, auth, Grant.MODMAIL, Grant.USER_BAN)
    modmail_service.conversation.return_value = _referring(Reference("ban", ban=_ban(**values)))

    text = client.get("/mod/mail/cv2abc34").text

    assert until in text
    assert f'<dd class="ban-state">{state}</dd>' in text
    assert UNBAN_ACTION not in text
    assert BANS_LINK in text


def test_reference_ban_deleted_user(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    _login(client, auth, Grant.MODMAIL, Grant.USER_BAN)
    view = _referring(Reference("ban", ban=_ban(), ban_active=True))
    modmail_service.conversation.return_value = replace(view, user=DELETED)

    text = client.get("/mod/mail/cv2abc34").text

    assert '<dd class="ban-state">Active</dd>' in text
    assert "/mod/bans/" not in text


def _report(post: Post | None = None, comment: Comment | None = None, **values: object) -> Report:
    fields: dict[str, object] = {
        "id": 31,
        "slug": "rep12345",
        "reporter_id": 3,
        "created_at": AT,
        "text": "Looks like spam",
        "reasons": [ReportReason(id=1, label="Spam"), ReportReason(id=2, label="Off-topic")],
        "post": post,
        "comment": comment,
    }
    return Report(**(fields | values))


APPROVE_POST_ACTION = 'action="/mod/reports/item/abc123/approve"'


def test_reference_report_with_grants(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    _login(client, auth, Grant.MODMAIL, Grant.REPORTS, Grant.POST_REMOVE)
    post = _post()
    modmail_service.conversation.return_value = _referring(
        Reference("report", post=post, item_visible=True, post_visible=True, report=_report(post))
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert '<h2 class="mail-reference-heading">Reported post</h2>' in text
    assert "NGNL season 2 announced" in text
    assert '<span class="report-reasons">Spam, Off-topic</span>' in text
    assert '<p class="report-text">Looks like spam</p>' in text
    assert "report-outcome" not in text
    assert '<a href="/mod/reports">Reports</a>' in text
    assert APPROVE_POST_ACTION in text
    assert REMOVE_POST_ACTION in text
    # Approve and Remove read this page out of Referer
    assert BACK not in text


def test_reference_report_without_grants(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    _login(client, auth, Grant.MODMAIL)
    post = _post()
    modmail_service.conversation.return_value = _referring(
        Reference("report", post=post, item_visible=True, post_visible=True, report=_report(post))
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert "NGNL season 2 announced" in text
    for hidden in ("Off-topic", "Looks like spam", "/mod/reports", BACK):
        assert hidden not in text


def test_reference_report_closed_on_removed_comment(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    _login(client, auth, Grant.MODMAIL, Grant.REPORTS, Grant.COMMENT_REMOVE)
    comment = _comment(**_removed())
    report = _report(comment=comment, closed_at=AT, outcome="removed")
    modmail_service.conversation.return_value = _referring(
        Reference(
            "report",
            post=comment.post,
            comment=comment,
            item_visible=True,
            post_visible=True,
            report=report,
        )
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert '<h2 class="mail-reference-heading">Reported comment</h2>' in text
    assert '<span class="report-outcome">removed</span>' in text
    assert "/approve" not in text
    # the queue's decisions only: no Restore
    assert "/mod/restore" not in text
    assert "/mod/remove" not in text


def test_reference_report_open_comment_approve(
    client: TestClient, auth: MagicMock, modmail_service: MagicMock
) -> None:
    _login(client, auth, Grant.MODMAIL, Grant.REPORTS)
    comment = _comment()
    modmail_service.conversation.return_value = _referring(
        Reference(
            "report",
            post=comment.post,
            comment=comment,
            item_visible=True,
            post_visible=True,
            report=_report(comment=comment, reasons=[], text=None),
        )
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert 'action="/mod/reports/item/abc123/k3x9qa/approve"' in text
    assert "report-reasons" not in text
    assert "report-text" not in text
    assert "/mod/remove" not in text


def test_conversation_page_archived_deleted_user(
    client: TestClient, holder: Viewer, modmail_service: MagicMock
) -> None:
    view = TeamConversationView(
        _conversation(team_state=TeamState.ARCHIVED, subject=None, subject_deleted_at=AT),
        DELETED,
        [
            _message_view("ms1abcde", DELETED, None, deleted=True, text_html=None),
            _message_view("ms2abcde", DELETED, TeamKind.TEAM),
            _message_view("ms3abcde", DELETED, TeamKind.TEAM_NAMED),
            _message_view("ms4abcde", DELETED, TeamKind.PRIVATE_NOTE),
        ],
        can_send=False,
    )
    modmail_service.conversation.return_value = view

    text = client.get("/mod/mail/cv2abc34").text

    assert '<h2 class="heading-mod">[deleted]</h2>' in text
    assert 'With <span class="message-author">[deleted]</span>' in text
    assert '<div class="message-text message-deleted">[deleted]</div>' in text
    assert "text of ms1abcde" not in text
    assert '(sent by <span class="message-author">[deleted]</span>)' in text
    assert '<span class="message-author">Moderation team ([deleted])</span>' in text
    assert (
        '<span class="private-note-label">Private note</span>'
        ' <span class="message-author">[deleted]</span>'
    ) in text
    assert "reply-form" not in text
    assert '<p class="mail-state">Archived</p>' in text
    assert 'action="/mod/mail/cv2abc34/unarchive"' in text
    assert 'action="/mod/mail/cv2abc34/archive"' not in text


def test_conversation_not_found(
    client: TestClient, holder: Viewer, modmail_service: MagicMock
) -> None:
    modmail_service.conversation.side_effect = ConversationNotFound("cv9abc34")

    assert client.get("/mod/mail/cv9abc34").status_code == 404


def test_team_reply_unknown_kind(
    client: TestClient, holder: Viewer, modmail_service: MagicMock
) -> None:
    response = client.post("/mod/mail/cv2abc34/reply", data={"text": "Hi", "kind": "user"})

    assert response.status_code == 422
    modmail_service.reply.assert_not_called()


@pytest.mark.parametrize("kind", list(TeamKind))
def test_team_reply(
    client: TestClient, holder: Viewer, modmail_service: MagicMock, kind: TeamKind
) -> None:
    modmail_service.reply.return_value = Message(slug="ms5abcde")

    response = client.post("/mod/mail/CV2ABC34/reply", data={"text": "Hello", "kind": kind})

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/mail/cv2abc34#message-ms5abcde"
    modmail_service.reply.assert_awaited_once_with(
        actor=holder, slug="CV2ABC34", text="Hello", kind=kind, origin=ORIGIN
    )


def test_team_reply_default_kind(
    client: TestClient, holder: Viewer, modmail_service: MagicMock
) -> None:
    modmail_service.reply.return_value = Message(slug="ms5abcde")

    client.post("/mod/mail/cv2abc34/reply", data={"text": "Hello"})

    assert modmail_service.reply.call_args.kwargs["kind"] == TeamKind.TEAM


def test_team_reply_htmx(client: TestClient, holder: Viewer, modmail_service: MagicMock) -> None:
    modmail_service.reply.return_value = Message(slug="ms5abcde")

    response = client.post("/mod/mail/CV2ABC34/reply", data={"text": "Hello"}, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/mod/mail/cv2abc34"


def test_team_reply_invalid(
    client: TestClient, holder: Viewer, modmail_service: MagicMock, preview_service: MagicMock
) -> None:
    modmail_service.reply.side_effect = TeamMessageInvalid(
        {"text": "", "kind": "private_note"}, {"text": "Write something."}
    )
    modmail_service.conversation.return_value = _view()

    response = client.post("/mod/mail/cv2abc34/reply", data={"text": " ", "kind": "private_note"})

    assert response.status_code == 422
    preview_service.form_preview.assert_awaited_once_with("")
    text = response.text
    assert "Write something." in text
    assert "text of ms4abcde" in text
    assert 'value="private_note" checked' in text
    assert 'value="team" checked' not in text


def test_team_reply_invalid_htmx(
    client: TestClient, holder: Viewer, modmail_service: MagicMock
) -> None:
    modmail_service.reply.side_effect = TeamMessageInvalid(
        {"text": "x" * 3, "kind": "team_named"}, {"text": "Too long."}
    )

    response = client.post(
        "/mod/mail/CV2ABC34/reply", data={"text": "xxx", "kind": "team_named"}, headers=HTMX
    )

    assert response.status_code == 422
    text = response.text
    assert text.startswith('<form id="reply-form"')
    assert 'action="/mod/mail/cv2abc34/reply#reply-form"' in text
    assert "Too long." in text
    assert 'value="team_named" checked' in text
    modmail_service.conversation.assert_not_called()


@pytest.mark.parametrize(("action", "archived"), [("archive", True), ("unarchive", False)])
def test_archive_routes(
    client: TestClient, holder: Viewer, modmail_service: MagicMock, action: str, archived: bool
) -> None:
    modmail_service.set_archived.return_value = _conversation()

    response = client.post(f"/mod/mail/CV2ABC34/{action}")

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/mail/cv2abc34"
    modmail_service.set_archived.assert_awaited_once_with(
        actor=holder, slug="CV2ABC34", archived=archived
    )


def test_compose_page(client: TestClient, holder: Viewer, modmail_service: MagicMock) -> None:
    modmail_service.compose_target.return_value = MEMBER

    response = client.get("/mod/mail/to/someone")

    assert response.status_code == 200
    modmail_service.compose_target.assert_awaited_once_with(holder, "someone")
    text = response.text
    assert '<h1 class="heading-main">Message to SomeOne as moderators</h1>' in text
    assert 'action="/mod/mail/to/SomeOne"' in text
    assert 'id="kind-team" name="kind" type="radio" value="team" checked' in text
    assert 'value="team_named">' in text
    assert "private_note" not in text


def test_compose_routes_before_slug_routes(
    client: TestClient, holder: Viewer, modmail_service: MagicMock
) -> None:
    modmail_service.start.return_value = _conversation()

    response = client.post("/mod/mail/to/reply", data={"subject": "Hi", "text": "Hello"})

    assert response.status_code == 303
    assert modmail_service.start.call_args.kwargs["username"] == "reply"
    modmail_service.reply.assert_not_called()


def test_compose_unknown_user(
    client: TestClient, holder: Viewer, modmail_service: MagicMock
) -> None:
    modmail_service.compose_target.side_effect = UserNotFound("nobody")

    assert client.get("/mod/mail/to/nobody").status_code == 404


@pytest.mark.parametrize("kind", [TeamKind.TEAM, TeamKind.TEAM_NAMED])
def test_team_start(
    client: TestClient, holder: Viewer, modmail_service: MagicMock, kind: TeamKind
) -> None:
    modmail_service.start.return_value = _conversation()

    response = client.post(
        "/mod/mail/to/SomeOne", data={"subject": "Your post", "text": "Hello", "kind": kind}
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/mail/cv2abc34"
    modmail_service.start.assert_awaited_once_with(
        actor=holder,
        username="SomeOne",
        subject="Your post",
        text="Hello",
        kind=kind,
        origin=ORIGIN,
    )


def test_team_start_htmx(client: TestClient, holder: Viewer, modmail_service: MagicMock) -> None:
    modmail_service.start.return_value = _conversation()

    response = client.post(
        "/mod/mail/to/SomeOne", data={"subject": "Your post", "text": "Hello"}, headers=HTMX
    )

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/mod/mail/cv2abc34"
    assert modmail_service.start.call_args.kwargs["kind"] == TeamKind.TEAM


@pytest.mark.parametrize("kind", ["private_note", "user"])
def test_team_start_private_note_refused(
    client: TestClient, holder: Viewer, modmail_service: MagicMock, kind: str
) -> None:
    response = client.post(
        "/mod/mail/to/SomeOne", data={"subject": "Your post", "text": "Hello", "kind": kind}
    )

    assert response.status_code == 422
    modmail_service.start.assert_not_called()


def test_team_start_invalid(
    client: TestClient, holder: Viewer, modmail_service: MagicMock, preview_service: MagicMock
) -> None:
    modmail_service.start.side_effect = TeamConversationInvalid(
        MEMBER,
        {"subject": "", "text": "Hello", "kind": "team_named"},
        {"subject": "Write a subject."},
    )

    response = client.post(
        "/mod/mail/to/someone", data={"subject": "", "text": "Hello", "kind": "team_named"}
    )

    assert response.status_code == 422
    preview_service.form_preview.assert_awaited_once_with("Hello")
    text = response.text
    assert '<h1 class="heading-main">Message to SomeOne as moderators</h1>' in text
    assert "Write a subject." in text
    assert 'value="team_named" checked' in text


def test_team_start_invalid_htmx(
    client: TestClient, holder: Viewer, modmail_service: MagicMock
) -> None:
    modmail_service.start.side_effect = TeamConversationInvalid(
        MEMBER, {"subject": "Hi", "text": "", "kind": "team"}, {"text": "Write something."}
    )

    response = client.post("/mod/mail/to/SomeOne", data={"subject": "Hi"}, headers=HTMX)

    assert response.status_code == 422
    assert response.text.startswith('<form id="compose-form"')
    assert "Write something." in response.text


def _header(html: str) -> str:
    start = html.index('<header id="site-header">')
    return html[start : html.index("</header>", start)]


def test_compose_page_header_context(
    client: TestClient, holder: Viewer, modmail_service: MagicMock
) -> None:
    modmail_service.compose_target.return_value = MEMBER

    header = _header(client.get("/mod/mail/to/someone").text)

    assert '<a href="/user/SomeOne">SomeOne</a>' in header


def test_compose_page_has_no_tabs(
    client: TestClient, holder: Viewer, modmail_service: MagicMock
) -> None:
    modmail_service.compose_target.return_value = MEMBER

    assert '<nav class="tabs" aria-label="Moderation">' not in client.get("/mod/mail/to/x").text


def test_conversation_page_modmail_tab(
    client: TestClient, holder: Viewer, modmail_service: MagicMock
) -> None:
    modmail_service.conversation.return_value = _view()

    text = client.get("/mod/mail/cv2abc34").text

    assert '<a href="/mod/mail" aria-current="page">Modmail</a>' in text
    assert '<div class="site-header-context"></div>' in _header(text)
    assert "Back to" in text
