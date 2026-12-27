from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY, MagicMock, call

import pytest
from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError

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
    Message,
    Post,
    User,
)
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.conversation import TeamKind, TeamState
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services import conversations as conversations_module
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
from tests.unit.builders import UserFields, make_comment, make_post, make_user, make_viewer
from tests.unit.mocks import patch_calls, unique_violation

USER_ID = 7
OTHER_ID = 8
VIEWER = make_viewer(id=USER_ID)
BANNED = make_viewer(id=USER_ID, banned=True)
ORIGIN = Origin(ip="203.0.113.5", user_agent="Browser")
LIMIT_KEY = rate_limit_key("conversation", "7")
AT = datetime(2026, 11, 20, 12, tzinfo=UTC)
CONTROL_CHARACTER = "Text can't contain control characters other than tabs and line breaks."

type Found = tuple[Conversation, ConversationParticipant, User | None]


def _user() -> User:
    """Return the account behind `VIEWER` and `BANNED`."""
    return make_user(id=USER_ID, username="MyUser")


def _other() -> User:
    return make_user(id=OTHER_ID, username="Other")


def _deleted_user() -> User:
    return make_user(id=9, username=None, deleted_at=AT)


def _conversation(**values: Any) -> Conversation:
    return Conversation(**{"id": 3, "slug": "convslug", "subject": "Hello", **values})


def _found(other: User | None, **values: Any) -> Found:
    """Return what `get_conversation` finds: a conversation of `VIEWER`'s with `values`."""
    participant = ConversationParticipant(id=4, conversation_id=3, user_id=USER_ID)
    return _conversation(**values), participant, other


def _message(slug: str, author: User, **values: Any) -> Message:
    return Message(
        id=5,
        slug=slug,
        conversation_id=3,
        author=author,
        author_id=author.id,
        text="hi",
        created_at=AT,
        **values,
    )


def _post(**values: Any) -> Post:
    """Return post 30 by `VIEWER`."""
    return make_post(**{"id": 30, "slug": "pst12", "title": "Title", "user": _user(), **values})


def _comment(**values: Any) -> Comment:
    """Return comment 40 by `VIEWER`."""
    return make_comment(**{"id": 40, "slug": "cmt123", "user": _user(), **values})


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        conversations_module,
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
    calls.get_user_by_username.return_value = _other()
    calls.attempt_count.return_value = 0
    calls.count_attempt.return_value = 1
    calls.retry_after.return_value = timedelta(minutes=20)
    calls.create_conversation.return_value = _conversation()
    calls.create_message.return_value = _message("msgslug1", _user())
    calls.create_team_conversation.return_value = _conversation(team_state=TeamState.NEW)
    calls.get_conversation.return_value = _found(_other())
    calls.list_messages.return_value = []
    calls.lock_message.return_value = _message("msgslug1", _user())
    calls.list_conversations.return_value = ([], None, None)
    calls.count_unread_conversations.return_value = 0
    calls.list_group_paths.return_value = {"anime"}
    calls.render_markdown.return_value = "<p>html</p>"
    calls.record_audit_event.return_value = None
    calls.get_post.return_value = _post(removed_at=AT)
    calls.get_comment.return_value = _comment(removed_at=AT)
    calls.appeal_conversation_slug.return_value = None
    return calls


@pytest.fixture
def settings() -> Settings:
    return Settings(database_url="", redis_url="")


@pytest.fixture
def service(session: MagicMock, redis: Redis, settings: Settings) -> ConversationService:
    return ConversationService(session, redis, settings)


def _nothing_written(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.create_conversation.assert_not_called()
    calls.create_team_conversation.assert_not_called()
    calls.create_message.assert_not_called()
    calls.record_audit_event.assert_not_called()
    calls.count_attempt.assert_not_called()
    session.commit.assert_not_called()


async def _start(
    service: ConversationService,
    *,
    actor: Viewer = VIEWER,
    username: str = "Other",
    subject: str = "Hello",
    text: str = "hi",
) -> Conversation:
    return await service.start(
        actor=actor, username=username, subject=subject, text=text, origin=ORIGIN
    )


@pytest.mark.parametrize(
    ("sender", "recipient", "allowed"),
    [
        (VIEWER, {"id": OTHER_ID}, True),
        (VIEWER, {"id": USER_ID}, False),
        (VIEWER, {"id": OTHER_ID, "deleted_at": AT}, False),
        (BANNED, {"id": OTHER_ID}, False),
    ],
    ids=["other", "self", "deleted", "banned"],
)
def test_may_send(
    service: ConversationService, sender: Viewer, recipient: UserFields, allowed: bool
) -> None:
    assert service.may_send(sender, make_user(**recipient)) is allowed


async def test_compose_target(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    other = calls.get_user_by_username.return_value

    assert await service.compose_target(VIEWER, "other") is other

    calls.get_user_by_username.assert_awaited_once_with(session, "other")


async def test_compose_target_banned(service: ConversationService, calls: SimpleNamespace) -> None:
    with pytest.raises(Banned):
        await service.compose_target(BANNED, "other")

    calls.get_user_by_username.assert_not_awaited()


async def test_start(
    service: ConversationService, session: MagicMock, redis: Redis, calls: SimpleNamespace
) -> None:
    order = MagicMock()
    for name in (
        "get_user_by_username",
        "attempt_count",
        "create_conversation",
        "create_message",
        "record_audit_event",
        "count_attempt",
    ):
        order.attach_mock(getattr(calls, name), name)
    order.attach_mock(session.commit, "commit")

    conversation = await _start(service, subject="  Hello  ", text="one\r\ntwo\r\n")

    assert conversation is calls.create_conversation.return_value
    assert order.mock_calls == [
        call.get_user_by_username(session, "Other"),
        call.attempt_count(redis, LIMIT_KEY),
        call.create_conversation(
            session,
            creator_id=7,
            recipient=calls.get_user_by_username.return_value,
            subject="Hello",
            at=ANY,
        ),
        call.create_message(
            session, conversation=conversation, author_id=7, text="one\ntwo", at=ANY
        ),
        call.record_audit_event(
            session,
            action=AuditAction.CONVERSATION_STARTED,
            origin=ORIGIN,
            actor_id=7,
            target_user_id=8,
            details={"conversation_id": 3},
        ),
        call.commit(),
        call.count_attempt(redis, LIMIT_KEY),
    ]
    at = calls.create_conversation.call_args.kwargs["at"]
    assert at.tzinfo is not None
    assert calls.create_message.call_args.kwargs["at"] == at
    calls.list_group_paths.assert_awaited_once_with(session)
    calls.render_markdown.assert_called_once_with("one\ntwo", "message-msgslug1", {"anime"})
    assert calls.create_message.return_value.text_html == "<p>html</p>"


@pytest.mark.parametrize(
    ("subject", "text", "values", "errors"),
    [
        (
            "   ",
            " \r\n ",
            {"subject": "", "text": ""},
            {"subject": "Subjects can't be blank.", "text": "Messages can't be blank."},
        ),
        (
            "a" * 201,
            "body\r\n",
            {"subject": "a" * 201, "text": "body"},
            {"subject": "Subjects may not exceed 200 characters."},
        ),
        ("Hello", "a\x00b", {"subject": "Hello", "text": "a\x00b"}, {"text": CONTROL_CHARACTER}),
    ],
    ids=["blank", "subject_too_long", "text_control_character"],
)
async def test_start_invalid(
    service: ConversationService,
    session: MagicMock,
    calls: SimpleNamespace,
    subject: str,
    text: str,
    values: dict[str, str],
    errors: dict[str, str],
) -> None:
    with pytest.raises(ConversationInvalid) as info:
        await _start(service, subject=subject, text=text)

    assert info.value.recipient is calls.get_user_by_username.return_value
    assert info.value.values == values
    assert info.value.errors == errors
    _nothing_written(session, calls)


async def test_start_rate_limited(
    service: ConversationService,
    session: MagicMock,
    settings: Settings,
    redis: Redis,
    calls: SimpleNamespace,
) -> None:
    calls.attempt_count.return_value = settings.conversation_user_limit

    with pytest.raises(RateLimited) as info:
        # checked before the fields
        await _start(service, subject="")

    assert info.value.retry_after == timedelta(minutes=20)
    calls.retry_after.assert_awaited_once_with(redis, LIMIT_KEY)
    _nothing_written(session, calls)


async def test_start_self(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_user_by_username.return_value = _user()

    with pytest.raises(NotAllowed):
        await _start(service, username="MyUser")

    calls.attempt_count.assert_not_called()
    _nothing_written(session, calls)


async def test_start_unknown(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await _start(service, username="nobody")

    calls.attempt_count.assert_not_called()
    _nothing_written(session, calls)


async def test_start_banned(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    with pytest.raises(Banned):
        await _start(service, actor=BANNED)

    calls.get_user_by_username.assert_not_awaited()
    calls.attempt_count.assert_not_called()
    _nothing_written(session, calls)


@pytest.mark.parametrize("actor", [VIEWER, BANNED], ids=["user", "banned"])
async def test_start_with_team(
    service: ConversationService,
    session: MagicMock,
    redis: Redis,
    calls: SimpleNamespace,
    actor: Viewer,
) -> None:
    order = MagicMock()
    for name in (
        "attempt_count",
        "create_team_conversation",
        "create_message",
        "record_audit_event",
        "count_attempt",
    ):
        order.attach_mock(getattr(calls, name), name)
    order.attach_mock(session.commit, "commit")

    conversation = await service.start_with_team(
        actor=actor, subject="  Hello  ", text="one\r\ntwo\r\n", origin=ORIGIN
    )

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
            actor_id=7,
            details={"conversation_id": 3, "team": True},
        ),
        call.commit(),
        call.count_attempt(redis, LIMIT_KEY),
    ]
    at = calls.create_team_conversation.call_args.kwargs["at"]
    assert calls.create_message.call_args.kwargs["at"] == at
    calls.render_markdown.assert_called_once_with("one\ntwo", "message-msgslug1", {"anime"})
    assert calls.create_message.return_value.text_html == "<p>html</p>"
    calls.get_user_by_username.assert_not_called()


async def test_start_with_team_invalid(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    with pytest.raises(ConversationInvalid) as info:
        await service.start_with_team(actor=VIEWER, subject="   ", text="body\r\n", origin=ORIGIN)

    assert info.value.recipient is None
    assert info.value.values == {"subject": "", "text": "body"}
    assert info.value.errors == {"subject": "Subjects can't be blank."}
    _nothing_written(session, calls)


async def test_start_with_team_rate_limited(
    service: ConversationService,
    session: MagicMock,
    settings: Settings,
    redis: Redis,
    calls: SimpleNamespace,
) -> None:
    calls.attempt_count.return_value = settings.conversation_user_limit

    with pytest.raises(RateLimited) as info:
        # checked before the fields
        await service.start_with_team(actor=VIEWER, subject="", text="hi", origin=ORIGIN)

    assert info.value.retry_after == timedelta(minutes=20)
    calls.retry_after.assert_awaited_once_with(redis, LIMIT_KEY)
    _nothing_written(session, calls)


async def test_reply(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    conversation, _, _ = calls.get_conversation.return_value

    message = await service.reply(actor=VIEWER, slug="ConvSlug", text="one\r\n")

    assert message is calls.create_message.return_value
    calls.get_conversation.assert_awaited_once_with(session, slug="ConvSlug", user_id=7, lock=True)
    calls.create_message.assert_awaited_once_with(
        session, conversation=conversation, author_id=7, text="one", at=ANY
    )
    calls.render_markdown.assert_called_once_with("one", "message-msgslug1", {"anime"})
    assert message.text_html == "<p>html</p>"
    session.commit.assert_awaited_once_with()
    calls.record_audit_event.assert_not_called()
    calls.attempt_count.assert_not_called()
    calls.count_attempt.assert_not_called()


@pytest.mark.parametrize(
    ("actor", "before", "after"),
    [
        (VIEWER, TeamState.IN_PROGRESS, TeamState.IN_PROGRESS),
        (BANNED, TeamState.IN_PROGRESS, TeamState.IN_PROGRESS),
        (VIEWER, TeamState.ARCHIVED, TeamState.IN_PROGRESS),
        (VIEWER, TeamState.NEW, TeamState.NEW),
    ],
    ids=["in_progress", "banned", "archived", "new"],
)
async def test_reply_team(
    service: ConversationService,
    session: MagicMock,
    calls: SimpleNamespace,
    actor: Viewer,
    before: TeamState,
    after: TeamState,
) -> None:
    found = _found(None, team_state=before)
    calls.get_conversation.return_value = found

    await service.reply(actor=actor, slug="convslug", text="hi")

    calls.get_conversation.assert_awaited_once_with(session, slug="convslug", user_id=7, lock=True)
    # without a team kind
    calls.create_message.assert_awaited_once_with(
        session, conversation=found[0], author_id=7, text="hi", at=ANY
    )
    assert found[0].team_state == after
    session.commit.assert_awaited_once_with()


async def test_reply_not_participant(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_conversation.return_value = None

    with pytest.raises(ConversationNotFound):
        await service.reply(actor=VIEWER, slug="convslug", text="hi")

    _nothing_written(session, calls)


async def test_reply_banned(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    with pytest.raises(Banned):
        await service.reply(actor=BANNED, slug="convslug", text="hi")

    _nothing_written(session, calls)


async def test_reply_other_deleted(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_conversation.return_value = _found(_deleted_user())

    with pytest.raises(NotAllowed):
        await service.reply(actor=VIEWER, slug="convslug", text="hi")

    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("text", "value", "error"),
    [("  \r\n", "", "Messages can't be blank."), ("a\x00b", "a\x00b", CONTROL_CHARACTER)],
    ids=["blank", "control_character"],
)
async def test_reply_invalid(
    service: ConversationService,
    session: MagicMock,
    calls: SimpleNamespace,
    text: str,
    value: str,
    error: str,
) -> None:
    with pytest.raises(MessageInvalid) as info:
        await service.reply(actor=VIEWER, slug="convslug", text=text)

    assert info.value.values == {"text": value}
    assert info.value.errors == {"text": error}
    _nothing_written(session, calls)


@pytest.mark.parametrize("actor", [VIEWER, BANNED], ids=["user", "banned"])
async def test_delete_message(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace, actor: Viewer
) -> None:
    conversation, _, _ = calls.get_conversation.return_value
    conversation.last_activity_at = AT
    message = calls.lock_message.return_value

    await service.delete_message(actor=actor, slug="ConvSlug", message_slug="MsgSlug1")

    calls.get_conversation.assert_awaited_once_with(session, slug="ConvSlug", user_id=7)
    calls.lock_message.assert_awaited_once_with(session, conversation_id=3, slug="MsgSlug1")
    assert message.deleted_at is not None
    assert message.deleted_at.tzinfo is UTC
    assert conversation.last_activity_at == AT
    session.commit.assert_awaited_once_with()
    calls.record_audit_event.assert_not_called()


async def test_delete_message_twice(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    message = _message("msgslug1", _user(), deleted_at=AT)
    calls.lock_message.return_value = message

    await service.delete_message(actor=VIEWER, slug="convslug", message_slug="msgslug1")

    assert message.deleted_at == AT
    session.commit.assert_not_called()


async def test_delete_message_not_author(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    message = _message("msgslug1", _other())
    calls.lock_message.return_value = message

    with pytest.raises(NotAllowed):
        await service.delete_message(actor=VIEWER, slug="convslug", message_slug="msgslug1")

    assert message.deleted_at is None
    session.commit.assert_not_called()


async def test_delete_message_other_conversation(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.lock_message.return_value = None

    with pytest.raises(MessageNotFound):
        await service.delete_message(actor=VIEWER, slug="convslug", message_slug="msgslug1")

    session.commit.assert_not_called()


async def test_delete_message_not_participant(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_conversation.return_value = None

    with pytest.raises(ConversationNotFound):
        await service.delete_message(actor=VIEWER, slug="convslug", message_slug="msgslug1")

    calls.lock_message.assert_not_called()
    session.commit.assert_not_called()


async def test_delete_message_team_conversation(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_conversation.return_value = _found(None, team_state=TeamState.IN_PROGRESS)
    # the user's own message
    calls.lock_message.return_value = _message("msgslug1", _user())

    with pytest.raises(NotAllowed):
        await service.delete_message(actor=VIEWER, slug="convslug", message_slug="msgslug1")

    calls.lock_message.assert_not_called()
    session.commit.assert_not_called()


async def test_conversation(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    conversation, participant, other = calls.get_conversation.return_value
    user = _user()
    deleted = _message("msgslug3", other, text_html="<p>gone</p>", deleted_at=AT)
    calls.list_messages.return_value = [
        _message("msgslug1", user, text_html="<p>mine</p>"),
        _message("msgslug2", other, text_html="<p>theirs</p>"),
        deleted,
    ]
    order = MagicMock()
    order.attach_mock(calls.list_messages, "list_messages")
    order.attach_mock(session.commit, "commit")

    view = await service.conversation(VIEWER, "ConvSlug")

    calls.get_conversation.assert_awaited_once_with(
        session, slug="ConvSlug", user_id=7, with_item=True
    )
    assert order.mock_calls == [call.list_messages(session, 3), call.commit()]
    assert participant.last_read_at is not None
    assert participant.last_read_at.tzinfo is not None
    assert view.conversation is conversation
    assert view.other is other
    assert view.can_reply
    assert view.messages == [
        MessageView("msgslug1", AT, user, own=True, deleted=False, text_html="<p>mine</p>"),
        MessageView("msgslug2", AT, other, own=False, deleted=False, text_html="<p>theirs</p>"),
        MessageView("msgslug3", AT, other, own=False, deleted=True, text_html=None),
    ]
    # the row keeps its text until the purge; the view drops it
    assert deleted.text == "hi"


async def test_conversation_not_participant(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_conversation.return_value = None

    with pytest.raises(ConversationNotFound):
        await service.conversation(VIEWER, "convslug")

    calls.list_messages.assert_not_called()
    session.commit.assert_not_called()


async def test_conversation_other_deleted(
    service: ConversationService, calls: SimpleNamespace
) -> None:
    other = _deleted_user()
    calls.get_conversation.return_value = _found(other)

    view = await service.conversation(VIEWER, "convslug")

    assert not view.can_reply
    assert view.other is other


async def test_conversation_team(service: ConversationService, calls: SimpleNamespace) -> None:
    found = _found(None, team_state=TeamState.IN_PROGRESS, post=None, comment=None)
    calls.get_conversation.return_value = found
    user, other = _user(), _other()
    calls.list_messages.return_value = [
        _message("msgslug1", user, text_html="<p>mine</p>"),
        _message("msgslug2", other, text_html="<p>note</p>", team_kind=TeamKind.PRIVATE_NOTE),
        _message("msgslug3", other, text_html="<p>team</p>", team_kind=TeamKind.TEAM),
        # a holder's team reply on the thread they started as a user
        _message("msgslug4", user, text_html="<p>self</p>", team_kind=TeamKind.TEAM),
        _message("msgslug5", other, text_html="<p>named</p>", team_kind=TeamKind.TEAM_NAMED),
        _message(
            "msgslug6", _deleted_user(), text_html="<p>left</p>", team_kind=TeamKind.TEAM_NAMED
        ),
    ]

    view = await service.conversation(VIEWER, "convslug")

    assert view.conversation is found[0]
    assert view.other is None
    assert view.team
    assert view.can_reply
    assert (view.item_url, view.item_deleted) == (None, False)
    assert found[1].last_read_at is not None
    # without the private note, and without the team messages' authors
    assert view.messages == [
        MessageView("msgslug1", AT, user, own=True, deleted=False, text_html="<p>mine</p>"),
        MessageView(
            "msgslug3",
            AT,
            None,
            own=False,
            deleted=False,
            text_html="<p>team</p>",
            team_label="Moderation team",
        ),
        MessageView(
            "msgslug4",
            AT,
            None,
            own=False,
            deleted=False,
            text_html="<p>self</p>",
            team_label="Moderation team",
        ),
        MessageView(
            "msgslug5",
            AT,
            None,
            own=False,
            deleted=False,
            text_html="<p>named</p>",
            team_label="Moderation team (Other)",
        ),
        MessageView(
            "msgslug6",
            AT,
            None,
            own=False,
            deleted=False,
            text_html="<p>left</p>",
            team_label="Moderation team ([deleted])",
        ),
    ]


@pytest.mark.parametrize(
    ("values", "item_url", "item_deleted"),
    [
        ({"removed_at": AT}, "/~anime/pst12", False),
        ({"removed_at": AT, "deleted_at": AT}, None, True),
        ({"title": None, "deleted_at": AT, "admin_deleted": True}, None, True),
    ],
    ids=["removed", "deleted", "admin_deleted"],
)
async def test_conversation_about_post(
    service: ConversationService,
    calls: SimpleNamespace,
    values: dict[str, Any],
    item_url: str | None,
    item_deleted: bool,
) -> None:
    calls.get_conversation.return_value = _found(
        None, team_state=TeamState.NEW, post=_post(**values), comment=None
    )

    view = await service.conversation(VIEWER, "convslug")

    assert (view.item_url, view.item_deleted) == (item_url, item_deleted)


@pytest.mark.parametrize(
    ("values", "item_url", "item_deleted"),
    [
        ({"removed_at": AT}, "/~anime/pst12/title#comment-cmt123", False),
        ({"removed_at": AT, "deleted_at": AT}, None, True),
    ],
    ids=["removed", "deleted"],
)
async def test_conversation_about_comment(
    service: ConversationService,
    calls: SimpleNamespace,
    values: dict[str, Any],
    item_url: str | None,
    item_deleted: bool,
) -> None:
    calls.get_conversation.return_value = _found(
        None, team_state=TeamState.NEW, post=None, comment=_comment(post=_post(), **values)
    )

    view = await service.conversation(VIEWER, "convslug")

    assert (view.item_url, view.item_deleted) == (item_url, item_deleted)


async def test_inbox_passthrough(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    row = ConversationRow(_conversation(), _other(), unread=True)
    calls.list_conversations.return_value = ([row], "convslug", "prevslug")

    page = await service.inbox(VIEWER, None, "before12")

    assert page == ConversationPage([row], "convslug", "prevslug")
    calls.list_conversations.assert_awaited_once_with(
        session, user_id=7, limit=CONVERSATIONS_PER_PAGE, after=None, before="before12"
    )


async def test_unread_count_passthrough(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.count_unread_conversations.return_value = 2

    assert await service.unread_count(VIEWER) == 2
    calls.count_unread_conversations.assert_awaited_once_with(session, 7)


def test_appeal_subjects() -> None:
    assert APPEAL_SUBJECTS == {
        "post": "Appeal: removed post",
        "comment": "Appeal: removed comment",
        "deleted_post": "Appeal: deleted post",
        "deleted_comment": "Appeal: deleted comment",
    }


@pytest.mark.parametrize(
    ("values", "subject"),
    [
        ({"removed_at": AT}, "Appeal: removed post"),
        ({"deleted_at": AT, "admin_deleted": True}, "Appeal: deleted post"),
        # removed and admin-deleted: appealed as deleted
        ({"removed_at": AT, "deleted_at": AT, "admin_deleted": True}, "Appeal: deleted post"),
    ],
    ids=["removed", "admin_deleted", "both"],
)
def test_appeal_target_post_properties(values: dict[str, Any], subject: str) -> None:
    target = AppealTarget(_post(**values), None, None)

    assert target.subject == subject
    assert target.item_url == "/~anime/pst12"


@pytest.mark.parametrize(
    ("post_values", "values", "subject", "item_url"),
    [
        (
            {"removed_at": AT},
            {"removed_at": AT},
            "Appeal: removed comment",
            "/~anime/pst12#comment-cmt123",
        ),
        (
            {},
            {"removed_at": AT, "deleted_at": AT, "admin_deleted": True},
            "Appeal: deleted comment",
            "/~anime/pst12/title#comment-cmt123",
        ),
        # the comment's own state picks the subject, not its post's
        (
            {"deleted_at": AT, "admin_deleted": True},
            {"removed_at": AT},
            "Appeal: removed comment",
            "/~anime/pst12#comment-cmt123",
        ),
    ],
    ids=["removed", "admin_deleted", "on_admin_deleted_post"],
)
def test_appeal_target_comment_properties(
    post_values: dict[str, Any], values: dict[str, Any], subject: str, item_url: str
) -> None:
    target = AppealTarget(_post(**post_values), _comment(**values), None)

    assert target.subject == subject
    assert target.item_url == item_url


@pytest.mark.parametrize(
    "values",
    [
        {"removed_at": AT},
        {"deleted_at": AT, "admin_deleted": True},
        {"title": None, "deleted_at": AT, "admin_deleted": True},
    ],
    ids=["removed", "admin_deleted", "purged"],
)
@pytest.mark.parametrize(
    ("viewer", "existing"),
    [(VIEWER, None), (BANNED, None), (VIEWER, "convslug")],
    ids=["user", "banned", "existing"],
)
async def test_appeal_target_post(
    service: ConversationService,
    session: MagicMock,
    calls: SimpleNamespace,
    viewer: Viewer,
    existing: str | None,
    values: dict[str, Any],
) -> None:
    post = _post(**values)
    calls.get_post.return_value = post
    calls.appeal_conversation_slug.return_value = existing

    target = await service.appeal_target(viewer, "PST12", None)

    assert target == AppealTarget(post, None, existing)
    calls.get_post.assert_awaited_once_with(session, "PST12")
    calls.appeal_conversation_slug.assert_awaited_once_with(session, post_id=30, comment_id=None)
    calls.get_comment.assert_not_called()


@pytest.mark.parametrize(
    "values",
    [
        {"removed_at": AT},
        {"deleted_at": AT, "admin_deleted": True},
        {"text": None, "removed_at": AT, "deleted_at": AT, "admin_deleted": True},
    ],
    ids=["removed", "admin_deleted", "purged"],
)
async def test_appeal_target_comment(
    service: ConversationService,
    session: MagicMock,
    calls: SimpleNamespace,
    values: dict[str, Any],
) -> None:
    # the comment's post needn't be removed, only visible to its author
    post = _post()
    comment = _comment(**values)
    calls.get_post.return_value = post
    calls.get_comment.return_value = comment

    target = await service.appeal_target(VIEWER, "pst12", "CMT123")

    assert target == AppealTarget(post, comment, None)
    calls.get_comment.assert_awaited_once_with(session, post, "CMT123")
    calls.appeal_conversation_slug.assert_awaited_once_with(session, post_id=None, comment_id=40)


@pytest.mark.parametrize(
    ("post_values", "values"),
    [
        ({"removed_at": AT}, {"removed_at": AT}),
        ({"deleted_at": AT}, {"removed_at": AT}),
        (
            {"removed_at": AT, "deleted_at": AT},
            {"removed_at": AT, "deleted_at": AT, "admin_deleted": True},
        ),
    ],
    ids=["removed", "deleted", "admin_deleted_comment"],
)
async def test_appeal_target_comment_post_hidden(
    service: ConversationService,
    calls: SimpleNamespace,
    post_values: dict[str, Any],
    values: dict[str, Any],
) -> None:
    # the post page serves the comment tree whatever the post's state; the target exposes
    # only the post's slugless path
    calls.get_post.return_value = _post(user=_other(), **post_values)
    comment = _comment(**values)
    calls.get_comment.return_value = comment

    target = await service.appeal_target(VIEWER, "pst12", "cmt123")

    assert target.comment is comment
    assert target.item_url == "/~anime/pst12#comment-cmt123"


@pytest.mark.parametrize("comment_slug", [None, "cmt123"], ids=["post", "comment"])
@pytest.mark.parametrize(
    "values",
    [{"removed_at": AT}, {"deleted_at": AT, "admin_deleted": True}],
    ids=["removed", "admin_deleted"],
)
# someone else's hidden post is visible to remove-grant holders, who can't appeal it either
@pytest.mark.parametrize(
    "viewer",
    [VIEWER, make_viewer(Grant.POST_REMOVE, id=USER_ID)],
    ids=["user", "holder"],
)
async def test_appeal_target_not_author(
    service: ConversationService,
    calls: SimpleNamespace,
    viewer: Viewer,
    values: dict[str, Any],
    comment_slug: str | None,
) -> None:
    calls.get_post.return_value = _post(user=_other(), **values)
    calls.get_comment.return_value = _comment(user=_other(), **values)

    with pytest.raises(NotAllowed):
        await service.appeal_target(viewer, "pst12", comment_slug)

    calls.appeal_conversation_slug.assert_not_called()


@pytest.mark.parametrize(
    ("read", "comment_slug", "error"),
    [
        ("get_post", None, PostNotFound),
        ("get_post", "cmt123", PostNotFound),
        ("get_comment", "cmt123", CommentNotFound),
    ],
    ids=["post", "comments_post", "comment"],
)
async def test_appeal_target_unknown(
    service: ConversationService,
    calls: SimpleNamespace,
    read: str,
    comment_slug: str | None,
    error: type[Exception],
) -> None:
    getattr(calls, read).return_value = None

    with pytest.raises(error):
        await service.appeal_target(VIEWER, "pst12", comment_slug)


# checked before the author
@pytest.mark.parametrize("author_id", [USER_ID, OTHER_ID], ids=["author", "not_author"])
@pytest.mark.parametrize(
    "values",
    [
        {},
        {"deleted_at": AT},
        {"removed_at": AT, "deleted_at": AT},
        {"title": None, "removed_at": AT, "deleted_at": AT},
    ],
    ids=["not_removed", "deleted", "removed_and_deleted", "purged"],
)
async def test_appeal_target_post_refused(
    service: ConversationService, calls: SimpleNamespace, values: dict[str, Any], author_id: int
) -> None:
    calls.get_post.return_value = _post(user=make_user(id=author_id), **values)

    with pytest.raises(PostNotFound):
        await service.appeal_target(VIEWER, "pst12", None)


@pytest.mark.parametrize("author_id", [USER_ID, OTHER_ID], ids=["author", "not_author"])
@pytest.mark.parametrize(
    "values",
    [{}, {"deleted_at": AT}, {"removed_at": AT, "deleted_at": AT}],
    ids=["not_removed", "deleted", "removed_and_deleted"],
)
async def test_appeal_target_comment_refused(
    service: ConversationService, calls: SimpleNamespace, values: dict[str, Any], author_id: int
) -> None:
    calls.get_post.return_value = _post()
    calls.get_comment.return_value = _comment(user=make_user(id=author_id), **values)

    with pytest.raises(CommentNotFound):
        await service.appeal_target(VIEWER, "pst12", "cmt123")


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


@pytest.mark.parametrize("viewer", [VIEWER, BANNED], ids=["user", "banned"])
async def test_appeal(
    service: ConversationService,
    session: MagicMock,
    redis: Redis,
    calls: SimpleNamespace,
    viewer: Viewer,
) -> None:
    order = MagicMock()
    for name in (
        "attempt_count",
        "create_team_conversation",
        "create_message",
        "record_audit_event",
        "count_attempt",
    ):
        order.attach_mock(getattr(calls, name), name)
    order.attach_mock(session.begin_nested, "begin_nested")
    order.attach_mock(session.commit, "commit")

    slug = await _appeal(service, viewer=viewer)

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
            actor_id=7,
            details={"conversation_id": 3, "team": True},
        ),
        call.commit(),
        call.count_attempt(redis, LIMIT_KEY),
    ]
    calls.render_markdown.assert_called_once_with(
        "Please reconsider", "message-msgslug1", {"anime"}
    )
    assert calls.create_message.return_value.text_html == "<p>html</p>"


@pytest.mark.parametrize(
    ("post_values", "comment_slug", "subject", "post_id", "comment_id"),
    [
        ({}, "cmt123", "Appeal: removed comment", None, 40),
        ({"deleted_at": AT, "admin_deleted": True}, None, "Appeal: deleted post", 30, None),
    ],
    ids=["comment", "admin_deleted_post"],
)
async def test_appeal_reference(
    service: ConversationService,
    calls: SimpleNamespace,
    post_values: dict[str, Any],
    comment_slug: str | None,
    subject: str,
    post_id: int | None,
    comment_id: int | None,
) -> None:
    calls.get_post.return_value = _post(**post_values)

    await _appeal(service, comment_slug=comment_slug)

    kwargs = calls.create_team_conversation.call_args.kwargs
    assert kwargs["subject"] == subject
    assert (kwargs["post_id"], kwargs["comment_id"]) == (post_id, comment_id)


async def test_appeal_existing_blank_text(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.appeal_conversation_slug.return_value = "convslug"

    assert await _appeal(service, text=" \r\n") == "convslug"

    calls.attempt_count.assert_not_called()
    _nothing_written(session, calls)


async def test_appeal_existing_refuses_text(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.appeal_conversation_slug.return_value = "convslug"

    with pytest.raises(AppealExists) as info:
        await _appeal(service, text="Once more")

    assert info.value.slug == "convslug"
    calls.attempt_count.assert_not_called()
    _nothing_written(session, calls)


async def test_appeal_unique_violation_refuses_text(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.create_team_conversation.side_effect = unique_violation("uq_conversations_post_id")
    calls.appeal_conversation_slug.side_effect = [None, "winner12"]

    with pytest.raises(AppealExists) as info:
        await _appeal(service)

    assert info.value.slug == "winner12"
    assert calls.appeal_conversation_slug.await_args_list[1] == call(
        session, post_id=30, comment_id=None
    )
    # inside a savepoint, rolled back alone
    session.begin_nested.assert_called_once_with()
    session.rollback.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()
    calls.count_attempt.assert_not_awaited()


async def test_appeal_other_integrity_error(
    service: ConversationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.create_team_conversation.side_effect = unique_violation("conversations_pkey")

    with pytest.raises(IntegrityError):
        await _appeal(service)

    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("text", "value", "error"),
    [
        ("  \r\n", "", "Messages can't be blank."),
        (
            "a" * (TEXT_MAX_LENGTH + 1),
            "a" * (TEXT_MAX_LENGTH + 1),
            "Text may not exceed 50000 characters.",
        ),
    ],
    ids=["blank", "too_long"],
)
async def test_appeal_invalid(
    service: ConversationService,
    session: MagicMock,
    calls: SimpleNamespace,
    text: str,
    value: str,
    error: str,
) -> None:
    with pytest.raises(ConversationInvalid) as info:
        await _appeal(service, text=text)

    assert info.value.recipient is None
    assert info.value.values == {"text": value}
    assert info.value.errors == {"text": error}
    _nothing_written(session, calls)


async def test_appeal_rate_limited(
    service: ConversationService,
    session: MagicMock,
    settings: Settings,
    redis: Redis,
    calls: SimpleNamespace,
) -> None:
    calls.attempt_count.return_value = settings.conversation_user_limit

    with pytest.raises(RateLimited) as info:
        # checked before the text
        await _appeal(service, text="")

    assert info.value.retry_after == timedelta(minutes=20)
    calls.retry_after.assert_awaited_once_with(redis, LIMIT_KEY)
    _nothing_written(session, calls)
