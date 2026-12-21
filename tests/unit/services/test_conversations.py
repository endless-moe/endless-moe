from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import ANY, MagicMock, call, create_autospec

import pytest
from asyncpg.exceptions import UniqueViolationError  # type: ignore[import-untyped]
from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.config import Settings
from endless_moe.data.comments import CommentNotFound
from endless_moe.data.conversations import ConversationNotFound, ConversationRow, MessageNotFound
from endless_moe.data.posts import PostNotFound
from endless_moe.data.rate_limits import RateLimited, rate_limit_key
from endless_moe.data.users import UserNotFound
from endless_moe.errors import Banned, NotAllowed
from endless_moe.models import (
    Comment,
    Conversation,
    ConversationParticipant,
    Group,
    Message,
    Post,
    User,
)
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.conversation import TeamKind, TeamState
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer, ViewerBan
from endless_moe.services import conversations as conversation_service_module
from endless_moe.services.conversations import (
    APPEAL_SUBJECTS,
    CONVERSATIONS_PER_PAGE,
    AppealExists,
    AppealTarget,
    ConversationInvalid,
    ConversationPage,
    ConversationService,
    MessageInvalid,
    MessageView,
)

USER = User(id=7, username="MyUser")
VIEWER = Viewer(id=7, username="MyUser", is_admin=False, grants=frozenset(), ban=None)
OTHER = User(id=8, username="Other")
DELETED = User(id=9, username=None, deleted_at=datetime(2026, 11, 1, tzinfo=UTC))
ORIGIN = Origin(ip="203.0.113.5", user_agent="Browser")
LIMIT_KEY = rate_limit_key("conversation", "7")
AT = datetime(2026, 11, 20, 12, tzinfo=UTC)


def _banned() -> Viewer:
    user = Viewer(
        id=USER.id,
        username="MyUser",
        is_admin=False,
        grants=frozenset(),
        ban=ViewerBan(id=1, expires_at=None),
    )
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
    "get_post",
    "get_comment",
    "appeal_conversation_slug",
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
    get_post: MagicMock
    get_comment: MagicMock
    appeal_conversation_slug: MagicMock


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


def _post(**values: object) -> Post:
    post = Post(id=30, slug="pst12", user_id=USER.id, title="Title")
    set_committed_value(post, "group", Group(id=1, path="anime"))
    for name, value in values.items():
        setattr(post, name, value)
    return post


def _removed_post(**values: object) -> Post:
    return _post(removed_at=AT, **values)


def _removed_comment(**values: object) -> Comment:
    comment = Comment(id=40, slug="cmt123", post_id=30, user_id=USER.id, text="x", removed_at=AT)
    for name, value in values.items():
        setattr(comment, name, value)
    return comment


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
    calls.list_conversations.return_value = ([], None, None)
    calls.count_unread_conversations.return_value = 0
    calls.list_group_paths.return_value = {"anime"}
    calls.render_markdown.return_value = "<p>html</p>"
    calls.record_audit_event.return_value = None
    calls.get_post.return_value = _removed_post()
    calls.get_comment.return_value = _removed_comment()
    calls.appeal_conversation_slug.return_value = None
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
        actor=VIEWER, username=username, subject=subject, text=text, origin=ORIGIN
    )


def test_may_send(service: ConversationService) -> None:
    assert service.may_send(VIEWER, OTHER)
    assert not service.may_send(VIEWER, USER)
    assert not service.may_send(VIEWER, DELETED)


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
        call.create_conversation(session, creator_id=7, recipient=OTHER, subject="Hello", at=ANY),
        call.create_message(
            session, conversation=conversation, author_id=7, text="one\ntwo", at=ANY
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
            actor=_banned(), username="Other", subject="Hello", text="hi", origin=ORIGIN
        )

    calls.get_user_by_username.assert_not_awaited()
    calls.attempt_count.assert_not_called()
    calls.create_conversation.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_compose_target(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    assert await service.compose_target(VIEWER, "other") is OTHER
    calls.get_user_by_username.assert_awaited_once_with(session, "other")


async def test_reply(service: ConversationService, session: MagicMock, calls: Calls) -> None:
    conversation, participant, _ = calls.get_conversation.return_value
    calls.get_conversation.return_value = (conversation, participant, OTHER)

    message = await service.reply(actor=VIEWER, slug="ConvSlug", text="one\r\n")

    assert message is calls.create_message.return_value
    calls.get_conversation.assert_awaited_once_with(
        session, slug="ConvSlug", user_id=USER.id, lock=True
    )
    calls.create_message.assert_awaited_once_with(
        session, conversation=conversation, author_id=7, text="one", at=ANY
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
        await service.reply(actor=VIEWER, slug="convslug", text="hi")

    calls.create_message.assert_not_called()
    session.commit.assert_not_called()


async def test_reply_banned(service: ConversationService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(Banned):
        await service.reply(actor=_banned(), slug="convslug", text="hi")

    calls.create_message.assert_not_called()
    session.commit.assert_not_called()


async def test_reply_other_deleted(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_conversation.return_value = (_conversation(), _participant(), DELETED)

    with pytest.raises(NotAllowed):
        await service.reply(actor=VIEWER, slug="convslug", text="hi")

    calls.create_message.assert_not_called()
    session.commit.assert_not_called()


async def test_reply_blank(service: ConversationService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(MessageInvalid) as info:
        await service.reply(actor=VIEWER, slug="convslug", text="  \r\n")

    assert info.value.values == {"text": ""}
    assert info.value.errors == {"text": "Messages can't be blank."}
    calls.create_message.assert_not_called()
    session.commit.assert_not_called()


async def test_reply_invalid(service: ConversationService, calls: Calls) -> None:
    with pytest.raises(MessageInvalid) as info:
        await service.reply(actor=VIEWER, slug="convslug", text="a\x00b")

    assert info.value.values == {"text": "a\x00b"}
    assert info.value.errors == {
        "text": "Text can't contain control characters other than tabs and line breaks."
    }
    calls.create_message.assert_not_called()


async def test_delete_message(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    message = calls.lock_message.return_value

    await service.delete_message(actor=VIEWER, slug="ConvSlug", message_slug="MsgSlug1")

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

    await service.delete_message(actor=_banned(), slug="ConvSlug", message_slug="MsgSlug1")

    assert message.deleted_at is not None
    session.commit.assert_awaited_once_with()


async def test_delete_message_twice(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.lock_message.return_value = _message(deleted_at=AT)

    await service.delete_message(actor=VIEWER, slug="convslug", message_slug="msgslug1")

    assert calls.lock_message.return_value.deleted_at == AT
    session.commit.assert_not_called()


async def test_delete_message_not_author(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.lock_message.return_value = _message(author=OTHER)

    with pytest.raises(NotAllowed):
        await service.delete_message(actor=VIEWER, slug="convslug", message_slug="msgslug1")

    assert calls.lock_message.return_value.deleted_at is None
    session.commit.assert_not_called()


async def test_delete_message_other_conversation(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.lock_message.return_value = None

    with pytest.raises(MessageNotFound):
        await service.delete_message(actor=VIEWER, slug="convslug", message_slug="msgslug1")

    session.commit.assert_not_called()


async def test_delete_message_not_participant(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_conversation.return_value = None

    with pytest.raises(ConversationNotFound):
        await service.delete_message(actor=VIEWER, slug="convslug", message_slug="msgslug1")

    calls.lock_message.assert_not_called()
    session.commit.assert_not_called()


async def test_delete_message_keeps_last_activity(
    service: ConversationService, calls: Calls
) -> None:
    conversation = _conversation()
    conversation.last_activity_at = AT
    calls.get_conversation.return_value = (conversation, _participant(), OTHER)

    await service.delete_message(actor=VIEWER, slug="convslug", message_slug="msgslug1")

    assert conversation.last_activity_at == AT


async def test_conversation_marks_read(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    conversation, participant, _ = calls.get_conversation.return_value
    order = MagicMock()
    order.attach_mock(calls.list_messages, "list_messages")
    order.attach_mock(session.commit, "commit")

    view = await service.conversation(VIEWER, "ConvSlug")

    calls.get_conversation.assert_awaited_once_with(
        session, slug="ConvSlug", user_id=USER.id, with_item=True
    )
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

    view = await service.conversation(VIEWER, "convslug")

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
        await service.conversation(VIEWER, "convslug")

    calls.list_messages.assert_not_called()
    session.commit.assert_not_called()


async def test_conversation_can_reply_false_when_other_deleted(
    service: ConversationService, calls: Calls
) -> None:
    calls.get_conversation.return_value = (_conversation(), _participant(), DELETED)

    view = await service.conversation(VIEWER, "convslug")

    assert not view.can_reply
    assert view.other is DELETED


async def test_inbox_passthrough(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    row = ConversationRow(_conversation(), OTHER, unread=True)
    calls.list_conversations.return_value = ([row], "convslug", "prevslug")

    page = await service.inbox(VIEWER, None, "before12")

    assert page == ConversationPage([row], "convslug", "prevslug")
    calls.list_conversations.assert_awaited_once_with(
        session, user_id=USER.id, limit=CONVERSATIONS_PER_PAGE, after=None, before="before12"
    )


async def test_unread_count_passthrough(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.count_unread_conversations.return_value = 2

    assert await service.unread_count(VIEWER) == 2
    calls.count_unread_conversations.assert_awaited_once_with(session, USER.id)


async def _start_with_team(
    service: ConversationService, *, subject: str = "Hello", text: str = "hi"
) -> Conversation:
    return await service.start_with_team(actor=VIEWER, subject=subject, text=text, origin=ORIGIN)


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
            session, user_id=7, creator_id=7, subject="Hello", state=TeamState.NEW, at=ANY
        ),
        call.create_message(
            session, conversation=conversation, author_id=7, text="one\ntwo", at=ANY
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
        actor=user, subject="Hello", text="hi", origin=ORIGIN
    )

    assert conversation is calls.create_team_conversation.return_value
    calls.create_team_conversation.assert_awaited_once_with(
        session, user_id=7, creator_id=7, subject="Hello", state=TeamState.NEW, at=ANY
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

    await service.reply(actor=VIEWER, slug="convslug", text="hi")

    calls.create_message.assert_awaited_once_with(
        session, conversation=found[0], author_id=7, text="hi", at=ANY
    )
    session.commit.assert_awaited_once_with()


async def test_reply_team_conversation_banned_allowed(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    found = _team_found()
    calls.get_conversation.return_value = found
    user = _banned()

    await service.reply(actor=user, slug="convslug", text="hi")

    calls.create_message.assert_awaited_once_with(
        session, conversation=found[0], author_id=7, text="hi", at=ANY
    )
    session.commit.assert_awaited_once_with()


async def test_reply_team_reopens_archived(service: ConversationService, calls: Calls) -> None:
    found = _team_found(TeamState.ARCHIVED)
    calls.get_conversation.return_value = found

    await service.reply(actor=VIEWER, slug="convslug", text="hi")

    assert found[0].team_state == TeamState.IN_PROGRESS


async def test_reply_team_keeps_new(service: ConversationService, calls: Calls) -> None:
    found = _team_found(TeamState.NEW)
    calls.get_conversation.return_value = found

    await service.reply(actor=VIEWER, slug="convslug", text="hi")

    assert found[0].team_state == TeamState.NEW


async def test_delete_message_team_conversation(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_conversation.return_value = _team_found()
    # the user's own message
    calls.lock_message.return_value = _message(author=USER)

    with pytest.raises(NotAllowed):
        await service.delete_message(actor=VIEWER, slug="convslug", message_slug="msgslug1")

    calls.lock_message.assert_not_called()
    session.commit.assert_not_called()


async def test_conversation_team(service: ConversationService, calls: Calls) -> None:
    found = _team_found()
    calls.get_conversation.return_value = found

    view = await service.conversation(VIEWER, "convslug")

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

    view = await service.conversation(VIEWER, "convslug")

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

    view = await service.conversation(VIEWER, "convslug")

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

    view = await service.conversation(VIEWER, "convslug")

    assert view.messages[0].author is None
    assert not view.messages[0].own


async def test_user_view_named_team_message(service: ConversationService, calls: Calls) -> None:
    calls.get_conversation.return_value = _team_found()
    calls.list_messages.return_value = [
        _message("msgslug1", OTHER, text_html="<p>team</p>", team_kind=TeamKind.TEAM_NAMED)
    ]

    view = await service.conversation(VIEWER, "convslug")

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

    view = await service.conversation(VIEWER, "convslug")

    assert view.messages[0].team_label == "Moderation team ([deleted])"
    assert view.messages[0].author is None


async def test_reply_locks_conversation(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_conversation.return_value = _team_found()

    await service.reply(actor=VIEWER, slug="convslug", text="hi")

    calls.get_conversation.assert_awaited_once_with(
        session, slug="convslug", user_id=USER.id, lock=True
    )


def _unique_violation(constraint: str) -> IntegrityError:
    # matches the asyncpg dialect: driver exception at .orig.__cause__, not .orig
    cause = UniqueViolationError("duplicate key value violates unique constraint")
    cause.constraint_name = constraint
    wrapper = Exception("wrapped by the asyncpg dialect")
    wrapper.__cause__ = cause
    return IntegrityError("INSERT ...", {}, wrapper)


def test_appeal_subjects() -> None:
    assert APPEAL_SUBJECTS == {
        "post": "Appeal: removed post",
        "comment": "Appeal: removed comment",
        "deleted_post": "Appeal: deleted post",
        "deleted_comment": "Appeal: deleted comment",
    }


def test_appeal_target_properties() -> None:
    post = _removed_post()
    comment = _removed_comment()

    assert AppealTarget(post, None, None).subject == "Appeal: removed post"
    assert AppealTarget(post, None, None).item_url == "/~anime/pst12"
    assert AppealTarget(post, comment, None).subject == "Appeal: removed comment"
    assert AppealTarget(post, comment, None).item_url == "/~anime/pst12#comment-cmt123"


def test_appeal_target_subject_admin_deleted() -> None:
    deleted_post = _post(deleted_at=AT, admin_deleted=True)
    deleted_comment = _removed_comment(deleted_at=AT, admin_deleted=True)

    assert AppealTarget(deleted_post, None, None).subject == "Appeal: deleted post"
    assert AppealTarget(_post(), deleted_comment, None).subject == "Appeal: deleted comment"
    # removed and admin-deleted: appealed as deleted
    both = _removed_post(deleted_at=AT, admin_deleted=True)
    assert AppealTarget(both, None, None).subject == "Appeal: deleted post"
    # the comment's own state picks the subject, not its post's
    assert AppealTarget(deleted_post, _removed_comment(), None).subject == (
        "Appeal: removed comment"
    )


async def test_appeal_target_post(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    target = await service.appeal_target(VIEWER, "PST12", None)

    assert target == AppealTarget(calls.get_post.return_value, None, None)
    calls.get_post.assert_awaited_once_with(session, "PST12")
    calls.appeal_conversation_slug.assert_awaited_once_with(session, post_id=30, comment_id=None)
    calls.get_comment.assert_not_called()


async def test_appeal_target_comment(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    # the comment's post needn't be removed, only visible to its author
    post = _post()
    calls.get_post.return_value = post

    target = await service.appeal_target(VIEWER, "pst12", "CMT123")

    assert target == AppealTarget(post, calls.get_comment.return_value, None)
    calls.get_comment.assert_awaited_once_with(session, post, "CMT123")
    calls.appeal_conversation_slug.assert_awaited_once_with(session, post_id=None, comment_id=40)


async def test_appeal_target_existing(service: ConversationService, calls: Calls) -> None:
    calls.appeal_conversation_slug.return_value = "convslug"

    target = await service.appeal_target(VIEWER, "pst12", None)

    assert target.existing_slug == "convslug"


async def test_appeal_target_not_author(service: ConversationService, calls: Calls) -> None:
    calls.get_post.return_value = _removed_post(user_id=OTHER.id)
    calls.get_comment.return_value = _removed_comment(user_id=OTHER.id)

    with pytest.raises(NotAllowed):
        await service.appeal_target(VIEWER, "pst12", None)
    # OTHER wrote the post, so it is visible only to remove-grant holders: a holder's appeal of
    # someone else's comment on it is refused too
    holder = replace(VIEWER, grants=frozenset({Grant.POST_REMOVE}))
    with pytest.raises(NotAllowed):
        await service.appeal_target(holder, "pst12", "cmt123")
    calls.appeal_conversation_slug.assert_not_called()


async def test_appeal_target_unknown(service: ConversationService, calls: Calls) -> None:
    calls.get_post.return_value = None

    with pytest.raises(PostNotFound):
        await service.appeal_target(VIEWER, "pst12", None)
    with pytest.raises(PostNotFound):
        await service.appeal_target(VIEWER, "pst12", "cmt123")


async def test_appeal_target_unknown_comment(service: ConversationService, calls: Calls) -> None:
    calls.get_comment.return_value = None

    with pytest.raises(CommentNotFound):
        await service.appeal_target(VIEWER, "pst12", "cmt123")


async def test_appeal_target_not_removed(service: ConversationService, calls: Calls) -> None:
    calls.get_post.return_value = _post()
    calls.get_comment.return_value = _removed_comment(removed_at=None)

    with pytest.raises(PostNotFound):
        await service.appeal_target(VIEWER, "pst12", None)
    with pytest.raises(CommentNotFound):
        await service.appeal_target(VIEWER, "pst12", "cmt123")


async def test_appeal_target_not_removed_checked_before_author(
    service: ConversationService, calls: Calls
) -> None:
    calls.get_post.return_value = _post(user_id=OTHER.id)

    with pytest.raises(PostNotFound):
        await service.appeal_target(VIEWER, "pst12", None)


async def test_appeal_target_deleted(service: ConversationService, calls: Calls) -> None:
    calls.get_post.return_value = _removed_post(deleted_at=AT)

    with pytest.raises(PostNotFound):
        await service.appeal_target(VIEWER, "pst12", None)

    calls.get_post.return_value = _post()
    calls.get_comment.return_value = _removed_comment(deleted_at=AT)
    with pytest.raises(CommentNotFound):
        await service.appeal_target(VIEWER, "pst12", "cmt123")


async def test_appeal_target_comment_post_hidden(
    service: ConversationService, calls: Calls
) -> None:
    # the post page serves the comment tree whatever the post's state; the target exposes
    # only the post's slugless path
    for post in (_removed_post(user_id=OTHER.id), _post(user_id=OTHER.id, deleted_at=AT)):
        calls.get_post.return_value = post

        target = await service.appeal_target(VIEWER, "pst12", "cmt123")

        assert target.comment is calls.get_comment.return_value
        assert target.item_url == "/~anime/pst12#comment-cmt123"


async def test_appeal_target_admin_deleted(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    post = _post(deleted_at=AT, admin_deleted=True)
    calls.get_post.return_value = post

    target = await service.appeal_target(VIEWER, "pst12", None)

    assert target == AppealTarget(post, None, None)
    calls.appeal_conversation_slug.assert_awaited_once_with(session, post_id=30, comment_id=None)

    calls.get_post.return_value = _post()
    comment = _removed_comment(removed_at=None, deleted_at=AT, admin_deleted=True)
    calls.get_comment.return_value = comment

    target = await service.appeal_target(VIEWER, "pst12", "cmt123")

    assert target.comment is comment


async def test_appeal_target_admin_deleted_purged(
    service: ConversationService, calls: Calls
) -> None:
    post = _post(title=None, deleted_at=AT, admin_deleted=True)
    calls.get_post.return_value = post

    assert (await service.appeal_target(VIEWER, "pst12", None)).post is post

    comment = _removed_comment(text=None, deleted_at=AT, admin_deleted=True)
    calls.get_comment.return_value = comment

    assert (await service.appeal_target(VIEWER, "pst12", "cmt123")).comment is comment


async def test_appeal_target_admin_deleted_comment_post_not_visible(
    service: ConversationService, calls: Calls
) -> None:
    # the post page shows the comment's notice on a hidden post too
    calls.get_post.return_value = _removed_post(user_id=OTHER.id, deleted_at=AT)
    comment = _removed_comment(deleted_at=AT, admin_deleted=True)
    calls.get_comment.return_value = comment

    assert (await service.appeal_target(VIEWER, "pst12", "cmt123")).comment is comment


async def test_appeal_target_admin_deleted_not_author(
    service: ConversationService, calls: Calls
) -> None:
    calls.get_post.return_value = _post(user_id=OTHER.id, deleted_at=AT, admin_deleted=True)
    calls.get_comment.return_value = _removed_comment(
        user_id=OTHER.id, deleted_at=AT, admin_deleted=True
    )

    with pytest.raises(NotAllowed):
        await service.appeal_target(VIEWER, "pst12", None)
    with pytest.raises(NotAllowed):
        await service.appeal_target(VIEWER, "pst12", "cmt123")


async def test_appeal_target_author_deleted(service: ConversationService, calls: Calls) -> None:
    # an author's deletion, removed or not, is no target
    for post in (_post(deleted_at=AT), _removed_post(deleted_at=AT, title=None)):
        calls.get_post.return_value = post
        with pytest.raises(PostNotFound):
            await service.appeal_target(VIEWER, "pst12", None)

    calls.get_post.return_value = _post()
    calls.get_comment.return_value = _removed_comment(removed_at=None, deleted_at=AT)
    with pytest.raises(CommentNotFound):
        await service.appeal_target(VIEWER, "pst12", "cmt123")


async def test_appeal_target_banned_author_allowed(
    service: ConversationService, calls: Calls
) -> None:
    target = await service.appeal_target(_banned(), "pst12", None)

    assert target.post is calls.get_post.return_value


async def _appeal(
    service: ConversationService,
    *,
    viewer: Viewer = VIEWER,
    comment_slug: str | None = None,
    text: str = "Please reconsider\r\n",
) -> str:
    return await service.appeal(
        actor=viewer, post_slug="pst12", comment_slug=comment_slug, text=text, origin=ORIGIN
    )


async def test_appeal_creates_with_reference(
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
    order.attach_mock(session.begin_nested, "begin_nested")
    order.attach_mock(session.commit, "commit")
    order.attach_mock(calls.count_attempt, "count_attempt")

    slug = await _appeal(service)

    conversation = calls.create_team_conversation.return_value
    assert slug == conversation.slug
    # the savepoint's own __aenter__ and __aexit__ left out
    assert [c for c in order.mock_calls if "()." not in c[0]] == [
        call.attempt_count(redis, LIMIT_KEY),
        call.begin_nested(),
        call.create_team_conversation(
            session,
            user_id=7,
            creator_id=7,
            subject="Appeal: removed post",
            state=TeamState.NEW,
            at=ANY,
            post_id=30,
            comment_id=None,
        ),
        call.create_message(
            session, conversation=conversation, author_id=7, text="Please reconsider", at=ANY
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
    calls.render_markdown.assert_called_once_with(
        "Please reconsider", "message-msgslug1", {"anime"}
    )
    assert calls.create_message.return_value.text_html == "<p>html</p>"


async def test_appeal_comment_stores_comment_only(
    service: ConversationService, calls: Calls
) -> None:
    calls.get_post.return_value = _post()

    await _appeal(service, comment_slug="cmt123")

    kwargs = calls.create_team_conversation.call_args.kwargs
    assert (kwargs["subject"], kwargs["post_id"], kwargs["comment_id"]) == (
        "Appeal: removed comment",
        None,
        40,
    )


async def test_appeal_admin_deleted_subject(service: ConversationService, calls: Calls) -> None:
    calls.get_post.return_value = _post(deleted_at=AT, admin_deleted=True)

    await _appeal(service)

    kwargs = calls.create_team_conversation.call_args.kwargs
    assert (kwargs["subject"], kwargs["post_id"]) == ("Appeal: deleted post", 30)


async def test_appeal_existing_writes_nothing(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.appeal_conversation_slug.return_value = "convslug"

    assert await _appeal(service, text=" \r\n") == "convslug"

    calls.attempt_count.assert_not_called()
    calls.create_team_conversation.assert_not_called()
    calls.count_attempt.assert_not_called()
    session.commit.assert_not_called()


async def test_appeal_existing_refuses_text(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.appeal_conversation_slug.return_value = "convslug"

    with pytest.raises(AppealExists) as raised:
        await _appeal(service, text="Once more")

    assert raised.value.slug == "convslug"
    calls.attempt_count.assert_not_called()
    calls.create_team_conversation.assert_not_called()
    session.commit.assert_not_called()


async def test_appeal_unique_violation_refuses_text(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.create_team_conversation.side_effect = _unique_violation("uq_conversations_post_id")
    calls.appeal_conversation_slug.side_effect = [None, "winner12"]

    with pytest.raises(AppealExists) as raised:
        await _appeal(service)

    assert raised.value.slug == "winner12"

    assert calls.appeal_conversation_slug.await_args_list[1] == call(
        session, post_id=30, comment_id=None
    )
    # inside a savepoint, rolled back alone
    session.begin_nested.assert_called_once_with()
    session.rollback.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()


async def test_appeal_other_integrity_error_raises(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    calls.create_team_conversation.side_effect = _unique_violation("conversations_pkey")

    with pytest.raises(IntegrityError):
        await _appeal(service)

    session.commit.assert_not_awaited()


async def test_appeal_banned_author_allowed(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    user = _banned()

    await _appeal(service, viewer=user)

    assert calls.create_team_conversation.call_args.kwargs["user_id"] == user.id
    session.commit.assert_awaited_once_with()


async def test_appeal_blank_text(
    service: ConversationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ConversationInvalid) as info:
        await _appeal(service, text="  \r\n")

    assert info.value.recipient is None
    assert info.value.values == {"text": ""}
    assert info.value.errors == {"text": "Messages can't be blank."}
    calls.create_team_conversation.assert_not_called()
    calls.count_attempt.assert_not_called()
    session.commit.assert_not_called()


async def test_appeal_invalid_text(service: ConversationService, calls: Calls) -> None:
    with pytest.raises(ConversationInvalid) as info:
        await _appeal(service, text="a" * (TEXT_MAX_LENGTH + 1))

    assert info.value.values == {"text": "a" * (TEXT_MAX_LENGTH + 1)}
    assert set(info.value.errors) == {"text"}
    calls.create_team_conversation.assert_not_called()


async def test_appeal_rate_limited(
    service: ConversationService, settings: Settings, redis: MagicMock, calls: Calls
) -> None:
    calls.attempt_count.return_value = settings.conversation_user_limit

    with pytest.raises(RateLimited) as info:
        await _appeal(service, text="")

    assert info.value.retry_after == timedelta(minutes=20)
    calls.retry_after.assert_awaited_once_with(redis, LIMIT_KEY)
    calls.create_team_conversation.assert_not_called()


def _appeal_found(**values: object) -> tuple[Conversation, ConversationParticipant, None]:
    conversation = _conversation(TeamState.NEW)
    set_committed_value(conversation, "post", values.get("post"))
    set_committed_value(conversation, "comment", values.get("comment"))
    return (conversation, _participant(), None)


async def test_conversation_item_url(service: ConversationService, calls: Calls) -> None:
    calls.get_conversation.return_value = _appeal_found(post=_removed_post())

    view = await service.conversation(VIEWER, "convslug")

    assert (view.item_url, view.item_deleted) == ("/~anime/pst12", False)


async def test_conversation_item_url_comment(service: ConversationService, calls: Calls) -> None:
    comment = _removed_comment()
    set_committed_value(comment, "post", _post())
    calls.get_conversation.return_value = _appeal_found(comment=comment)

    view = await service.conversation(VIEWER, "convslug")

    assert view.item_url == "/~anime/pst12/title#comment-cmt123"
    assert not view.item_deleted


async def test_conversation_item_deleted(service: ConversationService, calls: Calls) -> None:
    calls.get_conversation.return_value = _appeal_found(post=_removed_post(deleted_at=AT))

    view = await service.conversation(VIEWER, "convslug")

    assert (view.item_url, view.item_deleted) == (None, True)

    comment = _removed_comment(deleted_at=AT)
    set_committed_value(comment, "post", _post())
    calls.get_conversation.return_value = _appeal_found(comment=comment)

    view = await service.conversation(VIEWER, "convslug")

    assert (view.item_url, view.item_deleted) == (None, True)


async def test_conversation_item_admin_deleted(service: ConversationService, calls: Calls) -> None:
    calls.get_conversation.return_value = _appeal_found(
        post=_post(title=None, deleted_at=AT, admin_deleted=True)
    )

    view = await service.conversation(VIEWER, "convslug")

    assert (view.item_url, view.item_deleted) == (None, True)


async def test_conversation_no_item(service: ConversationService, calls: Calls) -> None:
    calls.get_conversation.return_value = _appeal_found()

    view = await service.conversation(VIEWER, "convslug")

    assert (view.item_url, view.item_deleted) == (None, False)
