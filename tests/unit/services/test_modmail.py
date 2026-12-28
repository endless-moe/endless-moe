from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY, MagicMock, call

import pytest

from endless_moe.data.conversations import ConversationNotFound, TeamInboxRow
from endless_moe.data.reports import ReportNotFound
from endless_moe.data.users import UserNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import Ban, Comment, Conversation, Message, Post, Report, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.conversation import TeamKind, TeamState
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services import modmail as modmail_module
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
from tests.unit.builders import UserFields, make_comment, make_post, make_user, make_viewer
from tests.unit.mocks import patch_calls

HOLDER_ID = 9
HOLDER = make_viewer(Grant.MODMAIL, id=HOLDER_ID)
REPORT_HOLDER = make_viewer(Grant.MODMAIL, Grant.REPORTS, id=HOLDER_ID)
ADMIN = make_viewer(id=HOLDER_ID, is_admin=True)
ORIGIN = Origin(ip="203.0.113.5", user_agent="Browser")
AT = datetime(2026, 11, 20, 12, tzinfo=UTC)
TOO_LONG = "Text may not exceed 50000 characters."

type Operation = Callable[[ModmailService, Viewer], Awaitable[object]]


def _user() -> User:
    """Return the user the team writes to, who also wrote the reported items."""
    return make_user(id=7, username="MyUser")


def _deleted_user() -> User:
    return make_user(id=8, username=None, deleted_at=AT)


def _conversation(**values: Any) -> Conversation:
    """Return an In progress team conversation, about an item, ban or report only if given one."""
    defaults: dict[str, Any] = {
        "id": 3,
        "slug": "convslug",
        "subject": "Hello",
        "team_state": TeamState.IN_PROGRESS,
        "post": None,
        "comment": None,
        "ban": None,
        "report": None,
    }
    return Conversation(**(defaults | values))


def _message(slug: str, author: User, **values: Any) -> Message:
    return Message(
        id=5,
        slug=slug,
        conversation_id=3,
        author=author,
        author_id=author.id,
        text="hi",
        text_html=f"<p>{slug}</p>",
        created_at=AT,
        **values,
    )


def _post(**values: Any) -> Post:
    defaults: dict[str, Any] = {
        "id": 3,
        "slug": "abc12",
        "title": "Title",
        "text": "x",
        "user": _user(),
    }
    return make_post(**(defaults | values))


def _comment(**values: Any) -> Comment:
    defaults: dict[str, Any] = {
        "id": 11,
        "slug": "k3x9qa",
        "text": "x",
        "post": _post(),
        "user": _user(),
    }
    return make_comment(**(defaults | values))


def _report(**values: Any) -> Report:
    """Return report 31 by Reporter on `post` or `comment`; the item and reporter ids follow."""
    post, comment = values.get("post"), values.get("comment")
    reporter = values.get("reporter") or make_user(id=21, username="Reporter")
    defaults: dict[str, Any] = {
        "id": 31,
        "slug": "rep12345",
        "reporter": reporter,
        "reporter_id": reporter.id,
        "post": None,
        "post_id": post.id if post else None,
        "comment": None,
        "comment_id": comment.id if comment else None,
        "reporter_revealed_at": None,
    }
    return Report(**(defaults | values))


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        modmail_module,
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
    calls.get_user_by_username.return_value = _user()
    calls.create_team_conversation.return_value = _conversation()
    calls.create_message.return_value = _message("msgslug1", make_user(id=HOLDER_ID))
    calls.get_team_conversation.return_value = (_conversation(), _user())
    calls.list_messages.return_value = []
    calls.mark_team_read.return_value = None
    calls.list_team_conversations.return_value = ([], None, None)
    calls.count_unread_team_conversations.return_value = 0
    calls.list_group_paths.return_value = {"anime"}
    calls.render_markdown.return_value = "<p>html</p>"
    calls.record_audit_event.return_value = None
    calls.get_report.return_value = _report(post=_post())
    return calls


@pytest.fixture
def service(session: MagicMock) -> ModmailService:
    return ModmailService(session)


def _nothing_written(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.create_team_conversation.assert_not_called()
    calls.create_message.assert_not_called()
    calls.mark_team_read.assert_not_called()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_called()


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


REPORT_OPERATIONS: dict[str, Operation] = {
    "report_reply_target": lambda service, actor: service.report_reply_target(actor, "rep12345"),
    "reply_to_report": lambda service, actor: _reply_to_report(service, actor=actor),
}
OPERATIONS: dict[str, Operation] = {
    "inbox": lambda service, actor: service.inbox(actor, TeamState.NEW, None, None),
    "unread_count": lambda service, actor: service.unread_count(actor),
    "conversation": lambda service, actor: service.conversation(actor, "convslug"),
    "reply": lambda service, actor: _reply(service, actor=actor),
    "set_archived": lambda service, actor: service.set_archived(
        actor=actor, slug="convslug", archived=True
    ),
    "compose_target": lambda service, actor: service.compose_target(actor, "MyUser"),
    "start": lambda service, actor: _start(service, actor=actor),
    **REPORT_OPERATIONS,
}


@pytest.mark.parametrize("operation", OPERATIONS.values(), ids=OPERATIONS)
async def test_operations_need_grant(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace, operation: Operation
) -> None:
    with pytest.raises(NotAllowed):
        await operation(service, make_viewer(Grant.POST_REMOVE, id=HOLDER_ID))

    for mock in vars(calls).values():
        mock.assert_not_called()
    session.commit.assert_not_called()


@pytest.mark.parametrize("operation", OPERATIONS.values(), ids=OPERATIONS)
@pytest.mark.parametrize(
    "actor", [ADMIN, make_viewer(Grant.ALL, id=HOLDER_ID)], ids=["admin", "all"]
)
@pytest.mark.usefixtures("calls")
async def test_operations_allowed(
    service: ModmailService, actor: Viewer, operation: Operation
) -> None:
    await operation(service, actor)


async def test_conversation(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace
) -> None:
    conversation, user = calls.get_team_conversation.return_value
    holder = make_user(id=HOLDER_ID, username="Mod")
    other_holder = make_user(id=11, username="Mod")
    calls.list_messages.return_value = [
        _message("msgslug1", user),
        _message("msgslug2", holder, team_kind=TeamKind.TEAM),
        _message("msgslug3", other_holder, team_kind=TeamKind.PRIVATE_NOTE),
        _message("msgslug4", user, deleted_at=AT),
    ]
    order = MagicMock()
    order.attach_mock(calls.mark_team_read, "mark_team_read")
    order.attach_mock(session.commit, "commit")

    view = await service.conversation(HOLDER, "convslug")

    calls.get_team_conversation.assert_awaited_once_with(session, "convslug", with_reference=True)
    calls.list_messages.assert_awaited_once_with(session, 3)
    assert order.mock_calls == [
        call.mark_team_read(session, conversation_id=3, user_id=9, at=ANY),
        call.commit(),
    ]
    assert calls.mark_team_read.call_args.kwargs["at"].tzinfo is not None
    assert view.conversation is conversation
    assert view.user is user
    assert view.can_send
    assert view.reference is None
    assert view.messages == [
        TeamMessageView("msgslug1", AT, None, user, False, "<p>msgslug1</p>"),
        TeamMessageView("msgslug2", AT, TeamKind.TEAM, holder, False, "<p>msgslug2</p>"),
        TeamMessageView(
            "msgslug3", AT, TeamKind.PRIVATE_NOTE, other_holder, False, "<p>msgslug3</p>"
        ),
        TeamMessageView("msgslug4", AT, None, user, True, None),
    ]


async def test_conversation_unknown(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_team_conversation.return_value = None

    with pytest.raises(ConversationNotFound):
        await service.conversation(HOLDER, "convslug")

    calls.mark_team_read.assert_not_called()
    session.commit.assert_not_called()


async def test_conversation_user_deleted(service: ModmailService, calls: SimpleNamespace) -> None:
    calls.get_team_conversation.return_value = (_conversation(), _deleted_user())

    view = await service.conversation(HOLDER, "convslug")

    assert not view.can_send


@pytest.mark.parametrize(
    ("text", "text_html", "content_html", "renders"),
    [
        ("x", "<p>x</p>", "<p>x</p>", []),
        ("x", None, "<p>html</p>", [call("x", "post-abc12", {"anime"})]),
        (None, None, None, []),
    ],
    ids=["stored_html", "rendered_live", "without_text"],
)
async def test_reference_post(
    service: ModmailService,
    session: MagicMock,
    calls: SimpleNamespace,
    text: str | None,
    text_html: str | None,
    content_html: str | None,
    renders: list[Any],
) -> None:
    post = _post(text=text, text_html=text_html)
    calls.get_team_conversation.return_value = (_conversation(post=post), _user())

    view = await service.conversation(HOLDER, "convslug")

    assert view.reference == Reference(
        "post", post=post, item_visible=True, post_visible=True, content_html=content_html
    )
    assert calls.render_markdown.call_args_list == renders
    assert calls.list_group_paths.await_args_list == [call(session)] * len(renders)


@pytest.mark.parametrize(
    ("viewer", "post_values", "values", "post_visible"),
    [
        (
            make_viewer(Grant.MODMAIL, Grant.COMMENT_REMOVE, id=HOLDER_ID),
            {},
            {"removed_at": AT},
            True,
        ),
        (HOLDER, {"removed_at": AT}, {}, False),
    ],
    ids=["removed", "on_hidden_post"],
)
async def test_reference_comment(
    service: ModmailService,
    calls: SimpleNamespace,
    viewer: Viewer,
    post_values: dict[str, Any],
    values: dict[str, Any],
    post_visible: bool,
) -> None:
    post = _post(**post_values)
    comment = _comment(post=post, text_html="<p>c</p>", **values)
    calls.get_team_conversation.return_value = (_conversation(comment=comment), _user())

    view = await service.conversation(viewer, "convslug")

    assert view.reference == Reference(
        "comment",
        post=post,
        comment=comment,
        item_visible=True,
        post_visible=post_visible,
        content_html="<p>c</p>",
    )


@pytest.mark.parametrize(
    ("values", "active"),
    [
        ({"expires_at": None}, True),
        ({"expires_at": datetime(2999, 1, 1, tzinfo=UTC)}, True),
        ({"expires_at": datetime(2026, 1, 1, tzinfo=UTC)}, False),
        ({"expires_at": None, "lifted_at": datetime(2026, 1, 1, tzinfo=UTC)}, False),
    ],
    ids=["permanent", "running", "expired", "lifted"],
)
async def test_reference_ban(
    service: ModmailService, calls: SimpleNamespace, values: dict[str, Any], active: bool
) -> None:
    ban = Ban(id=4, user_id=7, banned_by_id=9, created_at=AT, **values)
    calls.get_team_conversation.return_value = (_conversation(ban=ban), _user())

    view = await service.conversation(HOLDER, "convslug")

    assert view.reference == Reference("ban", ban=ban, ban_active=active)
    calls.render_markdown.assert_not_called()


async def test_reference_report_post(service: ModmailService, calls: SimpleNamespace) -> None:
    post = _post(text_html="<p>x</p>")
    report = _report(post=post)
    calls.get_team_conversation.return_value = (_conversation(report=report), _user())

    view = await service.conversation(HOLDER, "convslug")

    assert view.reference == Reference(
        "report",
        post=post,
        item_visible=True,
        post_visible=True,
        content_html="<p>x</p>",
        report=report,
    )


async def test_reference_report_comment(service: ModmailService, calls: SimpleNamespace) -> None:
    comment = _comment(text_html="<p>c</p>")
    report = _report(comment=comment)
    calls.get_team_conversation.return_value = (_conversation(report=report), _user())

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


@pytest.mark.parametrize(
    ("viewer", "values"),
    [
        (HOLDER, {"text_html": "<p>x</p>", "removed_at": AT}),
        (
            make_viewer(Grant.MODMAIL, Grant.POST_REMOVE, id=HOLDER_ID),
            {"text_html": "<p>x</p>", "deleted_at": AT, "admin_deleted": True},
        ),
        (ADMIN, {"title": None, "text": None, "text_html": None, "deleted_at": AT}),
    ],
    ids=["removed", "deleted", "purged"],
)
async def test_reference_not_visible(
    service: ModmailService, calls: SimpleNamespace, viewer: Viewer, values: dict[str, Any]
) -> None:
    post = _post(**values)
    calls.get_team_conversation.return_value = (_conversation(post=post), _user())

    view = await service.conversation(viewer, "convslug")

    assert view.reference == Reference(
        "post", post=post, item_visible=False, post_visible=False, content_html=None
    )
    calls.render_markdown.assert_not_called()


async def test_reference_deleted_for_admin(service: ModmailService, calls: SimpleNamespace) -> None:
    post = _post(text_html="<p>x</p>", deleted_at=AT, admin_deleted=True)
    calls.get_team_conversation.return_value = (_conversation(post=post), _user())

    view = await service.conversation(ADMIN, "convslug")

    assert view.reference == Reference(
        "post", post=post, item_visible=True, post_visible=True, content_html="<p>x</p>"
    )


@pytest.mark.parametrize(
    ("kind", "before", "after"),
    [
        (TeamKind.TEAM, TeamState.IN_PROGRESS, TeamState.IN_PROGRESS),
        (TeamKind.TEAM_NAMED, TeamState.IN_PROGRESS, TeamState.IN_PROGRESS),
        (TeamKind.PRIVATE_NOTE, TeamState.IN_PROGRESS, TeamState.IN_PROGRESS),
        (TeamKind.TEAM, TeamState.NEW, TeamState.IN_PROGRESS),
        (TeamKind.TEAM_NAMED, TeamState.NEW, TeamState.IN_PROGRESS),
        (TeamKind.PRIVATE_NOTE, TeamState.NEW, TeamState.NEW),
        (TeamKind.TEAM, TeamState.ARCHIVED, TeamState.ARCHIVED),
    ],
)
async def test_team_reply(
    service: ModmailService,
    session: MagicMock,
    calls: SimpleNamespace,
    kind: TeamKind,
    before: TeamState,
    after: TeamState,
) -> None:
    conversation = _conversation(team_state=before)
    calls.get_team_conversation.return_value = (conversation, _user())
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
            author_id=9,
            text="one\ntwo",
            at=ANY,
            team_kind=kind,
        ),
        call.mark_team_read(session, conversation_id=3, user_id=9, at=ANY),
        call.record_audit_event(
            session,
            action=AuditAction.MODMAIL_SENT,
            origin=ORIGIN,
            actor_id=9,
            target_user_id=7,
            details={"conversation_id": 3, "kind": kind},
        ),
        call.commit(),
    ]
    at = calls.create_message.call_args.kwargs["at"]
    assert at.tzinfo is not None
    assert calls.mark_team_read.call_args.kwargs["at"] == at
    calls.render_markdown.assert_called_once_with("one\ntwo", "message-msgslug1", {"anime"})
    assert message.text_html == "<p>html</p>"
    assert conversation.team_state == after


async def test_team_reply_unknown(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_team_conversation.return_value = None

    with pytest.raises(ConversationNotFound):
        await _reply(service)

    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("text", "kind", "values", "error"),
    [
        (" \r\n ", TeamKind.PRIVATE_NOTE, {"text": "", "kind": "private_note"}, BLANK_TEXT),
        (
            "x" * (TEXT_MAX_LENGTH + 1),
            TeamKind.TEAM_NAMED,
            {"text": "x" * (TEXT_MAX_LENGTH + 1), "kind": "team_named"},
            TOO_LONG,
        ),
    ],
    ids=["blank", "too_long"],
)
async def test_team_reply_invalid(
    service: ModmailService,
    session: MagicMock,
    calls: SimpleNamespace,
    text: str,
    kind: TeamKind,
    values: dict[str, str],
    error: str,
) -> None:
    with pytest.raises(TeamMessageInvalid) as info:
        await _reply(service, text=text, kind=kind)

    assert info.value.values == values
    assert info.value.errors == {"text": error}
    _nothing_written(session, calls)


@pytest.mark.parametrize("kind", list(TeamKind))
async def test_team_reply_user_deleted(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace, kind: TeamKind
) -> None:
    calls.get_team_conversation.return_value = (_conversation(), _deleted_user())

    with pytest.raises(NotAllowed):
        await _reply(service, kind=kind)

    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("before", "archived", "after"),
    [
        (TeamState.NEW, True, TeamState.ARCHIVED),
        (TeamState.IN_PROGRESS, True, TeamState.ARCHIVED),
        (TeamState.ARCHIVED, False, TeamState.IN_PROGRESS),
    ],
    ids=["archive_new", "archive_in_progress", "unarchive"],
)
async def test_set_archived(
    service: ModmailService,
    session: MagicMock,
    calls: SimpleNamespace,
    before: TeamState,
    archived: bool,
    after: TeamState,
) -> None:
    conversation = _conversation(team_state=before)
    calls.get_team_conversation.return_value = (conversation, _user())

    result = await service.set_archived(actor=HOLDER, slug="convslug", archived=archived)

    assert result is conversation
    assert conversation.team_state == after
    calls.get_team_conversation.assert_awaited_once_with(session, "convslug", lock=True)
    session.commit.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("state", "archived"),
    [(TeamState.ARCHIVED, True), (TeamState.NEW, False), (TeamState.IN_PROGRESS, False)],
    ids=["archive_twice", "unarchive_new", "unarchive_in_progress"],
)
async def test_set_archived_unchanged(
    service: ModmailService,
    session: MagicMock,
    calls: SimpleNamespace,
    state: TeamState,
    archived: bool,
) -> None:
    conversation = _conversation(team_state=state)
    calls.get_team_conversation.return_value = (conversation, _user())

    result = await service.set_archived(actor=HOLDER, slug="convslug", archived=archived)

    assert result is conversation
    assert conversation.team_state == state
    session.commit.assert_not_called()


async def test_set_archived_unknown(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_team_conversation.return_value = None

    with pytest.raises(ConversationNotFound):
        await service.set_archived(actor=HOLDER, slug="convslug", archived=True)

    session.commit.assert_not_called()


@pytest.mark.parametrize("kind", [TeamKind.TEAM, TeamKind.TEAM_NAMED])
async def test_start(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace, kind: TeamKind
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
            user_id=7,
            creator_id=9,
            subject="Hello",
            state=TeamState.IN_PROGRESS,
            at=ANY,
        ),
        call.create_message(
            session,
            conversation=conversation,
            author_id=9,
            text="one\ntwo",
            at=ANY,
            team_kind=kind,
        ),
        call.mark_team_read(session, conversation_id=3, user_id=9, at=ANY),
        call.record_audit_event(
            session,
            action=AuditAction.MODMAIL_SENT,
            origin=ORIGIN,
            actor_id=9,
            target_user_id=7,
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
    service: ModmailService, session: MagicMock, calls: SimpleNamespace
) -> None:
    with pytest.raises(ValueError, match="private_note"):
        await _start(service, kind=TeamKind.PRIVATE_NOTE)

    _nothing_written(session, calls)


async def test_start_self(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_user_by_username.return_value = make_user(id=HOLDER_ID, username="Mod")

    with pytest.raises(NotAllowed):
        await _start(service, username="Mod")

    _nothing_written(session, calls)


async def test_start_unknown_user(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await _start(service, username="gone")

    _nothing_written(session, calls)


async def test_start_deleted_user(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_user_by_username.return_value = _deleted_user()

    with pytest.raises(UserNotFound):
        await _start(service, username="gone")

    _nothing_written(session, calls)


async def test_start_invalid(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace
) -> None:
    with pytest.raises(TeamConversationInvalid) as info:
        await _start(service, subject="   ", text=" ", kind=TeamKind.TEAM_NAMED)

    assert info.value.recipient is calls.get_user_by_username.return_value
    assert info.value.values == {"subject": "", "text": "", "kind": "team_named"}
    assert info.value.errors == {"subject": "Subjects can't be blank.", "text": BLANK_TEXT}
    _nothing_written(session, calls)


async def test_compose_target(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace
) -> None:
    user = calls.get_user_by_username.return_value

    assert await service.compose_target(HOLDER, "myuser") is user

    calls.get_user_by_username.assert_awaited_once_with(session, "myuser")


async def test_inbox_passthrough(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace
) -> None:
    rows = [TeamInboxRow(_conversation(), _user(), unread=True)]
    calls.list_team_conversations.return_value = (rows, "convslug", "prevslug")

    page = await service.inbox(HOLDER, TeamState.ARCHIVED, None, "beforesl")

    assert page == TeamInboxPage(rows, "convslug", "prevslug")
    calls.list_team_conversations.assert_awaited_once_with(
        session,
        holder_id=9,
        state=TeamState.ARCHIVED,
        limit=TEAM_CONVERSATIONS_PER_PAGE,
        after=None,
        before="beforesl",
    )


async def test_unread_count_passthrough(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.count_unread_team_conversations.return_value = 2

    assert await service.unread_count(HOLDER) == 2
    calls.count_unread_team_conversations.assert_awaited_once_with(session, 9)


# replying to a reporter


@pytest.mark.parametrize("kind", [TeamKind.TEAM, TeamKind.TEAM_NAMED])
async def test_reply_to_report(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace, kind: TeamKind
) -> None:
    report = calls.get_report.return_value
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
            user_id=21,
            creator_id=9,
            subject=REPORT_REPLY_SUBJECT,
            state=TeamState.IN_PROGRESS,
            at=ANY,
            report_id=31,
        ),
        call.create_message(
            session,
            conversation=conversation,
            author_id=9,
            text=lead_in,
            at=ANY,
            team_kind=kind,
        ),
        call.mark_team_read(session, conversation_id=3, user_id=9, at=ANY),
        call.record_audit_event(
            session,
            action=AuditAction.MODMAIL_SENT,
            origin=ORIGIN,
            actor_id=9,
            target_user_id=21,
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


async def test_reply_comment_report_lead_in(
    service: ModmailService, calls: SimpleNamespace
) -> None:
    calls.get_report.return_value = _report(comment=_comment())

    await _reply_to_report(service)

    assert calls.create_message.call_args.kwargs["text"] == (
        "About your report of [this comment](/~anime/abc12/title#comment-k3x9qa):\n\nThanks"
    )


async def test_reply_twice_keeps_revealed_at(
    service: ModmailService, calls: SimpleNamespace
) -> None:
    report = _report(post=_post(), reporter_revealed_at=AT)
    calls.get_report.return_value = report

    await _reply_to_report(service)

    assert report.reporter_revealed_at == AT
    calls.create_team_conversation.assert_awaited_once()


@pytest.mark.parametrize("operation", REPORT_OPERATIONS.values(), ids=REPORT_OPERATIONS)
@pytest.mark.parametrize("grant", [Grant.MODMAIL, Grant.REPORTS])
async def test_reply_needs_both_grants(
    service: ModmailService,
    session: MagicMock,
    calls: SimpleNamespace,
    grant: Grant,
    operation: Operation,
) -> None:
    with pytest.raises(NotAllowed):
        await operation(service, make_viewer(grant, id=HOLDER_ID))

    calls.get_report.assert_not_called()
    session.commit.assert_not_called()


@pytest.mark.parametrize(
    "reporter",
    [{"id": 21, "username": None, "deleted_at": AT}, {"id": HOLDER_ID}],
    ids=["deleted", "self"],
)
async def test_reply_reporter_refused(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace, reporter: UserFields
) -> None:
    calls.get_report.return_value = _report(post=_post(), reporter=make_user(**reporter))

    with pytest.raises(NotAllowed):
        await _reply_to_report(service)

    _nothing_written(session, calls)


async def test_reply_own_item_allowed(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace
) -> None:
    report = _report(post=_post(user=make_user(id=HOLDER_ID)))
    calls.get_report.return_value = report

    assert await service.report_reply_target(REPORT_HOLDER, "rep12345") is report

    calls.get_report.assert_awaited_once_with(session, "rep12345", lock=False)


@pytest.mark.parametrize("operation", REPORT_OPERATIONS.values(), ids=REPORT_OPERATIONS)
async def test_reply_unknown_report(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace, operation: Operation
) -> None:
    calls.get_report.return_value = None

    with pytest.raises(ReportNotFound):
        await operation(service, REPORT_HOLDER)

    _nothing_written(session, calls)


@pytest.mark.parametrize("operation", REPORT_OPERATIONS.values(), ids=REPORT_OPERATIONS)
@pytest.mark.parametrize("hidden", ["removed_at", "deleted_at"])
async def test_reply_unseen_post(
    service: ModmailService,
    session: MagicMock,
    calls: SimpleNamespace,
    hidden: str,
    operation: Operation,
) -> None:
    calls.get_report.return_value = _report(post=_post(**{hidden: AT}))

    with pytest.raises(ReportNotFound):
        await operation(service, REPORT_HOLDER)

    _nothing_written(session, calls)


@pytest.mark.parametrize("operation", REPORT_OPERATIONS.values(), ids=REPORT_OPERATIONS)
async def test_reply_unseen_comment(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace, operation: Operation
) -> None:
    # on a visible post
    calls.get_report.return_value = _report(comment=_comment(removed_at=AT))

    with pytest.raises(ReportNotFound):
        await operation(service, REPORT_HOLDER)

    _nothing_written(session, calls)


async def test_reply_removed_item_seen_with_grant(
    service: ModmailService, calls: SimpleNamespace
) -> None:
    report = _report(comment=_comment(removed_at=AT))
    calls.get_report.return_value = report
    actor = make_viewer(Grant.MODMAIL, Grant.REPORTS, Grant.COMMENT_REMOVE, id=HOLDER_ID)

    assert await service.report_reply_target(actor, "rep12345") is report


async def test_reply_note_kind_refused(
    service: ModmailService, session: MagicMock, calls: SimpleNamespace
) -> None:
    with pytest.raises(ValueError, match="private_note"):
        await _reply_to_report(service, kind=TeamKind.PRIVATE_NOTE)

    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("text", "kind", "values", "error"),
    [
        (" \n ", TeamKind.TEAM_NAMED, {"text": "", "kind": "team_named"}, BLANK_TEXT),
        # the lead-in counts toward the limit
        (
            "x" * (TEXT_MAX_LENGTH - 10),
            TeamKind.TEAM,
            {"text": "x" * (TEXT_MAX_LENGTH - 10), "kind": "team"},
            TOO_LONG,
        ),
    ],
    ids=["blank", "too_long"],
)
async def test_reply_to_report_invalid(
    service: ModmailService,
    session: MagicMock,
    calls: SimpleNamespace,
    text: str,
    kind: TeamKind,
    values: dict[str, str],
    error: str,
) -> None:
    report = calls.get_report.return_value

    with pytest.raises(TeamMessageInvalid) as info:
        await _reply_to_report(service, text=text, kind=kind)

    assert info.value.values == values
    assert info.value.errors == {"text": error}
    assert report.reporter_revealed_at is None
    _nothing_written(session, calls)
