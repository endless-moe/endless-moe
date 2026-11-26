from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.data.conversations import ConversationNotFound, TeamInboxRow
from endless_moe.data.users import UserNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import Conversation, Message, User, UserGrant
from endless_moe.models.audit_event import Origin
from endless_moe.models.conversation import TeamKind, TeamState
from endless_moe.models.user_grant import Grant
from endless_moe.services.modmail import (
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
def holder(client: TestClient, auth: MagicMock) -> User:
    user = User(id=7, username="MyUser")
    set_committed_value(user, "grant_rows", [UserGrant(grant=Grant.MODMAIL)])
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
    client: TestClient, logged_in: User, modmail_service: MagicMock, method: str, path: str
) -> None:
    for name in ("inbox", "conversation", "reply", "set_archived", "compose_target", "start"):
        getattr(modmail_service, name).side_effect = NotAllowed("refused")

    response = client.request(method, path, data={"subject": "Hi", "text": "Hello"})

    assert response.status_code == 403


def test_inbox(client: TestClient, holder: User, modmail_service: MagicMock) -> None:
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
    )

    response = client.get("/mod/mail?state=archived&after=cv1abc34")

    assert response.status_code == 200
    modmail_service.inbox.assert_awaited_once_with(holder, TeamState.ARCHIVED, "cv1abc34")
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
    assert '<a href="?state=archived&amp;after=cv3abc34" rel="next">Next</a>' in text


def test_inbox_defaults_to_new_and_empty(
    client: TestClient, holder: User, modmail_service: MagicMock
) -> None:
    modmail_service.inbox.return_value = TeamInboxPage([], None)

    text = client.get("/mod/mail").text

    modmail_service.inbox.assert_awaited_once_with(holder, TeamState.NEW, None)
    assert '<a href="/mod/mail?state=new" aria-current="page">New</a>' in text
    assert "Nothing here." in text
    assert 'rel="next"' not in text


def test_inbox_unknown_state(client: TestClient, holder: User, modmail_service: MagicMock) -> None:
    response = client.get("/mod/mail?state=open")

    assert response.status_code == 404
    modmail_service.inbox.assert_not_called()


def test_nav_link_and_count_for_holder(
    client: TestClient, holder: User, modmail_service: MagicMock
) -> None:
    modmail_service.unread_count.return_value = 4

    text = client.get("/").text

    modmail_service.unread_count.assert_awaited_once_with(holder)
    assert (
        '<span><a class="logged-in-user-modmail" href="/mod/mail">Modmail</a>'
        ' <span class="unread-count">4</span></span>'
    ) in text


def test_nav_link_without_count(client: TestClient, holder: User) -> None:
    text = client.get("/").text

    assert '<a class="logged-in-user-modmail" href="/mod/mail">Modmail</a></span>' in text


def test_nav_link_absent_for_member(
    client: TestClient, logged_in: User, modmail_service: MagicMock
) -> None:
    text = client.get("/").text

    assert "logged-in-user-modmail" not in text
    modmail_service.unread_count.assert_not_called()


def test_conversation_page(client: TestClient, holder: User, modmail_service: MagicMock) -> None:
    modmail_service.conversation.return_value = _view()
    # the first count is load_user's, before the view marked the conversation read
    modmail_service.unread_count.side_effect = [3, 2]

    response = client.get("/mod/mail/cv2abc34")

    assert response.status_code == 200
    modmail_service.conversation.assert_awaited_once_with(holder, "cv2abc34")
    text = response.text
    assert '<h1 class="heading-main">About my removed post</h1>' in text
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
    assert '<span class="unread-count">2</span>' in text
    assert "About a report" not in text
    assert "About a ban" not in text


def test_conversation_page_about_report(
    client: TestClient, holder: User, modmail_service: MagicMock
) -> None:
    modmail_service.conversation.return_value = _view(report_id=31)

    text = client.get("/mod/mail/cv2abc34").text

    assert (
        '<p class="conversation-report">About a report. <a href="/mod/reports">Reports</a></p>'
    ) in text


def test_conversation_page_about_ban(
    client: TestClient, holder: User, modmail_service: MagicMock
) -> None:
    modmail_service.conversation.return_value = _view(ban_id=52)

    text = client.get("/mod/mail/cv2abc34").text

    assert (
        '<p class="conversation-ban">About a ban. <a href="/mod/bans/SomeOne">Bans</a></p>'
    ) in text


def test_conversation_page_about_ban_deleted_user(
    client: TestClient, holder: User, modmail_service: MagicMock
) -> None:
    view = _view(ban_id=52)
    modmail_service.conversation.return_value = replace(
        view, user=User(id=3, username="SomeOne", deleted_at=AT)
    )

    text = client.get("/mod/mail/cv2abc34").text

    assert '<p class="conversation-ban">About a ban.</p>' in text
    assert "/mod/bans/" not in text


def test_conversation_page_archived_deleted_user(
    client: TestClient, holder: User, modmail_service: MagicMock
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

    assert '<h1 class="heading-main">[deleted]</h1>' in text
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
    client: TestClient, holder: User, modmail_service: MagicMock
) -> None:
    modmail_service.conversation.side_effect = ConversationNotFound("cv9abc34")

    assert client.get("/mod/mail/cv9abc34").status_code == 404


def test_team_reply_unknown_kind(
    client: TestClient, holder: User, modmail_service: MagicMock
) -> None:
    response = client.post("/mod/mail/cv2abc34/reply", data={"text": "Hi", "kind": "user"})

    assert response.status_code == 422
    modmail_service.reply.assert_not_called()


@pytest.mark.parametrize("kind", list(TeamKind))
def test_team_reply(
    client: TestClient, holder: User, modmail_service: MagicMock, kind: TeamKind
) -> None:
    modmail_service.reply.return_value = Message(slug="ms5abcde")

    response = client.post("/mod/mail/CV2ABC34/reply", data={"text": "Hello", "kind": kind})

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/mail/cv2abc34#message-ms5abcde"
    modmail_service.reply.assert_awaited_once_with(
        actor=holder, slug="CV2ABC34", text="Hello", kind=kind, origin=ORIGIN
    )


def test_team_reply_default_kind(
    client: TestClient, holder: User, modmail_service: MagicMock
) -> None:
    modmail_service.reply.return_value = Message(slug="ms5abcde")

    client.post("/mod/mail/cv2abc34/reply", data={"text": "Hello"})

    assert modmail_service.reply.call_args.kwargs["kind"] == TeamKind.TEAM


def test_team_reply_htmx(client: TestClient, holder: User, modmail_service: MagicMock) -> None:
    modmail_service.reply.return_value = Message(slug="ms5abcde")

    response = client.post("/mod/mail/CV2ABC34/reply", data={"text": "Hello"}, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/mod/mail/cv2abc34"


def test_team_reply_invalid(
    client: TestClient, holder: User, modmail_service: MagicMock, preview_service: MagicMock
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
    client: TestClient, holder: User, modmail_service: MagicMock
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
    client: TestClient, holder: User, modmail_service: MagicMock, action: str, archived: bool
) -> None:
    modmail_service.set_archived.return_value = _conversation()

    response = client.post(f"/mod/mail/CV2ABC34/{action}")

    assert response.status_code == 303
    assert response.headers["location"] == "/mod/mail/cv2abc34"
    modmail_service.set_archived.assert_awaited_once_with(
        actor=holder, slug="CV2ABC34", archived=archived
    )


def test_compose_page(client: TestClient, holder: User, modmail_service: MagicMock) -> None:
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
    client: TestClient, holder: User, modmail_service: MagicMock
) -> None:
    modmail_service.start.return_value = _conversation()

    response = client.post("/mod/mail/to/reply", data={"subject": "Hi", "text": "Hello"})

    assert response.status_code == 303
    assert modmail_service.start.call_args.kwargs["username"] == "reply"
    modmail_service.reply.assert_not_called()


def test_compose_unknown_user(client: TestClient, holder: User, modmail_service: MagicMock) -> None:
    modmail_service.compose_target.side_effect = UserNotFound("nobody")

    assert client.get("/mod/mail/to/nobody").status_code == 404


@pytest.mark.parametrize("kind", [TeamKind.TEAM, TeamKind.TEAM_NAMED])
def test_team_start(
    client: TestClient, holder: User, modmail_service: MagicMock, kind: TeamKind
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


def test_team_start_htmx(client: TestClient, holder: User, modmail_service: MagicMock) -> None:
    modmail_service.start.return_value = _conversation()

    response = client.post(
        "/mod/mail/to/SomeOne", data={"subject": "Your post", "text": "Hello"}, headers=HTMX
    )

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/mod/mail/cv2abc34"
    assert modmail_service.start.call_args.kwargs["kind"] == TeamKind.TEAM


@pytest.mark.parametrize("kind", ["private_note", "user"])
def test_team_start_private_note_refused(
    client: TestClient, holder: User, modmail_service: MagicMock, kind: str
) -> None:
    response = client.post(
        "/mod/mail/to/SomeOne", data={"subject": "Your post", "text": "Hello", "kind": kind}
    )

    assert response.status_code == 422
    modmail_service.start.assert_not_called()


def test_team_start_invalid(
    client: TestClient, holder: User, modmail_service: MagicMock, preview_service: MagicMock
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
    client: TestClient, holder: User, modmail_service: MagicMock
) -> None:
    modmail_service.start.side_effect = TeamConversationInvalid(
        MEMBER, {"subject": "Hi", "text": "", "kind": "team"}, {"text": "Write something."}
    )

    response = client.post("/mod/mail/to/SomeOne", data={"subject": "Hi"}, headers=HTMX)

    assert response.status_code == 422
    assert response.text.startswith('<form id="compose-form"')
    assert "Write something." in response.text
