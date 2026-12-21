from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, call

import pytest
from fastapi.testclient import TestClient

from endless_moe.data.comments import CommentNotFound
from endless_moe.data.conversations import ConversationNotFound, ConversationRow, MessageNotFound
from endless_moe.data.posts import PostNotFound
from endless_moe.data.rate_limits import RateLimited
from endless_moe.data.users import UserNotFound
from endless_moe.errors import Banned, NotAllowed
from endless_moe.models import Comment, Conversation, Group, Message, Post, User
from endless_moe.models.audit_event import Origin
from endless_moe.models.conversation import TeamState
from endless_moe.models.viewer import Viewer
from endless_moe.services.conversations import (
    AppealExists,
    AppealTarget,
    ConversationInvalid,
    ConversationPage,
    ConversationView,
    MessageInvalid,
    MessageView,
)

# TestClient's request.client.host and default User-Agent
ORIGIN = Origin("testclient", "testclient")
AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
HTMX = {"hx-request": "true"}
OTHER = User(id=3, username="SomeOne")


def _conversation(**values: object) -> Conversation:
    fields: dict[str, object] = {
        "id": 5,
        "slug": "cv2abc34",
        "subject": "About the rewatch",
        "creator_id": 7,
        "created_at": AT,
        "last_activity_at": AT,
    }
    return Conversation(**(fields | values))


def _message_view(slug: str, author: User | Viewer | None, **values: object) -> MessageView:
    if isinstance(author, Viewer):
        author = User(id=author.id, username=author.username)
    fields: dict[str, object] = {
        "slug": slug,
        "created_at": AT,
        "author": author,
        "own": author is not None and author.id == 7,
        "deleted": False,
        "text_html": f"<p>text of {slug}</p>\n",
    }
    return MessageView(**(fields | values))  # type: ignore[arg-type]


def _view(viewer: Viewer, *, can_reply: bool = True) -> ConversationView:
    return ConversationView(
        _conversation(),
        OTHER,
        [
            _message_view("ms1abcde", viewer),
            _message_view("ms2abcde", OTHER),
        ],
        can_reply,
    )


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/messages"),
        ("get", "/messages/to/SomeOne"),
        ("post", "/messages/to/SomeOne"),
        ("get", "/messages/mods"),
        ("post", "/messages/mods"),
        ("get", "/messages/appeal/pst12"),
        ("post", "/messages/appeal/pst12"),
        ("get", "/messages/appeal/pst12/cmt123"),
        ("post", "/messages/appeal/pst12/cmt123"),
        ("get", "/messages/cv2abc34"),
        ("post", "/messages/cv2abc34/reply"),
        ("post", "/messages/cv2abc34/ms1abcde/delete"),
    ],
)
def test_logged_out_redirects_to_login(
    client: TestClient, conversation_service: MagicMock, method: str, path: str
) -> None:
    response = client.request(method, path)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert conversation_service.method_calls == []


def test_list(client: TestClient, logged_in: Viewer, conversation_service: MagicMock) -> None:
    conversation_service.inbox.return_value = ConversationPage(
        [
            ConversationRow(_conversation(), OTHER, True),
            ConversationRow(
                _conversation(id=6, slug="cv3abc34", subject="Second one"),
                User(id=4, username="Another"),
                False,
            ),
        ],
        "cv3abc34",
        "cv2abc34",
    )

    response = client.get("/messages?after=cv1abc34")

    assert response.status_code == 200
    conversation_service.inbox.assert_awaited_once_with(logged_in, "cv1abc34", None)
    text = response.text
    assert '<li class="conversation-row unread">' in text
    assert '<li class="conversation-row">' in text
    assert text.count("Unread</span>") == 1
    assert '<a class="conversation-subject" href="/messages/cv2abc34">About the rewatch</a>' in text
    assert '<a class="conversation-subject" href="/messages/cv3abc34">Second one</a>' in text
    assert '<a class="message-author" href="/user/SomeOne">SomeOne</a>' in text
    assert '<a class="message-author" href="/user/Another">Another</a>' in text
    assert (
        '<nav class="pagination"><a href="?before=cv2abc34" rel="prev">Prev</a>'
        '<a href="?after=cv3abc34" rel="next">Next</a></nav>'
    ) in text


def test_list_before(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.inbox.return_value = ConversationPage([], None)

    response = client.get("/messages?before=cv1abc34")

    assert response.status_code == 200
    conversation_service.inbox.assert_awaited_once_with(logged_in, None, "cv1abc34")


def test_list_both_cursors(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    response = client.get("/messages?after=cv1abc34&before=cv2abc34")

    assert response.status_code == 404
    conversation_service.inbox.assert_not_awaited()


def test_list_deleted_other_and_subject(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.inbox.return_value = ConversationPage(
        [
            ConversationRow(
                _conversation(subject_deleted_at=AT),
                User(id=3, username=None, deleted_at=AT),
                False,
            ),
            ConversationRow(
                _conversation(id=6, slug="cv3abc34", subject=None, subject_deleted_at=AT),
                OTHER,
                False,
            ),
        ],
        None,
    )

    text = client.get("/messages").text

    assert '<span class="message-author">[deleted]</span>' in text
    assert '<a class="conversation-subject" href="/messages/cv2abc34">[deleted]</a>' in text
    assert '<a class="conversation-subject" href="/messages/cv3abc34">[deleted]</a>' in text
    assert "About the rewatch" not in text
    assert 'class="pagination"' not in text


def test_list_empty(client: TestClient, logged_in: Viewer, conversation_service: MagicMock) -> None:
    conversation_service.inbox.return_value = ConversationPage([], None)

    assert "No messages yet." in client.get("/messages").text


def test_compose_page(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.compose_target.return_value = OTHER

    response = client.get("/messages/to/someone")

    assert response.status_code == 200
    conversation_service.compose_target.assert_awaited_once_with(logged_in, "someone")
    text = response.text
    assert "Message to SomeOne" in text
    assert 'action="/messages/to/SomeOne"' in text
    assert 'name="subject"' in text
    assert 'maxlength="200"' in text
    assert 'name="text"' in text
    assert ">Send</button>" in text


def test_compose_unknown(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.compose_target.side_effect = UserNotFound("nobody")

    assert client.get("/messages/to/nobody").status_code == 404


def test_compose_not_allowed(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.compose_target.side_effect = NotAllowed("self")

    assert client.get("/messages/to/MyUser").status_code == 403


def test_compose_banned(
    client: TestClient, banned: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.compose_target.side_effect = Banned

    response = client.get("/messages/to/SomeOne")

    assert response.status_code == 403
    assert '<h1 class="heading-main">Account banned</h1>' in response.text


@pytest.mark.parametrize("headers", [{}, {"HX-Request": "true"}])
def test_start_banned(
    client: TestClient, banned: Viewer, conversation_service: MagicMock, headers: dict[str, str]
) -> None:
    conversation_service.start.side_effect = Banned

    response = client.post(
        "/messages/to/SomeOne", data={"subject": "Hi", "text": "hi"}, headers=headers
    )

    assert response.status_code == 403
    assert '<h1 class="heading-main">Account banned</h1>' in response.text


def test_start_success(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.start.return_value = _conversation()
    form = {"subject": "About the rewatch", "text": "Want to?"}

    response = client.post("/messages/to/SomeOne", data=form)

    assert response.status_code == 303
    assert response.headers["location"] == "/messages/cv2abc34"
    conversation_service.start.assert_awaited_once_with(
        actor=logged_in,
        username="SomeOne",
        subject="About the rewatch",
        text="Want to?",
        origin=ORIGIN,
    )


def test_start_success_htmx(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.start.return_value = _conversation()

    response = client.post("/messages/to/SomeOne", data={"subject": "s", "text": "t"}, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/messages/cv2abc34"


@pytest.mark.parametrize("htmx", [False, True])
def test_start_invalid(
    client: TestClient,
    logged_in: Viewer,
    conversation_service: MagicMock,
    preview_service: MagicMock,
    htmx: bool,
) -> None:
    conversation_service.start.side_effect = ConversationInvalid(
        OTHER,
        {"subject": "", "text": "kept text"},
        {"subject": "Subjects can't be blank.", "text": "Too long."},
    )
    preview_service.form_preview.return_value = "<p>kept preview</p>"

    response = client.post(
        "/messages/to/someone",
        data={"subject": "  ", "text": "kept text"},
        headers=HTMX if htmx else {},
    )

    assert response.status_code == 422
    preview_service.form_preview.assert_awaited_once_with("kept text")
    text = response.text
    assert "Subjects can&#39;t be blank." in text
    assert "Too long." in text
    assert ">kept text</textarea>" in text
    assert "<p>kept preview</p>" in text
    assert 'action="/messages/to/SomeOne"' in text
    assert ("<html" in text) is not htmx


@pytest.mark.parametrize("htmx", [False, True])
def test_start_rate_limited(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock, htmx: bool
) -> None:
    conversation_service.start.side_effect = RateLimited(timedelta(minutes=30))

    response = client.post(
        "/messages/to/SomeOne",
        data={"subject": "A subject", "text": "kept text"},
        headers=HTMX if htmx else {},
    )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "1800"
    text = response.text
    assert "Too many attempts. Try again in 30 minutes." in text
    assert 'value="A subject"' in text
    assert ">kept text</textarea>" in text
    assert ("<html" in text) is not htmx


def test_conversation_page(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.conversation.return_value = _view(logged_in)

    response = client.get("/messages/CV2ABC34")

    assert response.status_code == 200
    conversation_service.conversation.assert_awaited_once_with(logged_in, "CV2ABC34")
    text = response.text
    assert '<h1 class="heading-main">About the rewatch</h1>' in text
    assert 'With <a class="message-author" href="/user/SomeOne">SomeOne</a>' in text
    first = text.index('<article id="message-ms1abcde" class="message">')
    second = text.index('<article id="message-ms2abcde" class="message">')
    assert first < second
    assert '<div class="message-text" hx-ignore><p>text of ms1abcde</p>' in text
    assert 'action="/messages/cv2abc34/reply#reply-form"' in text


def test_conversation_page_deleted_message(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    view = ConversationView(
        _conversation(),
        OTHER,
        [_message_view("ms1abcde", logged_in, deleted=True, text_html=None)],
        True,
    )
    conversation_service.conversation.return_value = view

    text = client.get("/messages/cv2abc34").text

    assert '<div class="message-text message-deleted">[deleted]</div>' in text
    assert '<a class="message-author" href="/user/MyUser">MyUser</a>' in text
    assert 'datetime="2026-11-20T12:00:00+00:00"' in text
    assert "text of ms1abcde" not in text
    assert "Delete this message" not in text


def test_conversation_page_delete_control_own_only(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.conversation.return_value = _view(logged_in)

    text = client.get("/messages/cv2abc34").text

    assert text.count('<details class="delete-control">') == 1
    assert 'action="/messages/cv2abc34/ms1abcde/delete"' in text
    assert "/messages/cv2abc34/ms2abcde/delete" not in text
    assert "This can't be undone." in text
    assert '<button class="btn btn-danger" type="submit">Delete this message</button>' in text


def test_delete_message(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    response = client.post("/messages/CV2ABC34/MS1ABCDE/delete")

    assert response.status_code == 303
    assert response.headers["location"] == "/messages/cv2abc34"
    conversation_service.delete_message.assert_awaited_once_with(
        actor=logged_in, slug="CV2ABC34", message_slug="MS1ABCDE"
    )


@pytest.mark.parametrize(
    ("error", "status_code"),
    [
        (ConversationNotFound("cv2abc34"), 404),
        (MessageNotFound("ms1abcde"), 404),
        (NotAllowed("not the author"), 403),
    ],
)
def test_delete_message_refused(
    client: TestClient,
    logged_in: Viewer,
    conversation_service: MagicMock,
    error: Exception,
    status_code: int,
) -> None:
    conversation_service.delete_message.side_effect = error

    response = client.post("/messages/cv2abc34/ms1abcde/delete")

    assert response.status_code == status_code


def test_conversation_page_no_reply_form(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    deleted = User(id=3, username=None, deleted_at=AT)
    view = ConversationView(
        _conversation(), deleted, [_message_view("ms2abcde", deleted)], can_reply=False
    )
    conversation_service.conversation.return_value = view

    text = client.get("/messages/cv2abc34").text

    assert 'With <span class="message-author">[deleted]</span>' in text
    assert "reply-form" not in text


def test_conversation_page_header_count_after_read(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.conversation.return_value = _view(logged_in)
    # current_viewer's count, then the page's after marking read
    conversation_service.unread_count.side_effect = [3, 2]

    text = client.get("/messages/cv2abc34").text

    assert conversation_service.mock_calls[-2:] == [
        call.conversation(logged_in, "cv2abc34"),
        call.unread_count(logged_in),
    ]
    assert '<span class="unread-count">2</span>' in text


def test_conversation_not_found(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.conversation.side_effect = ConversationNotFound("cv2abc34")

    response = client.get("/messages/cv2abc34")

    assert response.status_code == 404
    assert "About the rewatch" not in response.text


def test_reply_not_found(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.reply.side_effect = ConversationNotFound("cv2abc34")

    assert client.post("/messages/cv2abc34/reply", data={"text": "hi"}).status_code == 404


def test_reply_not_allowed(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.reply.side_effect = NotAllowed("other deleted")

    assert client.post("/messages/cv2abc34/reply", data={"text": "hi"}).status_code == 403


@pytest.mark.parametrize("headers", [{}, {"HX-Request": "true"}])
def test_reply_banned(
    client: TestClient, banned: Viewer, conversation_service: MagicMock, headers: dict[str, str]
) -> None:
    conversation_service.reply.side_effect = Banned

    response = client.post("/messages/cv2abc34/reply", data={"text": "hi"}, headers=headers)

    assert response.status_code == 403
    assert '<h1 class="heading-main">Account banned</h1>' in response.text


def test_reply_success(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.reply.return_value = Message(id=9, slug="ms3abcde")

    response = client.post("/messages/CV2ABC34/reply", data={"text": "Sure."})

    assert response.status_code == 303
    assert response.headers["location"] == "/messages/cv2abc34#message-ms3abcde"
    conversation_service.reply.assert_awaited_once_with(
        actor=logged_in, slug="CV2ABC34", text="Sure."
    )


def test_reply_success_htmx(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.reply.return_value = Message(id=9, slug="ms3abcde")

    response = client.post("/messages/cv2abc34/reply", data={"text": "Sure."}, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/messages/cv2abc34"


def test_reply_invalid_htmx(
    client: TestClient,
    logged_in: Viewer,
    conversation_service: MagicMock,
    preview_service: MagicMock,
) -> None:
    conversation_service.reply.side_effect = MessageInvalid(
        {"text": ""}, {"text": "Messages can't be blank."}
    )

    response = client.post("/messages/CV2ABC34/reply", data={"text": "  "}, headers=HTMX)

    assert response.status_code == 422
    preview_service.form_preview.assert_awaited_once_with("")
    text = response.text
    assert "<html" not in text
    assert 'action="/messages/cv2abc34/reply#reply-form"' in text
    assert "Messages can&#39;t be blank." in text
    conversation_service.conversation.assert_not_called()


def test_reply_invalid_full_page(
    client: TestClient,
    logged_in: Viewer,
    conversation_service: MagicMock,
    preview_service: MagicMock,
) -> None:
    conversation_service.reply.side_effect = MessageInvalid(
        {"text": "x" * 3}, {"text": "Too long."}
    )
    conversation_service.conversation.return_value = _view(logged_in)
    preview_service.form_preview.return_value = "<p>xxx</p>"

    response = client.post("/messages/cv2abc34/reply", data={"text": "xxx"})

    assert response.status_code == 422
    conversation_service.conversation.assert_awaited_once_with(logged_in, "cv2abc34")
    text = response.text
    assert '<h1 class="heading-main">About the rewatch</h1>' in text
    assert "Too long." in text
    assert ">xxx</textarea>" in text
    assert "<p>xxx</p>" in text


def test_conversation_page_header_button_no_badge_after_read(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.conversation.return_value = _view(logged_in)
    conversation_service.unread_count.side_effect = [3, 0]

    text = client.get("/messages/cv2abc34").text

    assert 'popovertarget="sidebar">Sidebar</button>' in text


def test_header_messages_link(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.inbox.return_value = ConversationPage([], None)

    text = client.get("/messages").text

    assert '<a class="logged-in-user-messages" href="/messages">Messages</a>' in text
    assert "unread-count" not in text


def test_header_unread_count(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.unread_count.return_value = 2
    conversation_service.inbox.return_value = ConversationPage([], None)

    text = client.get("/messages").text

    assert '<span class="unread-count">2</span>' in text


def test_header_logged_out_no_messages_link(client: TestClient) -> None:
    assert "logged-in-user-messages" not in client.get("/").text


def test_compose_team_page(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    response = client.get("/messages/mods")

    assert response.status_code == 200
    text = response.text
    assert '<h1 class="heading-main">Message the moderators</h1>' in text
    assert 'action="/messages/mods"' in text
    assert 'name="subject"' in text
    assert 'name="text"' in text
    conversation_service.compose_target.assert_not_called()


def test_start_team_success(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.start_with_team.return_value = _conversation(team_state=TeamState.NEW)

    response = client.post("/messages/mods", data={"subject": "Help", "text": "A question"})

    assert response.status_code == 303
    assert response.headers["location"] == "/messages/cv2abc34"
    conversation_service.start_with_team.assert_awaited_once_with(
        actor=logged_in, subject="Help", text="A question", origin=ORIGIN
    )


def test_start_team_success_htmx(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.start_with_team.return_value = _conversation(team_state=TeamState.NEW)

    response = client.post("/messages/mods", data={"subject": "s", "text": "t"}, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/messages/cv2abc34"


@pytest.mark.parametrize("htmx", [False, True])
def test_start_team_invalid(
    client: TestClient,
    logged_in: Viewer,
    conversation_service: MagicMock,
    preview_service: MagicMock,
    htmx: bool,
) -> None:
    conversation_service.start_with_team.side_effect = ConversationInvalid(
        None,
        {"subject": "", "text": "kept text"},
        {"subject": "Subjects can't be blank.", "text": "Too long."},
    )
    preview_service.form_preview.return_value = "<p>kept preview</p>"

    response = client.post(
        "/messages/mods",
        data={"subject": "  ", "text": "kept text"},
        headers=HTMX if htmx else {},
    )

    assert response.status_code == 422
    preview_service.form_preview.assert_awaited_once_with("kept text")
    text = response.text
    assert "Subjects can&#39;t be blank." in text
    assert "Too long." in text
    assert ">kept text</textarea>" in text
    assert "<p>kept preview</p>" in text
    assert 'action="/messages/mods"' in text
    assert ("Message the moderators</h1>" in text) is not htmx
    assert ("<html" in text) is not htmx


@pytest.mark.parametrize("htmx", [False, True])
def test_start_team_rate_limited(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock, htmx: bool
) -> None:
    conversation_service.start_with_team.side_effect = RateLimited(timedelta(minutes=30))

    response = client.post(
        "/messages/mods",
        data={"subject": "A subject", "text": "kept text"},
        headers=HTMX if htmx else {},
    )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "1800"
    text = response.text
    assert "Too many attempts. Try again in 30 minutes." in text
    assert 'value="A subject"' in text
    assert ">kept text</textarea>" in text
    assert 'action="/messages/mods"' in text
    assert ("<html" in text) is not htmx


def test_sidebar_modmail_link(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.inbox.return_value = ConversationPage([], None)

    text = client.get("/messages").text

    assert '<a class="sidebar-modmail" href="/messages/mods">Message the moderators</a>' in text


def test_sidebar_modmail_link_logged_out(client: TestClient) -> None:
    assert "sidebar-modmail" not in client.get("/").text


def test_list_team_row(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.inbox.return_value = ConversationPage(
        [ConversationRow(_conversation(team_state=TeamState.IN_PROGRESS), None, False)], None
    )

    text = client.get("/messages").text

    assert (
        '<span class="message-author">Moderation team</span> '
        '<span class="official-label">Moderator</span>'
    ) in text
    assert '<a class="message-author"' not in text


def _team_view(viewer: Viewer) -> ConversationView:
    return ConversationView(
        _conversation(team_state=TeamState.IN_PROGRESS),
        None,
        [
            _message_view("ms1abcde", viewer),
            _message_view("ms2abcde", None, team_label="Moderation team"),
            _message_view("ms3abcde", None, team_label="Moderation team (SomeOne)"),
        ],
        can_reply=True,
        team=True,
    )


def test_conversation_page_team(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.conversation.return_value = _team_view(logged_in)

    text = client.get("/messages/cv2abc34").text

    label = '<span class="official-label">Moderator</span>'
    assert f'With <span class="message-author">Moderation team</span> {label}' in text
    assert '<article id="message-ms1abcde" class="message">' in text
    start = text.index(
        '<article id="message-ms2abcde" class="message official official-moderator">'
    )
    article = text[start : text.index("</article>", start)]
    assert f'<span class="message-author">Moderation team</span> {label}' in article
    assert "/user/" not in article
    assert (f'<span class="message-author">Moderation team (SomeOne)</span> {label}') in text
    assert text.count('class="message official official-moderator">') == 2
    assert 'action="/messages/cv2abc34/reply#reply-form"' in text


def test_conversation_page_team_no_delete_control(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.conversation.return_value = _team_view(logged_in)

    text = client.get("/messages/cv2abc34").text

    assert "delete-control" not in text
    assert "/delete" not in text


def test_reply_kind_not_read(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.reply.return_value = Message(id=9, slug="ms3abcde")

    response = client.post(
        "/messages/cv2abc34/reply", data={"text": "Sure.", "kind": "private_note"}
    )

    assert response.status_code == 303
    conversation_service.reply.assert_awaited_once_with(
        actor=logged_in, slug="cv2abc34", text="Sure."
    )


def _appeal_target(*, comment: bool = False, existing: str | None = None) -> AppealTarget:
    post = Post(id=30, slug="pst12", user_id=7, title="Title", removed_at=AT)
    post.group = Group(id=1, path="anime")
    item = None
    if comment:
        item = Comment(id=40, slug="cmt123", post_id=30, user_id=7, text="x", removed_at=AT)
    return AppealTarget(post, item, existing)


def test_compose_appeal_page(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.appeal_target.return_value = _appeal_target()

    response = client.get("/messages/appeal/PST12")

    assert response.status_code == 200
    conversation_service.appeal_target.assert_awaited_once_with(logged_in, "PST12", None)
    text = response.text
    assert '<h1 class="heading-main">Appeal</h1>' in text
    assert '<p class="appeal-item">About <a href="/~anime/pst12">the removed post</a></p>' in text
    assert '<p class="compose-subject">Subject: Appeal: removed post</p>' in text
    assert 'name="subject"' not in text
    assert 'name="text"' in text
    assert 'action="/messages/appeal/pst12"' in text


def test_compose_appeal_page_comment(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.appeal_target.return_value = _appeal_target(comment=True)

    text = client.get("/messages/appeal/pst12/CMT123").text

    conversation_service.appeal_target.assert_awaited_once_with(logged_in, "pst12", "CMT123")
    assert (
        '<p class="appeal-item">About <a href="/~anime/pst12#comment-cmt123">'
        "the removed comment</a></p>"
    ) in text
    assert '<p class="compose-subject">Subject: Appeal: removed comment</p>' in text
    assert 'action="/messages/appeal/pst12/cmt123"' in text


def test_compose_appeal_page_admin_deleted(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    target = _appeal_target()
    target.post.deleted_at = AT
    target.post.admin_deleted = True
    conversation_service.appeal_target.return_value = target

    text = client.get("/messages/appeal/pst12").text

    assert '<p class="appeal-item">About <a href="/~anime/pst12">the deleted post</a></p>' in text
    assert '<p class="compose-subject">Subject: Appeal: deleted post</p>' in text

    target = _appeal_target(comment=True)
    assert target.comment is not None
    target.comment.deleted_at = AT
    target.comment.admin_deleted = True
    conversation_service.appeal_target.return_value = target

    text = client.get("/messages/appeal/pst12/cmt123").text

    assert "the deleted comment</a></p>" in text
    assert '<p class="compose-subject">Subject: Appeal: deleted comment</p>' in text


@pytest.mark.parametrize("path", ["/messages/appeal/pst12", "/messages/appeal/pst12/cmt123"])
def test_compose_appeal_existing_redirects(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock, path: str
) -> None:
    conversation_service.appeal_target.return_value = _appeal_target(existing="cv2abc34")

    response = client.get(path)

    assert response.status_code == 303
    assert response.headers["location"] == "/messages/cv2abc34"


@pytest.mark.parametrize(
    ("error", "status"),
    [(PostNotFound("pst12"), 404), (CommentNotFound("cmt123"), 404), (NotAllowed("x"), 403)],
)
@pytest.mark.parametrize("method", ["get", "post"])
def test_appeal_refused(
    client: TestClient,
    logged_in: Viewer,
    conversation_service: MagicMock,
    error: Exception,
    status: int,
    method: str,
) -> None:
    conversation_service.appeal_target.side_effect = error
    conversation_service.appeal.side_effect = error

    response = client.request(method, "/messages/appeal/pst12/cmt123", data={"text": "x"})

    assert response.status_code == status


def test_start_appeal_success(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.appeal.return_value = "cv2abc34"

    response = client.post("/messages/appeal/pst12/cmt123", data={"text": "Please"})

    assert response.status_code == 303
    assert response.headers["location"] == "/messages/cv2abc34"
    conversation_service.appeal.assert_awaited_once_with(
        actor=logged_in, post_slug="pst12", comment_slug="cmt123", text="Please", origin=ORIGIN
    )


def test_start_appeal_post_success_htmx(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.appeal.return_value = "cv2abc34"

    response = client.post("/messages/appeal/pst12", data={"text": "Please"}, headers=HTMX)

    assert response.status_code == 204
    assert response.headers["hx-redirect"] == "/messages/cv2abc34"
    conversation_service.appeal.assert_awaited_once_with(
        actor=logged_in, post_slug="pst12", comment_slug=None, text="Please", origin=ORIGIN
    )


@pytest.mark.parametrize("htmx", [False, True])
def test_start_appeal_invalid(
    client: TestClient,
    logged_in: Viewer,
    conversation_service: MagicMock,
    preview_service: MagicMock,
    htmx: bool,
) -> None:
    conversation_service.appeal.side_effect = ConversationInvalid(
        None, {"text": ""}, {"text": "Messages can't be blank."}
    )
    conversation_service.appeal_target.return_value = _appeal_target()
    preview_service.form_preview.return_value = ""

    response = client.post(
        "/messages/appeal/pst12", data={"text": " "}, headers=HTMX if htmx else {}
    )

    assert response.status_code == 422
    conversation_service.appeal_target.assert_awaited_once_with(logged_in, "pst12", None)
    preview_service.form_preview.assert_awaited_once_with("")
    text = response.text
    assert "Messages can&#39;t be blank." in text
    assert "Subject: Appeal: removed post" in text
    assert 'action="/messages/appeal/pst12"' in text
    assert ("<html" in text) is not htmx


@pytest.mark.parametrize("htmx", [False, True])
def test_start_appeal_exists(
    client: TestClient,
    logged_in: Viewer,
    conversation_service: MagicMock,
    preview_service: MagicMock,
    htmx: bool,
) -> None:
    conversation_service.appeal.side_effect = AppealExists("cv2abc34")
    conversation_service.appeal_target.return_value = _appeal_target(existing="cv2abc34")
    preview_service.form_preview.return_value = "<p>preview</p>"

    response = client.post(
        "/messages/appeal/pst12", data={"text": "kept <text>"}, headers=HTMX if htmx else {}
    )

    assert response.status_code == 422
    preview_service.form_preview.assert_awaited_once_with("kept <text>")
    text = response.text
    assert (
        '<p class="form-error" role="alert">This item already has an appeal conversation,'
        " so your text wasn't sent."
        ' <a href="/messages/cv2abc34">Reply there</a> with it.</p>'
    ) in text
    assert ">kept &lt;text&gt;</textarea>" in text
    assert "<p>preview</p>" in text
    assert 'action="/messages/appeal/pst12"' in text
    assert ("<html" in text) is not htmx


def test_start_appeal_invalid_no_exists_error(
    client: TestClient,
    logged_in: Viewer,
    conversation_service: MagicMock,
    preview_service: MagicMock,
) -> None:
    conversation_service.appeal.side_effect = ConversationInvalid(
        None, {"text": ""}, {"text": "Messages can't be blank."}
    )
    conversation_service.appeal_target.return_value = _appeal_target()
    preview_service.form_preview.return_value = ""

    assert "already has an appeal" not in client.post("/messages/appeal/pst12").text


@pytest.mark.parametrize("htmx", [False, True])
def test_start_appeal_rate_limited(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock, htmx: bool
) -> None:
    conversation_service.appeal.side_effect = RateLimited(timedelta(minutes=30))
    conversation_service.appeal_target.return_value = _appeal_target(comment=True)

    response = client.post(
        "/messages/appeal/pst12/cmt123", data={"text": "kept text"}, headers=HTMX if htmx else {}
    )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "1800"
    text = response.text
    assert "Too many attempts. Try again in 30 minutes." in text
    assert ">kept text</textarea>" in text
    assert 'action="/messages/appeal/pst12/cmt123"' in text
    assert ("<html" in text) is not htmx


def test_conversation_page_appeal_about_link(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    view = _team_view(logged_in)
    conversation_service.conversation.return_value = ConversationView(
        _conversation(team_state=TeamState.NEW, comment_id=40),
        None,
        view.messages,
        can_reply=True,
        team=True,
        item_url="/~anime/pst12#comment-cmt123",
    )

    text = client.get("/messages/cv2abc34").text

    assert (
        '<p class="conversation-about">About: <a href="/~anime/pst12#comment-cmt123">'
        "this comment</a></p>"
    ) in text


def test_conversation_page_appeal_about_deleted(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    view = _team_view(logged_in)
    conversation_service.conversation.return_value = ConversationView(
        _conversation(team_state=TeamState.NEW, post_id=30),
        None,
        view.messages,
        can_reply=True,
        team=True,
        item_deleted=True,
    )

    text = client.get("/messages/cv2abc34").text

    assert '<p class="conversation-about">About: a deleted post</p>' in text


def test_conversation_page_no_about_line(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.conversation.return_value = _team_view(logged_in)

    assert "conversation-about" not in client.get("/messages/cv2abc34").text


def test_compose_team_page_has_subject_field(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    text = client.get("/messages/mods").text

    assert "compose-subject" not in text


def _header(html: str) -> str:
    start = html.index('<header id="site-header">')
    return html[start : html.index("</header>", start)]


def test_compose_page_header_context(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.compose_target.return_value = OTHER

    header = _header(client.get("/messages/to/someone").text)

    assert '<a href="/user/SomeOne">SomeOne</a>' in header


def test_conversation_page_header_context(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.conversation.return_value = _view(logged_in)

    header = _header(client.get("/messages/CV2ABC34").text)

    assert '<a href="/messages">Messages</a>' in header


def test_compose_appeal_page_header_context(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    conversation_service.appeal_target.return_value = _appeal_target()

    header = _header(client.get("/messages/appeal/PST12").text)

    assert '<a href="/messages">Messages</a>' in header


def test_compose_team_page_header_context(
    client: TestClient, logged_in: Viewer, conversation_service: MagicMock
) -> None:
    header = _header(client.get("/messages/mods").text)

    assert '<a href="/messages">Messages</a>' in header
