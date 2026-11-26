from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import ANY, MagicMock, call, create_autospec

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.config import Settings
from endless_moe.data.conversations import ConversationNotFound, ConversationRow, MessageNotFound
from endless_moe.data.rate_limits import RateLimited, rate_limit_key
from endless_moe.data.users import UserNotFound
from endless_moe.errors import Banned, NotAllowed
from endless_moe.models import Ban, Conversation, ConversationParticipant, Message, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.conversation import TeamKind, TeamState
from endless_moe.services import conversations as conversation_service_module
from endless_moe.services.conversations import (
    CONVERSATIONS_PER_PAGE,
    ConversationInvalid,
    ConversationPage,
    ConversationService,
    MessageInvalid,
    MessageView,
)

USER = User(id=7, username="MyUser")
OTHER = User(id=8, username="Other")
DELETED = User(id=9, username=None, deleted_at=datetime(2026, 11, 1, tzinfo=UTC))
ORIGIN = Origin(ip="203.0.113.5", user_agent="Browser")
LIMIT_KEY = rate_limit_key("conversation", "7")
AT = datetime(2026, 11, 20, 12, tzinfo=UTC)


def _banned() -> User:
    user = User(id=USER.id, username=USER.username)
    set_committed_value(user, "open_ban", Ban(expires_at=None))
    return user


_PATCHED = (
    "get_user_by_username",
    "attempt_count",
    "count_attempt",
    "retry_after",
    "create_conversation",
    "create_message",
    "create_team_conversation",
    "get_conversation",
    "list_messages",
    "lock_message",
    "list_conversations",
    "count_unread_conversations",
    "list_group_paths",
    "render_markdown",
    "record_audit_event",
)


@dataclass
class Calls:
    """The functions `ConversationService` calls, each replaced by an autospecced mock."""

    get_user_by_username: MagicMock
    attempt_count: MagicMock
    count_attempt: MagicMock
    retry_after: MagicMock
    create_conversation: MagicMock
    create_message: MagicMock
    create_team_conversation: MagicMock
    get_conversation: MagicMock
    list_messages: MagicMock
    lock_message: MagicMock
    list_conversations: MagicMock
    count_unread_conversations: MagicMock
    list_group_paths: MagicMock
    render_markdown: MagicMock
    record_audit_event: MagicMock


def _conversation(team_state: TeamState | None = None) -> Conversation:
    return Conversation(id=3, slug="convslug", subject="Hello", team_state=team_state)


def _participant() -> ConversationParticipant:
    return ConversationParticipant(id=4, conversation_id=3, user_id=USER.id)


def _message(slug: str = "msgslug1", author: User = USER, **values: object) -> Message:
    message = Message(
        id=5, slug=slug, conversation_id=3, author_id=author.id, text="hi", created_at=AT, **values
    )
    set_committed_value(message, "author", author)
    return message


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {name: create_autospec(getattr(conversation_service_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(conversation_service_module, name, mock)
    calls = Calls(**mocks)
    calls.get_user_by_username.return_value = OTHER
    calls.attempt_count.return_value = 0
    calls.count_attempt.return_value = 1
    calls.retry_after.return_value = timedelta(minutes=20)
    calls.create_conversation.return_value = _conversation()
    calls.create_message.return_value = _message()
    calls.create_team_conversation.return_value = _conversation(TeamState.NEW)
    calls.get_conversation.return_value = (_conversation(), _participant(), OTHER)
    calls.list_messages.return_value = []
    calls.lock_message.return_value = _message()
    calls.list_conversations.return_value = ([], None)
    calls.count_unread_conversations.return_value = 0
    calls.list_group_paths.return_value = {"anime"}
    calls.render_markdown.return_value = "<p>html</p>"
    calls.record_audit_event.return_value = None
    return calls


@pytest.fixture
def redis() -> MagicMock:
    # only passed through to the mocked rate limit functions
    return MagicMock(spec=Redis)


@pytest.fixture
def settings() -> Settings:
    return Settings(database_url="", redis_url="")


@pytest.fixture
def service(session: MagicMock, redis: MagicMock, settings: Settings) -> ConversationService:
    return ConversationService(cast(AsyncSession, session), cast(Redis, redis), settings)


async def _start(
    service: ConversationService,
    *,
    username: str = "Other",
    subject: str = "Hello",
    text: str = "hi",
) -> Conversation:
    return await service.start(
        user=USER, username=username, subject=subject, text=text, origin=ORIGIN
    )


def test_may_send(service: ConversationService) -> None:
    assert service.may_send(USER, OTHER)
    assert not service.may_send(USER, USER)
    assert not service.may_send(USER, DELETED)


def test_may_send_banned_sender(service: ConversationService) -> None:
    assert not service.may_send(_banned(), OTHER)


async def test_start(
    service: ConversationService, session: MagicMock, redis: MagicMock, calls: Calls
) -> None:
    order = MagicMock()
    for name in (
        "get_user_by_username",
        "attempt_count",
        "create_conversation",
        "create_message",
        "record_audit_event",
    ):
        order.attach_mock(getattr(calls, name), name)
    order.attach_mock(session.commit, "commit")
    order.attach_mock(calls.count_attempt, "count_attempt")

    conversation = await _start(service, subject="  Hello  ", text="one\r\ntwo\r\n")

    assert conversation is calls.create_conversation.return_value
    assert order.mock_calls == [
        call.get_user_by_username(session, "Other"),
        call.attempt_count(redis, LIMIT_KEY),
        call.create_conversation(session, creator=USER, recipient=OTHER, subject="Hello", at=ANY),
        call.create_message(
            session, conversation=conversation, author=USER, text="one\ntwo", at=ANY
        ),
        call.record_audit_event(
            session,
            action=AuditAction.CONVERSATION_STARTED,
            origin=ORIGIN,
            actor_id=USER.id,
            target_user_id=OTHER.id,
            details={"conversation_id": 3},
        ),
        call.commit(),
        call.count_attempt(redis, LIMIT_KEY),
    ]
    at = calls.create_conversation.call_args.kwargs["at"]
    assert at.tzinfo is not None
    assert calls.create_message.call_args.kwargs["at"] == at


async def test_start_renders_html(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    await _start(service, text="one")

    calls.list_group_paths.assert_awaited_once_with(session)
    calls.render_markdown.assert_called_once_with("one", "message-msgslug1", {"anime"})
    assert calls.create_message.return_value.text_html == "<p>html</p>"


async def test_start_invalid(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ConversationInvalid) as info:
        await _start(service, subject="   ", text=" \r\n ")

    assert info.value.recipient is OTHER
    assert info.value.values == {"subject": "", "text": ""}
    assert info.value.errors == {
        "subject": "Subjects can't be blank.",
        "text": "Messages can't be blank.",
    }
    calls.create_conversation.assert_not_called()
    calls.create_message.assert_not_called()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_called()


async def test_start_invalid_keeps_other_field(service: ConversationService, calls: Calls) -> None:
    with pytest.raises(ConversationInvalid) as info:
        await _start(service, subject="a" * 201, text="body\r\n")

    assert info.value.values == {"subject": "a" * 201, "text": "body"}
    assert info.value.errors == {"subject": "Subjects may not exceed 200 characters."}


async def test_start_invalid_text(service: ConversationService, calls: Calls) -> None:
    with pytest.raises(ConversationInvalid) as info:
        await _start(service, text="a\x00b")

    assert info.value.values == {"subject": "Hello", "text": "a\x00b"}
    assert info.value.errors == {
        "text": "Text can't contain control characters other than tabs and line breaks."
    }


async def test_start_invalid_not_counted(service: ConversationService, calls: Calls) -> None:
    with pytest.raises(ConversationInvalid):
        await _start(service, subject="")

    calls.count_attempt.assert_not_called()


async def test_start_rate_limited(
    service: ConversationService, settings: Settings, redis: MagicMock, calls: Calls
) -> None:
    calls.attempt_count.return_value = settings.conversation_user_limit

    with pytest.raises(RateLimited) as info:
        await _start(service, subject="")

    assert info.value.retry_after == timedelta(minutes=20)
    calls.retry_after.assert_awaited_once_with(redis, LIMIT_KEY)
    calls.create_conversation.assert_not_called()
    calls.count_attempt.assert_not_called()


async def test_start_self(service: ConversationService, calls: Calls) -> None:
    calls.get_user_by_username.return_value = USER

    with pytest.raises(NotAllowed):
        await _start(service, username="MyUser")

    calls.attempt_count.assert_not_called()


async def test_start_unknown(service: ConversationService, calls: Calls) -> None:
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await _start(service, username="nobody")

    calls.attempt_count.assert_not_called()


async def test_compose_target_banned(service: ConversationService, calls: Calls) -> None:
    with pytest.raises(Banned):
        await service.compose_target(_banned(), "other")

    calls.get_user_by_username.assert_not_awaited()


async def test_start_banned(service: ConversationService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(Banned):
        await service.start(
            user=_banned(), username="Other", subject="Hello", text="hi", origin=ORIGIN
        )

    calls.get_user_by_username.assert_not_awaited()
    calls.attempt_count.assert_not_called()
    calls.create_conversation.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_compose_target(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    assert await service.compose_target(USER, "other") is OTHER
    calls.get_user_by_username.assert_awaited_once_with(session, "other")


async def test_reply(service: ConversationService, session: MagicMock, calls: Calls) -> None:
    conversation, participant, _ = calls.get_conversation.return_value
    calls.get_conversation.return_value = (conversation, participant, OTHER)

    message = await service.reply(user=USER, slug="ConvSlug", text="one\r\n")

    assert message is calls.create_message.return_value
    calls.get_conversation.assert_awaited_once_with(
        session, slug="ConvSlug", user_id=USER.id, lock=True
    )
    calls.create_message.assert_awaited_once_with(
        session, conversation=conversation, author=USER, text="one", at=ANY
    )
    calls.render_markdown.assert_called_once_with("one", "message-msgslug1", {"anime"})
    assert message.text_html == "<p>html</p>"
    session.commit.assert_awaited_once_with()
    calls.record_audit_event.assert_not_called()
    calls.attempt_count.assert_not_called()
    calls.count_attempt.assert_not_called()


async def test_reply_not_participant(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_conversation.return_value = None

    with pytest.raises(ConversationNotFound):
        await service.reply(user=USER, slug="convslug", text="hi")

    calls.create_message.assert_not_called()
    session.commit.assert_not_called()


async def test_reply_banned(service: ConversationService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(Banned):
        await service.reply(user=_banned(), slug="convslug", text="hi")

    calls.create_message.assert_not_called()
    session.commit.assert_not_called()


async def test_reply_other_deleted(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_conversation.return_value = (_conversation(), _participant(), DELETED)

    with pytest.raises(NotAllowed):
        await service.reply(user=USER, slug="convslug", text="hi")

    calls.create_message.assert_not_called()
    session.commit.assert_not_called()


async def test_reply_blank(service: ConversationService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(MessageInvalid) as info:
        await service.reply(user=USER, slug="convslug", text="  \r\n")

    assert info.value.values == {"text": ""}
    assert info.value.errors == {"text": "Messages can't be blank."}
    calls.create_message.assert_not_called()
    session.commit.assert_not_called()


async def test_reply_invalid(service: ConversationService, calls: Calls) -> None:
    with pytest.raises(MessageInvalid) as info:
        await service.reply(user=USER, slug="convslug", text="a\x00b")

    assert info.value.values == {"text": "a\x00b"}
    assert info.value.errors == {
        "text": "Text can't contain control characters other than tabs and line breaks."
    }
    calls.create_message.assert_not_called()


async def test_delete_message(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    message = calls.lock_message.return_value

    await service.delete_message(user=USER, slug="ConvSlug", message_slug="MsgSlug1")

    calls.get_conversation.assert_awaited_once_with(session, slug="ConvSlug", user_id=USER.id)
    calls.lock_message.assert_awaited_once_with(session, conversation_id=3, slug="MsgSlug1")
    assert message.deleted_at is not None
    assert message.deleted_at.tzinfo is UTC
    session.commit.assert_awaited_once_with()
    calls.record_audit_event.assert_not_called()


async def test_delete_message_banned_allowed(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    message = calls.lock_message.return_value

    await service.delete_message(user=_banned(), slug="ConvSlug", message_slug="MsgSlug1")

    assert message.deleted_at is not None
    session.commit.assert_awaited_once_with()


async def test_delete_message_twice(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.lock_message.return_value = _message(deleted_at=AT)

    await service.delete_message(user=USER, slug="convslug", message_slug="msgslug1")

    assert calls.lock_message.return_value.deleted_at == AT
    session.commit.assert_not_called()


async def test_delete_message_not_author(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.lock_message.return_value = _message(author=OTHER)

    with pytest.raises(NotAllowed):
        await service.delete_message(user=USER, slug="convslug", message_slug="msgslug1")

    assert calls.lock_message.return_value.deleted_at is None
    session.commit.assert_not_called()


async def test_delete_message_other_conversation(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.lock_message.return_value = None

    with pytest.raises(MessageNotFound):
        await service.delete_message(user=USER, slug="convslug", message_slug="msgslug1")

    session.commit.assert_not_called()


async def test_delete_message_not_participant(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_conversation.return_value = None

    with pytest.raises(ConversationNotFound):
        await service.delete_message(user=USER, slug="convslug", message_slug="msgslug1")

    calls.lock_message.assert_not_called()
    session.commit.assert_not_called()


async def test_delete_message_keeps_last_activity(
    service: ConversationService, calls: Calls
) -> None:
    conversation = _conversation()
    conversation.last_activity_at = AT
    calls.get_conversation.return_value = (conversation, _participant(), OTHER)

    await service.delete_message(user=USER, slug="convslug", message_slug="msgslug1")

    assert conversation.last_activity_at == AT


async def test_conversation_marks_read(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    conversation, participant, _ = calls.get_conversation.return_value
    order = MagicMock()
    order.attach_mock(calls.list_messages, "list_messages")
    order.attach_mock(session.commit, "commit")

    view = await service.conversation(USER, "ConvSlug")

    calls.get_conversation.assert_awaited_once_with(session, slug="ConvSlug", user_id=USER.id)
    assert order.mock_calls == [call.list_messages(session, 3), call.commit()]
    assert participant.last_read_at is not None
    assert participant.last_read_at.tzinfo is not None
    assert view.conversation is conversation
    assert view.other is OTHER
    assert view.can_reply


async def test_conversation_views(service: ConversationService, calls: Calls) -> None:
    own = _message("msgslug1", USER, text_html="<p>mine</p>")
    theirs = _message("msgslug2", OTHER, text_html="<p>theirs</p>")
    deleted = _message("msgslug3", OTHER, text_html="<p>gone</p>", deleted_at=AT)
    calls.list_messages.return_value = [own, theirs, deleted]

    view = await service.conversation(USER, "convslug")

    assert view.messages == [
        MessageView("msgslug1", AT, USER, own=True, deleted=False, text_html="<p>mine</p>"),
        MessageView("msgslug2", AT, OTHER, own=False, deleted=False, text_html="<p>theirs</p>"),
        MessageView("msgslug3", AT, OTHER, own=False, deleted=True, text_html=None),
    ]
    # the row keeps its text until the purge; the view drops it
    assert deleted.text == "hi"


async def test_conversation_not_participant(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_conversation.return_value = None

    with pytest.raises(ConversationNotFound):
        await service.conversation(USER, "convslug")

    calls.list_messages.assert_not_called()
    session.commit.assert_not_called()


async def test_conversation_can_reply_false_when_other_deleted(
    service: ConversationService, calls: Calls
) -> None:
    calls.get_conversation.return_value = (_conversation(), _participant(), DELETED)

    view = await service.conversation(USER, "convslug")

    assert not view.can_reply
    assert view.other is DELETED


async def test_inbox_passthrough(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    row = ConversationRow(_conversation(), OTHER, unread=True)
    calls.list_conversations.return_value = ([row], "convslug")

    page = await service.inbox(USER, "after123")

    assert page == ConversationPage([row], "convslug")
    calls.list_conversations.assert_awaited_once_with(
        session, user_id=USER.id, limit=CONVERSATIONS_PER_PAGE, after="after123"
    )


async def test_unread_count_passthrough(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.count_unread_conversations.return_value = 2

    assert await service.unread_count(USER) == 2
    calls.count_unread_conversations.assert_awaited_once_with(session, USER.id)


async def _start_with_team(
    service: ConversationService, *, subject: str = "Hello", text: str = "hi"
) -> Conversation:
    return await service.start_with_team(user=USER, subject=subject, text=text, origin=ORIGIN)


async def test_start_with_team(
    service: ConversationService, session: MagicMock, redis: MagicMock, calls: Calls
) -> None:
    order = MagicMock()
    for name in (
        "attempt_count",
        "create_team_conversation",
        "create_message",
        "record_audit_event",
    ):
        order.attach_mock(getattr(calls, name), name)
    order.attach_mock(session.commit, "commit")
    order.attach_mock(calls.count_attempt, "count_attempt")

    conversation = await _start_with_team(service, subject="  Hello  ", text="one\r\ntwo\r\n")

    assert conversation is calls.create_team_conversation.return_value
    assert order.mock_calls == [
        call.attempt_count(redis, LIMIT_KEY),
        call.create_team_conversation(
            session, user=USER, creator=USER, subject="Hello", state=TeamState.NEW, at=ANY
        ),
        call.create_message(
            session, conversation=conversation, author=USER, text="one\ntwo", at=ANY
        ),
        call.record_audit_event(
            session,
            action=AuditAction.CONVERSATION_STARTED,
            origin=ORIGIN,
            actor_id=USER.id,
            details={"conversation_id": 3, "team": True},
        ),
        call.commit(),
        call.count_attempt(redis, LIMIT_KEY),
    ]
    assert (
        calls.create_message.call_args.kwargs["at"]
        == (calls.create_team_conversation.call_args.kwargs["at"])
    )
    calls.render_markdown.assert_called_once_with("one\ntwo", "message-msgslug1", {"anime"})
    assert calls.create_message.return_value.text_html == "<p>html</p>"
    calls.get_user_by_username.assert_not_called()


async def test_start_with_team_banned_allowed(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    user = _banned()

    conversation = await service.start_with_team(
        user=user, subject="Hello", text="hi", origin=ORIGIN
    )

    assert conversation is calls.create_team_conversation.return_value
    calls.create_team_conversation.assert_awaited_once_with(
        session, user=user, creator=user, subject="Hello", state=TeamState.NEW, at=ANY
    )
    session.commit.assert_awaited_once_with()


async def test_start_with_team_invalid(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ConversationInvalid) as info:
        await _start_with_team(service, subject="   ", text="body\r\n")

    assert info.value.recipient is None
    assert info.value.values == {"subject": "", "text": "body"}
    assert info.value.errors == {"subject": "Subjects can't be blank."}
    calls.create_team_conversation.assert_not_called()
    calls.create_message.assert_not_called()
    calls.count_attempt.assert_not_called()
    session.commit.assert_not_called()


async def test_start_with_team_rate_limited(
    service: ConversationService, settings: Settings, redis: MagicMock, calls: Calls
) -> None:
    calls.attempt_count.return_value = settings.conversation_user_limit

    with pytest.raises(RateLimited) as info:
        await _start_with_team(service, subject="")

    assert info.value.retry_after == timedelta(minutes=20)
    calls.retry_after.assert_awaited_once_with(redis, LIMIT_KEY)
    calls.create_team_conversation.assert_not_called()
    calls.count_attempt.assert_not_called()


def _team_found(
    team_state: TeamState = TeamState.IN_PROGRESS,
) -> tuple[Conversation, ConversationParticipant, None]:
    return (_conversation(team_state), _participant(), None)


async def test_reply_team_kind_is_none(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    found = _team_found()
    calls.get_conversation.return_value = found

    await service.reply(user=USER, slug="convslug", text="hi")

    calls.create_message.assert_awaited_once_with(
        session, conversation=found[0], author=USER, text="hi", at=ANY
    )
    session.commit.assert_awaited_once_with()


async def test_reply_team_conversation_banned_allowed(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    found = _team_found()
    calls.get_conversation.return_value = found
    user = _banned()

    await service.reply(user=user, slug="convslug", text="hi")

    calls.create_message.assert_awaited_once_with(
        session, conversation=found[0], author=user, text="hi", at=ANY
    )
    session.commit.assert_awaited_once_with()


async def test_reply_team_reopens_archived(service: ConversationService, calls: Calls) -> None:
    found = _team_found(TeamState.ARCHIVED)
    calls.get_conversation.return_value = found

    await service.reply(user=USER, slug="convslug", text="hi")

    assert found[0].team_state == TeamState.IN_PROGRESS


async def test_reply_team_keeps_new(service: ConversationService, calls: Calls) -> None:
    found = _team_found(TeamState.NEW)
    calls.get_conversation.return_value = found

    await service.reply(user=USER, slug="convslug", text="hi")

    assert found[0].team_state == TeamState.NEW


async def test_delete_message_team_conversation(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_conversation.return_value = _team_found()
    # the user's own message
    calls.lock_message.return_value = _message(author=USER)

    with pytest.raises(NotAllowed):
        await service.delete_message(user=USER, slug="convslug", message_slug="msgslug1")

    calls.lock_message.assert_not_called()
    session.commit.assert_not_called()


async def test_conversation_team(service: ConversationService, calls: Calls) -> None:
    found = _team_found()
    calls.get_conversation.return_value = found

    view = await service.conversation(USER, "convslug")

    assert view.conversation is found[0]
    assert view.other is None
    assert view.team
    assert view.can_reply
    assert found[1].last_read_at is not None


async def test_user_view_drops_private_notes(service: ConversationService, calls: Calls) -> None:
    calls.get_conversation.return_value = _team_found()
    own = _message("msgslug1", USER, text_html="<p>mine</p>")
    note = _message("msgslug2", OTHER, text_html="<p>note</p>", team_kind=TeamKind.PRIVATE_NOTE)
    calls.list_messages.return_value = [own, note]

    view = await service.conversation(USER, "convslug")

    assert view.messages == [
        MessageView("msgslug1", AT, USER, own=True, deleted=False, text_html="<p>mine</p>")
    ]


async def test_user_view_team_message_has_no_author(
    service: ConversationService, calls: Calls
) -> None:
    calls.get_conversation.return_value = _team_found()
    calls.list_messages.return_value = [
        _message("msgslug1", OTHER, text_html="<p>team</p>", team_kind=TeamKind.TEAM)
    ]

    view = await service.conversation(USER, "convslug")

    assert view.messages == [
        MessageView(
            "msgslug1",
            AT,
            None,
            own=False,
            deleted=False,
            text_html="<p>team</p>",
            team_label="Moderation team",
        )
    ]


async def test_user_view_team_message_by_same_account(
    service: ConversationService, calls: Calls
) -> None:
    calls.get_conversation.return_value = _team_found()
    # a holder's team reply on the thread they started as a user
    calls.list_messages.return_value = [_message("msgslug1", USER, team_kind=TeamKind.TEAM)]

    view = await service.conversation(USER, "convslug")

    assert view.messages[0].author is None
    assert not view.messages[0].own


async def test_user_view_named_team_message(service: ConversationService, calls: Calls) -> None:
    calls.get_conversation.return_value = _team_found()
    calls.list_messages.return_value = [
        _message("msgslug1", OTHER, text_html="<p>team</p>", team_kind=TeamKind.TEAM_NAMED)
    ]

    view = await service.conversation(USER, "convslug")

    assert view.messages == [
        MessageView(
            "msgslug1",
            AT,
            None,
            own=False,
            deleted=False,
            text_html="<p>team</p>",
            team_label="Moderation team (Other)",
        )
    ]


async def test_user_view_named_deleted_moderator(
    service: ConversationService, calls: Calls
) -> None:
    calls.get_conversation.return_value = _team_found()
    calls.list_messages.return_value = [
        _message("msgslug1", DELETED, team_kind=TeamKind.TEAM_NAMED)
    ]

    view = await service.conversation(USER, "convslug")

    assert view.messages[0].team_label == "Moderation team ([deleted])"
    assert view.messages[0].author is None


async def test_reply_locks_conversation(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_conversation.return_value = _team_found()

    await service.reply(user=USER, slug="convslug", text="hi")

    calls.get_conversation.assert_awaited_once_with(
        session, slug="convslug", user_id=USER.id, lock=True
    )
