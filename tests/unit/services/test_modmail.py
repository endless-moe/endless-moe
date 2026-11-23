from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from unittest.mock import ANY, MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.data.conversations import ConversationNotFound, TeamInboxRow
from endless_moe.data.users import UserNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import Conversation, Message, User, UserGrant
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.conversation import TeamKind, TeamState
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.models.user_grant import Grant
from endless_moe.services import modmail as modmail_service_module
from endless_moe.services.conversations import BLANK_TEXT
from endless_moe.services.modmail import (
    TEAM_CONVERSATIONS_PER_PAGE,
    ModmailService,
    TeamConversationInvalid,
    TeamInboxPage,
    TeamMessageInvalid,
    TeamMessageView,
)


def _holder(*grants: Grant, user_id: int = 9, is_admin: bool = False) -> User:
    user = User(id=user_id, username="Mod", is_admin=is_admin)
    # the relationship is view-only
    set_committed_value(user, "grant_rows", [UserGrant(grant=grant) for grant in grants])
    return user


HOLDER = _holder(Grant.MODMAIL)
MEMBER = _holder(user_id=10)
USER = User(id=7, username="MyUser")
DELETED = User(id=8, username=None, deleted_at=datetime(2026, 11, 1, tzinfo=UTC))
ORIGIN = Origin(ip="203.0.113.5", user_agent="Browser")
AT = datetime(2026, 11, 20, 12, tzinfo=UTC)

_PATCHED = (
    "get_user_by_username",
    "create_team_conversation",
    "create_message",
    "get_team_conversation",
    "list_messages",
    "mark_team_read",
    "list_team_conversations",
    "count_unread_team_conversations",
    "list_group_paths",
    "render_markdown",
    "record_audit_event",
)


@dataclass
class Calls:
    """The functions `ModmailService` calls, each replaced by an autospecced mock."""

    get_user_by_username: MagicMock
    create_team_conversation: MagicMock
    create_message: MagicMock
    get_team_conversation: MagicMock
    list_messages: MagicMock
    mark_team_read: MagicMock
    list_team_conversations: MagicMock
    count_unread_team_conversations: MagicMock
    list_group_paths: MagicMock
    render_markdown: MagicMock
    record_audit_event: MagicMock


def _conversation(team_state: TeamState = TeamState.IN_PROGRESS) -> Conversation:
    return Conversation(id=3, slug="convslug", subject="Hello", team_state=team_state)


def _message(
    slug: str = "msgslug1",
    author: User = HOLDER,
    team_kind: TeamKind | None = None,
    **values: object,
) -> Message:
    message = Message(
        id=5,
        slug=slug,
        conversation_id=3,
        author_id=author.id,
        text="hi",
        text_html=f"<p>{slug}</p>",
        created_at=AT,
        team_kind=team_kind,
        **values,
    )
    set_committed_value(message, "author", author)
    return message


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {name: create_autospec(getattr(modmail_service_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(modmail_service_module, name, mock)
    calls = Calls(**mocks)
    calls.get_user_by_username.return_value = USER
    calls.create_team_conversation.return_value = _conversation()
    calls.create_message.return_value = _message()
    calls.get_team_conversation.return_value = (_conversation(), USER)
    calls.list_messages.return_value = []
    calls.mark_team_read.return_value = None
    calls.list_team_conversations.return_value = ([], None)
    calls.count_unread_team_conversations.return_value = 0
    calls.list_group_paths.return_value = {"anime"}
    calls.render_markdown.return_value = "<p>html</p>"
    calls.record_audit_event.return_value = None
    return calls


@pytest.fixture
def service(session: MagicMock) -> ModmailService:
    return ModmailService(cast(AsyncSession, session))


async def _reply(
    service: ModmailService,
    *,
    actor: User = HOLDER,
    text: str = "hi",
    kind: TeamKind = TeamKind.TEAM,
) -> Message:
    return await service.reply(actor=actor, slug="convslug", text=text, kind=kind, origin=ORIGIN)


async def _start(
    service: ModmailService,
    *,
    actor: User = HOLDER,
    username: str = "MyUser",
    subject: str = "Hello",
    text: str = "hi",
    kind: TeamKind = TeamKind.TEAM,
) -> Conversation:
    return await service.start(
        actor=actor, username=username, subject=subject, text=text, kind=kind, origin=ORIGIN
    )


def _operations(service: ModmailService, actor: User) -> list[Callable[[], Awaitable[object]]]:
    return [
        lambda: service.inbox(actor, TeamState.NEW, None),
        lambda: service.unread_count(actor),
        lambda: service.conversation(actor, "convslug"),
        lambda: _reply(service, actor=actor),
        lambda: service.set_archived(actor=actor, slug="convslug", archived=True),
        lambda: service.compose_target(actor, "MyUser"),
        lambda: _start(service, actor=actor),
    ]


async def test_team_routes_need_grant(
    service: ModmailService, session: MagicMock, calls: Calls
) -> None:
    for operation in _operations(service, _holder(Grant.POST_REMOVE)):
        with pytest.raises(NotAllowed):
            await operation()

    for name in _PATCHED:
        getattr(calls, name).assert_not_called()
    session.commit.assert_not_called()


@pytest.mark.parametrize("actor", [_holder(is_admin=True), _holder(Grant.ALL)])
async def test_team_routes_allowed(service: ModmailService, calls: Calls, actor: User) -> None:
    for operation in _operations(service, actor):
        await operation()


async def test_conversation_marks_read_and_shows_private_notes(
    service: ModmailService, session: MagicMock, calls: Calls
) -> None:
    conversation = _conversation()
    calls.get_team_conversation.return_value = (conversation, USER)
    other_holder = _holder(Grant.MODMAIL, user_id=11)
    deleted_at = datetime(2026, 11, 21, tzinfo=UTC)
    calls.list_messages.return_value = [
        _message("msgslug1", author=USER),
        _message("msgslug2", team_kind=TeamKind.TEAM),
        _message("msgslug3", author=other_holder, team_kind=TeamKind.PRIVATE_NOTE),
        _message("msgslug4", author=USER, deleted_at=deleted_at),
    ]
    order = MagicMock()
    order.attach_mock(calls.mark_team_read, "mark_team_read")
    order.attach_mock(session.commit, "commit")

    view = await service.conversation(HOLDER, "convslug")

    calls.get_team_conversation.assert_awaited_once_with(session, "convslug")
    calls.list_messages.assert_awaited_once_with(session, 3)
    assert order.mock_calls == [
        call.mark_team_read(session, conversation_id=3, user_id=HOLDER.id, at=ANY),
        call.commit(),
    ]
    assert calls.mark_team_read.call_args.kwargs["at"].tzinfo is not None
    assert view.conversation is conversation
    assert view.user is USER
    assert view.can_send
    assert view.messages == [
        TeamMessageView("msgslug1", AT, None, USER, False, "<p>msgslug1</p>"),
        TeamMessageView("msgslug2", AT, TeamKind.TEAM, HOLDER, False, "<p>msgslug2</p>"),
        TeamMessageView(
            "msgslug3", AT, TeamKind.PRIVATE_NOTE, other_holder, False, "<p>msgslug3</p>"
        ),
        TeamMessageView("msgslug4", AT, None, USER, True, None),
    ]


async def test_conversation_unknown(
    service: ModmailService, session: MagicMock, calls: Calls
) -> None:
    calls.get_team_conversation.return_value = None

    with pytest.raises(ConversationNotFound):
        await service.conversation(HOLDER, "convslug")

    calls.mark_team_read.assert_not_called()
    session.commit.assert_not_called()


async def test_conversation_can_send_false_for_deleted_user(
    service: ModmailService, calls: Calls
) -> None:
    calls.get_team_conversation.return_value = (_conversation(), DELETED)

    view = await service.conversation(HOLDER, "convslug")

    assert not view.can_send


@pytest.mark.parametrize("kind", list(TeamKind))
async def test_team_reply_kinds(
    service: ModmailService, session: MagicMock, calls: Calls, kind: TeamKind
) -> None:
    conversation = _conversation()
    calls.get_team_conversation.return_value = (conversation, USER)
    order = MagicMock()
    for name in ("get_team_conversation", "create_message", "mark_team_read", "record_audit_event"):
        order.attach_mock(getattr(calls, name), name)
    order.attach_mock(session.commit, "commit")

    message = await _reply(service, text="one\r\ntwo\r\n", kind=kind)

    assert message is calls.create_message.return_value
    assert order.mock_calls == [
        call.get_team_conversation(session, "convslug", lock=True),
        call.create_message(
            session,
            conversation=conversation,
            author=HOLDER,
            text="one\ntwo",
            at=ANY,
            team_kind=kind,
        ),
        call.mark_team_read(session, conversation_id=3, user_id=HOLDER.id, at=ANY),
        call.record_audit_event(
            session,
            action=AuditAction.MODMAIL_SENT,
            origin=ORIGIN,
            actor_id=HOLDER.id,
            target_user_id=USER.id,
            details={"conversation_id": 3, "kind": kind},
        ),
        call.commit(),
    ]
    at = calls.create_message.call_args.kwargs["at"]
    assert at.tzinfo is not None
    assert calls.mark_team_read.call_args.kwargs["at"] == at
    calls.render_markdown.assert_called_once_with("one\ntwo", "message-msgslug1", {"anime"})
    assert message.text_html == "<p>html</p>"


async def test_team_reply_unknown(
    service: ModmailService, session: MagicMock, calls: Calls
) -> None:
    calls.get_team_conversation.return_value = None

    with pytest.raises(ConversationNotFound):
        await _reply(service)

    calls.create_message.assert_not_called()
    session.commit.assert_not_called()


async def test_team_reply_blank(service: ModmailService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(TeamMessageInvalid) as info:
        await _reply(service, text=" \r\n ", kind=TeamKind.PRIVATE_NOTE)

    assert info.value.values == {"text": "", "kind": "private_note"}
    assert info.value.errors == {"text": BLANK_TEXT}
    calls.create_message.assert_not_called()
    session.commit.assert_not_called()


async def test_team_reply_invalid(service: ModmailService, calls: Calls) -> None:
    with pytest.raises(TeamMessageInvalid) as info:
        await _reply(service, text="x" * (TEXT_MAX_LENGTH + 1), kind=TeamKind.TEAM_NAMED)

    assert info.value.values == {"text": "x" * (TEXT_MAX_LENGTH + 1), "kind": "team_named"}
    assert list(info.value.errors) == ["text"]
    calls.create_message.assert_not_called()


@pytest.mark.parametrize("kind", list(TeamKind))
async def test_team_reply_user_deleted(
    service: ModmailService, session: MagicMock, calls: Calls, kind: TeamKind
) -> None:
    calls.get_team_conversation.return_value = (_conversation(), DELETED)

    with pytest.raises(NotAllowed):
        await _reply(service, kind=kind)

    calls.create_message.assert_not_called()
    session.commit.assert_not_called()


async def test_state_private_note_keeps_new(service: ModmailService, calls: Calls) -> None:
    conversation = _conversation(TeamState.NEW)
    calls.get_team_conversation.return_value = (conversation, USER)

    await _reply(service, kind=TeamKind.PRIVATE_NOTE)

    assert conversation.team_state == TeamState.NEW


@pytest.mark.parametrize("kind", [TeamKind.TEAM, TeamKind.TEAM_NAMED])
async def test_state_first_public_reply(
    service: ModmailService, calls: Calls, kind: TeamKind
) -> None:
    conversation = _conversation(TeamState.NEW)
    calls.get_team_conversation.return_value = (conversation, USER)

    await _reply(service, kind=kind)

    assert conversation.team_state == TeamState.IN_PROGRESS


async def test_state_public_reply_keeps_archived(service: ModmailService, calls: Calls) -> None:
    conversation = _conversation(TeamState.ARCHIVED)
    calls.get_team_conversation.return_value = (conversation, USER)

    await _reply(service)

    assert conversation.team_state == TeamState.ARCHIVED


@pytest.mark.parametrize("state", [TeamState.NEW, TeamState.IN_PROGRESS])
async def test_state_archive(
    service: ModmailService, session: MagicMock, calls: Calls, state: TeamState
) -> None:
    conversation = _conversation(state)
    calls.get_team_conversation.return_value = (conversation, USER)

    result = await service.set_archived(actor=HOLDER, slug="convslug", archived=True)

    assert result is conversation
    assert conversation.team_state == TeamState.ARCHIVED
    calls.get_team_conversation.assert_awaited_once_with(session, "convslug", lock=True)
    session.commit.assert_awaited_once_with()


async def test_state_archive_twice(
    service: ModmailService, session: MagicMock, calls: Calls
) -> None:
    conversation = _conversation(TeamState.ARCHIVED)
    calls.get_team_conversation.return_value = (conversation, USER)

    await service.set_archived(actor=HOLDER, slug="convslug", archived=True)

    assert conversation.team_state == TeamState.ARCHIVED
    session.commit.assert_not_called()


async def test_state_unarchive(service: ModmailService, session: MagicMock, calls: Calls) -> None:
    conversation = _conversation(TeamState.ARCHIVED)
    calls.get_team_conversation.return_value = (conversation, USER)

    await service.set_archived(actor=HOLDER, slug="convslug", archived=False)

    assert conversation.team_state == TeamState.IN_PROGRESS
    session.commit.assert_awaited_once_with()


@pytest.mark.parametrize("state", [TeamState.NEW, TeamState.IN_PROGRESS])
async def test_state_unarchive_not_archived(
    service: ModmailService, session: MagicMock, calls: Calls, state: TeamState
) -> None:
    conversation = _conversation(state)
    calls.get_team_conversation.return_value = (conversation, USER)

    await service.set_archived(actor=HOLDER, slug="convslug", archived=False)

    assert conversation.team_state == state
    session.commit.assert_not_called()


async def test_state_change_unknown(
    service: ModmailService, session: MagicMock, calls: Calls
) -> None:
    calls.get_team_conversation.return_value = None

    with pytest.raises(ConversationNotFound):
        await service.set_archived(actor=HOLDER, slug="convslug", archived=True)

    session.commit.assert_not_called()


async def test_state_team_started_in_progress(service: ModmailService, calls: Calls) -> None:
    await _start(service)

    assert calls.create_team_conversation.call_args.kwargs["state"] == TeamState.IN_PROGRESS


@pytest.mark.parametrize("kind", [TeamKind.TEAM, TeamKind.TEAM_NAMED])
async def test_start_from_team(
    service: ModmailService, session: MagicMock, calls: Calls, kind: TeamKind
) -> None:
    order = MagicMock()
    for name in (
        "get_user_by_username",
        "create_team_conversation",
        "create_message",
        "mark_team_read",
        "record_audit_event",
    ):
        order.attach_mock(getattr(calls, name), name)
    order.attach_mock(session.commit, "commit")

    conversation = await _start(service, subject="  Hello  ", text="one\r\ntwo\r\n", kind=kind)

    assert conversation is calls.create_team_conversation.return_value
    assert order.mock_calls == [
        call.get_user_by_username(session, "MyUser"),
        call.create_team_conversation(
            session,
            user=USER,
            creator=HOLDER,
            subject="Hello",
            state=TeamState.IN_PROGRESS,
            at=ANY,
        ),
        call.create_message(
            session,
            conversation=conversation,
            author=HOLDER,
            text="one\ntwo",
            at=ANY,
            team_kind=kind,
        ),
        call.mark_team_read(session, conversation_id=3, user_id=HOLDER.id, at=ANY),
        call.record_audit_event(
            session,
            action=AuditAction.MODMAIL_SENT,
            origin=ORIGIN,
            actor_id=HOLDER.id,
            target_user_id=USER.id,
            details={"conversation_id": 3, "kind": kind},
        ),
        call.commit(),
    ]
    at = calls.create_team_conversation.call_args.kwargs["at"]
    assert at.tzinfo is not None
    assert calls.create_message.call_args.kwargs["at"] == at
    assert calls.mark_team_read.call_args.kwargs["at"] == at
    calls.render_markdown.assert_called_once_with("one\ntwo", "message-msgslug1", {"anime"})
    assert calls.create_message.return_value.text_html == "<p>html</p>"


async def test_start_private_note_kind_refused(
    service: ModmailService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ValueError, match="private_note"):
        await _start(service, kind=TeamKind.PRIVATE_NOTE)

    calls.create_team_conversation.assert_not_called()
    session.commit.assert_not_called()


async def test_start_self(service: ModmailService, session: MagicMock, calls: Calls) -> None:
    calls.get_user_by_username.return_value = HOLDER

    with pytest.raises(NotAllowed):
        await _start(service, username="Mod")

    calls.create_team_conversation.assert_not_called()
    session.commit.assert_not_called()


@pytest.mark.parametrize("found", [None, DELETED])
async def test_start_deleted_user(
    service: ModmailService, session: MagicMock, calls: Calls, found: User | None
) -> None:
    calls.get_user_by_username.return_value = found

    with pytest.raises(UserNotFound):
        await _start(service, username="gone")

    calls.create_team_conversation.assert_not_called()
    session.commit.assert_not_called()


async def test_start_invalid(service: ModmailService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(TeamConversationInvalid) as info:
        await _start(service, subject="   ", text=" ", kind=TeamKind.TEAM_NAMED)

    assert info.value.recipient is USER
    assert info.value.values == {"subject": "", "text": "", "kind": "team_named"}
    assert info.value.errors == {"subject": "Subjects can't be blank.", "text": BLANK_TEXT}
    calls.create_team_conversation.assert_not_called()
    session.commit.assert_not_called()


async def test_compose_target(service: ModmailService, session: MagicMock, calls: Calls) -> None:
    assert await service.compose_target(HOLDER, "myuser") is USER

    calls.get_user_by_username.assert_awaited_once_with(session, "myuser")


async def test_inbox_passthrough(service: ModmailService, session: MagicMock, calls: Calls) -> None:
    rows = [TeamInboxRow(_conversation(), USER, unread=True)]
    calls.list_team_conversations.return_value = (rows, "convslug")

    page = await service.inbox(HOLDER, TeamState.ARCHIVED, "afterslg")

    assert page == TeamInboxPage(rows, "convslug")
    calls.list_team_conversations.assert_awaited_once_with(
        session,
        holder_id=HOLDER.id,
        state=TeamState.ARCHIVED,
        limit=TEAM_CONVERSATIONS_PER_PAGE,
        after="afterslg",
    )


async def test_unread_count_passthrough(
    service: ModmailService, session: MagicMock, calls: Calls
) -> None:
    calls.count_unread_team_conversations.return_value = 2

    assert await service.unread_count(HOLDER) == 2
    calls.count_unread_team_conversations.assert_awaited_once_with(session, HOLDER.id)
