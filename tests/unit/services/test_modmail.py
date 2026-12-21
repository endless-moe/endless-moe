from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from unittest.mock import ANY, MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.data.conversations import ConversationNotFound, TeamInboxRow
from endless_moe.data.reports import ReportNotFound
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
    User,
)
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.conversation import TeamKind, TeamState
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services import modmail as modmail_service_module
from endless_moe.services.conversations import BLANK_TEXT
from endless_moe.services.modmail import (
    REPORT_REPLY_SUBJECT,
    TEAM_CONVERSATIONS_PER_PAGE,
    ModmailService,
    Reference,
    TeamConversationInvalid,
    TeamInboxPage,
    TeamMessageInvalid,
    TeamMessageView,
)


def _holder(*grants: Grant, user_id: int = 9, is_admin: bool = False) -> Viewer:
    user = Viewer(id=user_id, username="Mod", is_admin=is_admin, grants=frozenset(grants), ban=None)
    return user


HOLDER = _holder(Grant.MODMAIL)
MEMBER = _holder(user_id=10)
USER = User(id=7, username="MyUser")
HOLDER_USER = User(id=9, username="Mod")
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
    "get_report",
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
    get_report: MagicMock


def _conversation(team_state: TeamState = TeamState.IN_PROGRESS) -> Conversation:
    return Conversation(id=3, slug="convslug", subject="Hello", team_state=team_state)


def _message(
    slug: str = "msgslug1",
    author: User = HOLDER_USER,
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
    calls.list_team_conversations.return_value = ([], None, None)
    calls.count_unread_team_conversations.return_value = 0
    calls.list_group_paths.return_value = {"anime"}
    calls.render_markdown.return_value = "<p>html</p>"
    calls.record_audit_event.return_value = None
    calls.get_report.return_value = _report()
    return calls


@pytest.fixture
def service(session: MagicMock) -> ModmailService:
    return ModmailService(cast(AsyncSession, session))


async def _reply(
    service: ModmailService,
    *,
    actor: Viewer = HOLDER,
    text: str = "hi",
    kind: TeamKind = TeamKind.TEAM,
) -> Message:
    return await service.reply(actor=actor, slug="convslug", text=text, kind=kind, origin=ORIGIN)


async def _start(
    service: ModmailService,
    *,
    actor: Viewer = HOLDER,
    username: str = "MyUser",
    subject: str = "Hello",
    text: str = "hi",
    kind: TeamKind = TeamKind.TEAM,
) -> Conversation:
    return await service.start(
        actor=actor, username=username, subject=subject, text=text, kind=kind, origin=ORIGIN
    )


REPORTER = User(id=21, username="Reporter")
REPORT_HOLDER = _holder(Grant.MODMAIL, Grant.REPORTS)


def _reported_post(**values: object) -> Post:
    post = Post(**{"id": 3, "slug": "abc12", "user_id": 7, "title": "Title", "text": "x", **values})
    set_committed_value(post, "group", Group(id=1, path="anime"))
    return post


def _report(
    *,
    post: Post | None = None,
    comment: Comment | None = None,
    reporter: User = REPORTER,
    **values: object,
) -> Report:
    if post is None and comment is None:
        post = _reported_post()
    report = Report(
        id=31,
        slug="rep12345",
        reporter_id=reporter.id,
        post_id=post.id if post is not None else None,
        comment_id=comment.id if comment is not None else None,
        **{"reporter_revealed_at": None, **values},
    )
    set_committed_value(report, "reporter", reporter)
    set_committed_value(report, "post", post)
    set_committed_value(report, "comment", comment)
    return report


def _reported_comment(**values: object) -> Comment:
    comment = Comment(id=11, slug="k3x9qa", post_id=3, user_id=7, text="x", **values)
    set_committed_value(comment, "post", _reported_post())
    return comment


async def _reply_to_report(
    service: ModmailService,
    *,
    actor: Viewer = REPORT_HOLDER,
    text: str = "Thanks",
    kind: TeamKind = TeamKind.TEAM,
) -> Conversation:
    return await service.reply_to_report(
        actor=actor, report_slug="rep12345", text=text, kind=kind, origin=ORIGIN
    )


def _operations(service: ModmailService, actor: Viewer) -> list[Callable[[], Awaitable[object]]]:
    return [
        lambda: service.inbox(actor, TeamState.NEW, None, None),
        lambda: service.unread_count(actor),
        lambda: service.conversation(actor, "convslug"),
        lambda: _reply(service, actor=actor),
        lambda: service.set_archived(actor=actor, slug="convslug", archived=True),
        lambda: service.compose_target(actor, "MyUser"),
        lambda: _start(service, actor=actor),
        lambda: service.report_reply_target(actor, "rep12345"),
        lambda: _reply_to_report(service, actor=actor),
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
async def test_team_routes_allowed(service: ModmailService, calls: Calls, actor: Viewer) -> None:
    for operation in _operations(service, actor):
        await operation()


async def test_conversation_marks_read_and_shows_private_notes(
    service: ModmailService, session: MagicMock, calls: Calls
) -> None:
    conversation = _conversation()
    calls.get_team_conversation.return_value = (conversation, USER)
    other_holder = User(id=11, username="Mod")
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

    calls.get_team_conversation.assert_awaited_once_with(session, "convslug", with_reference=True)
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
        TeamMessageView("msgslug2", AT, TeamKind.TEAM, HOLDER_USER, False, "<p>msgslug2</p>"),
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


def _referring(**relationships: object) -> Conversation:
    conversation = _conversation()
    for name in ("post", "comment", "ban", "report"):
        set_committed_value(conversation, name, relationships.get(name))
    return conversation


async def test_reference_none(service: ModmailService, calls: Calls) -> None:
    calls.get_team_conversation.return_value = (_referring(), USER)

    view = await service.conversation(HOLDER, "convslug")

    assert view.reference is None


async def test_reference_post(service: ModmailService, calls: Calls) -> None:
    post = _reported_post(text_html="<p>x</p>")
    calls.get_team_conversation.return_value = (_referring(post=post), USER)

    view = await service.conversation(HOLDER, "convslug")

    assert view.reference == Reference(
        "post", post=post, item_visible=True, post_visible=True, content_html="<p>x</p>"
    )
    calls.render_markdown.assert_not_called()


async def test_reference_post_renders_live(
    service: ModmailService, calls: Calls, session: MagicMock
) -> None:
    post = _reported_post(text_html=None)
    calls.get_team_conversation.return_value = (_referring(post=post), USER)

    view = await service.conversation(HOLDER, "convslug")

    calls.render_markdown.assert_called_once_with("x", "post-abc12", {"anime"})
    calls.list_group_paths.assert_awaited_once_with(session)
    assert view.reference is not None
    assert view.reference.content_html == "<p>html</p>"


async def test_reference_post_without_text(service: ModmailService, calls: Calls) -> None:
    post = _reported_post(text=None, text_html=None)
    calls.get_team_conversation.return_value = (_referring(post=post), USER)

    view = await service.conversation(HOLDER, "convslug")

    assert view.reference is not None
    assert view.reference.item_visible
    assert view.reference.content_html is None
    calls.render_markdown.assert_not_called()


async def test_reference_comment(service: ModmailService, calls: Calls) -> None:
    comment = _reported_comment(text_html="<p>c</p>", removed_at=AT, removed_by_id=2)
    calls.get_team_conversation.return_value = (_referring(comment=comment), USER)
    holder = _holder(Grant.MODMAIL, Grant.COMMENT_REMOVE)

    view = await service.conversation(holder, "convslug")

    assert view.reference == Reference(
        "comment",
        post=comment.post,
        comment=comment,
        item_visible=True,
        post_visible=True,
        content_html="<p>c</p>",
    )


async def test_reference_comment_on_hidden_post(service: ModmailService, calls: Calls) -> None:
    comment = _reported_comment(text_html="<p>c</p>")
    comment.post.removed_at = AT
    calls.get_team_conversation.return_value = (_referring(comment=comment), USER)

    view = await service.conversation(HOLDER, "convslug")

    assert view.reference is not None
    assert view.reference.item_visible
    assert not view.reference.post_visible


@pytest.mark.parametrize(
    ("values", "active"),
    [
        ({"expires_at": None}, True),
        ({"expires_at": datetime(2999, 1, 1, tzinfo=UTC)}, True),
        ({"expires_at": datetime(2026, 1, 1, tzinfo=UTC)}, False),
        ({"expires_at": None, "lifted_at": datetime(2026, 1, 1, tzinfo=UTC)}, False),
    ],
)
async def test_reference_ban(
    service: ModmailService, calls: Calls, values: dict[str, object], active: bool
) -> None:
    ban = Ban(id=4, user_id=7, banned_by_id=9, created_at=AT, **values)
    calls.get_team_conversation.return_value = (_referring(ban=ban), USER)

    view = await service.conversation(HOLDER, "convslug")

    assert view.reference == Reference("ban", ban=ban, ban_active=active)
    calls.render_markdown.assert_not_called()


async def test_reference_report_post(service: ModmailService, calls: Calls) -> None:
    post = _reported_post(text_html="<p>x</p>")
    report = _report(post=post)
    calls.get_team_conversation.return_value = (_referring(report=report), USER)

    view = await service.conversation(HOLDER, "convslug")

    assert view.reference == Reference(
        "report",
        post=post,
        item_visible=True,
        post_visible=True,
        content_html="<p>x</p>",
        report=report,
    )


async def test_reference_report_comment(service: ModmailService, calls: Calls) -> None:
    comment = _reported_comment(text_html="<p>c</p>")
    report = _report(comment=comment)
    calls.get_team_conversation.return_value = (_referring(report=report), USER)

    view = await service.conversation(HOLDER, "convslug")

    assert view.reference == Reference(
        "report",
        post=comment.post,
        comment=comment,
        item_visible=True,
        post_visible=True,
        content_html="<p>c</p>",
        report=report,
    )


async def test_reference_item_not_visible(service: ModmailService, calls: Calls) -> None:
    post = _reported_post(text_html="<p>x</p>", removed_at=AT, removed_by_id=2)
    calls.get_team_conversation.return_value = (_referring(post=post), USER)

    view = await service.conversation(HOLDER, "convslug")

    assert view.reference == Reference("post", post=post)
    calls.render_markdown.assert_not_called()


@pytest.mark.parametrize(
    ("holder", "visible"),
    [
        (_holder(Grant.MODMAIL, Grant.POST_REMOVE), False),
        (_holder(is_admin=True), True),
    ],
)
async def test_reference_item_deleted(
    service: ModmailService, calls: Calls, holder: Viewer, visible: bool
) -> None:
    post = _reported_post(text_html="<p>x</p>", deleted_at=AT, admin_deleted=True)
    calls.get_team_conversation.return_value = (_referring(post=post), USER)

    view = await service.conversation(holder, "convslug")

    assert view.reference is not None
    assert view.reference.item_visible is visible
    assert view.reference.post_visible is visible
    assert view.reference.content_html == ("<p>x</p>" if visible else None)


async def test_reference_item_purged(service: ModmailService, calls: Calls) -> None:
    post = _reported_post(title=None, text=None, text_html=None, deleted_at=AT)
    calls.get_team_conversation.return_value = (_referring(post=post), USER)

    view = await service.conversation(_holder(is_admin=True), "convslug")

    assert view.reference == Reference("post", post=post)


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
            author_id=HOLDER.id,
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
            user_id=USER.id,
            creator_id=HOLDER.id,
            subject="Hello",
            state=TeamState.IN_PROGRESS,
            at=ANY,
        ),
        call.create_message(
            session,
            conversation=conversation,
            author_id=HOLDER.id,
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
    calls.get_user_by_username.return_value = HOLDER_USER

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
    calls.list_team_conversations.return_value = (rows, "convslug", "prevslug")

    page = await service.inbox(HOLDER, TeamState.ARCHIVED, None, "beforesl")

    assert page == TeamInboxPage(rows, "convslug", "prevslug")
    calls.list_team_conversations.assert_awaited_once_with(
        session,
        holder_id=HOLDER.id,
        state=TeamState.ARCHIVED,
        limit=TEAM_CONVERSATIONS_PER_PAGE,
        after=None,
        before="beforesl",
    )


async def test_unread_count_passthrough(
    service: ModmailService, session: MagicMock, calls: Calls
) -> None:
    calls.count_unread_team_conversations.return_value = 2

    assert await service.unread_count(HOLDER) == 2
    calls.count_unread_team_conversations.assert_awaited_once_with(session, HOLDER.id)


# replying to a reporter


@pytest.mark.parametrize("kind", [TeamKind.TEAM, TeamKind.TEAM_NAMED])
async def test_reply_to_report(
    service: ModmailService, session: MagicMock, calls: Calls, kind: TeamKind
) -> None:
    report = _report(text="spam")
    calls.get_report.return_value = report
    order = MagicMock()
    for name in (
        "get_report",
        "create_team_conversation",
        "create_message",
        "mark_team_read",
        "record_audit_event",
    ):
        order.attach_mock(getattr(calls, name), name)
    order.attach_mock(session.commit, "commit")

    conversation = await _reply_to_report(service, text="Thanks\r\n", kind=kind)

    assert conversation is calls.create_team_conversation.return_value
    lead_in = "About your report of [this post](/~anime/abc12/title):\n\nThanks"
    assert order.mock_calls == [
        call.get_report(session, "rep12345", lock=True),
        call.create_team_conversation(
            session,
            user_id=REPORTER.id,
            creator_id=REPORT_HOLDER.id,
            subject=REPORT_REPLY_SUBJECT,
            state=TeamState.IN_PROGRESS,
            at=ANY,
            report_id=31,
        ),
        call.create_message(
            session,
            conversation=conversation,
            author_id=REPORT_HOLDER.id,
            text=lead_in,
            at=ANY,
            team_kind=kind,
        ),
        call.mark_team_read(session, conversation_id=3, user_id=REPORT_HOLDER.id, at=ANY),
        call.record_audit_event(
            session,
            action=AuditAction.MODMAIL_SENT,
            origin=ORIGIN,
            actor_id=REPORT_HOLDER.id,
            target_user_id=REPORTER.id,
            details={"conversation_id": 3, "kind": kind},
        ),
        call.commit(),
    ]
    assert REPORT_REPLY_SUBJECT == "About your report"
    at = calls.create_team_conversation.call_args.kwargs["at"]
    assert at.tzinfo is not None
    assert report.reporter_revealed_at == at
    # the report stays open
    assert report.closed_at is None and report.outcome is None
    calls.render_markdown.assert_called_once_with(lead_in, "message-msgslug1", {"anime"})
    assert calls.create_message.return_value.text_html == "<p>html</p>"


async def test_reply_comment_report_lead_in(service: ModmailService, calls: Calls) -> None:
    calls.get_report.return_value = _report(comment=_reported_comment())

    await _reply_to_report(service)

    assert calls.create_message.call_args.kwargs["text"] == (
        "About your report of [this comment](/~anime/abc12/title#comment-k3x9qa):\n\nThanks"
    )


async def test_reply_twice_keeps_revealed_at(service: ModmailService, calls: Calls) -> None:
    report = _report(reporter_revealed_at=AT)
    calls.get_report.return_value = report

    await _reply_to_report(service)

    assert report.reporter_revealed_at == AT
    calls.create_team_conversation.assert_awaited_once()


@pytest.mark.parametrize(
    "actor", [_holder(Grant.MODMAIL), _holder(Grant.REPORTS), _holder(Grant.POST_REMOVE)]
)
async def test_reply_needs_both_grants(
    service: ModmailService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    with pytest.raises(NotAllowed):
        await service.report_reply_target(actor, "rep12345")
    with pytest.raises(NotAllowed):
        await _reply_to_report(service, actor=actor)

    calls.get_report.assert_not_called()
    session.commit.assert_not_called()


async def test_reply_deleted_reporter(
    service: ModmailService, session: MagicMock, calls: Calls
) -> None:
    calls.get_report.return_value = _report(reporter=DELETED)

    with pytest.raises(NotAllowed):
        await _reply_to_report(service)

    calls.create_team_conversation.assert_not_called()
    session.commit.assert_not_called()


async def test_reply_own_report(service: ModmailService, session: MagicMock, calls: Calls) -> None:
    calls.get_report.return_value = _report(reporter=User(id=REPORT_HOLDER.id, username="Mod"))

    with pytest.raises(NotAllowed):
        await _reply_to_report(service)

    calls.create_team_conversation.assert_not_called()
    session.commit.assert_not_called()


async def test_reply_own_item_allowed(service: ModmailService, calls: Calls) -> None:
    report = _report(post=_reported_post(user_id=REPORT_HOLDER.id))
    calls.get_report.return_value = report

    assert await service.report_reply_target(REPORT_HOLDER, "rep12345") is report
    calls.get_report.assert_awaited_once_with(ANY, "rep12345", lock=False)


@pytest.mark.parametrize(
    "report",
    [
        None,
        _report(post=_reported_post(removed_at=AT)),
        _report(comment=_reported_comment(removed_at=AT)),
        _report(post=_reported_post(deleted_at=AT)),
    ],
)
async def test_reply_unseen_item(
    service: ModmailService, session: MagicMock, calls: Calls, report: Report | None
) -> None:
    calls.get_report.return_value = report

    with pytest.raises(ReportNotFound):
        await service.report_reply_target(REPORT_HOLDER, "rep12345")
    with pytest.raises(ReportNotFound):
        await _reply_to_report(service)

    calls.create_team_conversation.assert_not_called()
    session.commit.assert_not_called()


async def test_reply_removed_item_seen_with_grant(service: ModmailService, calls: Calls) -> None:
    report = _report(comment=_reported_comment(removed_at=AT))
    calls.get_report.return_value = report
    actor = _holder(Grant.MODMAIL, Grant.REPORTS, Grant.COMMENT_REMOVE)

    assert await service.report_reply_target(actor, "rep12345") is report


async def test_reply_note_kind_refused(
    service: ModmailService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ValueError, match="private_note"):
        await _reply_to_report(service, kind=TeamKind.PRIVATE_NOTE)

    calls.create_team_conversation.assert_not_called()
    session.commit.assert_not_called()


async def test_reply_blank(service: ModmailService, session: MagicMock, calls: Calls) -> None:
    report = _report()
    calls.get_report.return_value = report

    with pytest.raises(TeamMessageInvalid) as info:
        await _reply_to_report(service, text=" \n ", kind=TeamKind.TEAM_NAMED)

    assert info.value.values == {"text": "", "kind": "team_named"}
    assert info.value.errors == {"text": BLANK_TEXT}
    assert report.reporter_revealed_at is None
    calls.create_team_conversation.assert_not_called()
    session.commit.assert_not_called()


async def test_reply_too_long(service: ModmailService, session: MagicMock, calls: Calls) -> None:
    # the lead-in counts toward the limit
    text = "x" * (TEXT_MAX_LENGTH - 10)

    with pytest.raises(TeamMessageInvalid) as info:
        await _reply_to_report(service, text=text)

    assert info.value.values == {"text": text, "kind": "team"}
    assert "text" in info.value.errors
    calls.create_team_conversation.assert_not_called()
    session.commit.assert_not_called()
