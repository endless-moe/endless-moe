from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import ANY, MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.comments import CommentNotFound
from endless_moe.data.posts import PostNotFound
from endless_moe.data.users import UserNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import (
    Ban,
    Comment,
    Conversation,
    Group,
    Message,
    ModActionEntry,
    Post,
    User,
)
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.ban import validate_ban_message
from endless_moe.models.conversation import TeamKind, TeamState
from endless_moe.models.mod_action import ModAction
from endless_moe.models.mod_note import ModNote, ModNoteType
from endless_moe.models.post import validate_text
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer, ViewerBan
from endless_moe.services import bans as bans_module
from endless_moe.services.bans import BanHistory, BanInvalid, BanService, ban_message_text

ORIGIN = Origin("203.0.113.5", "UA")
TARGET_ID = 7
ACTOR_ID = 9
HOUR = timedelta(hours=1)

_PATCHED = (
    "lock_user_by_username",
    "get_user_by_username",
    "get_post",
    "get_comment",
    "lock_open_ban",
    "create_ban",
    "list_bans",
    "banned_user_ids",
    "delete_unused_invite_codes",
    "create_mod_note",
    "record_mod_action",
    "record_audit_event",
    "create_team_conversation",
    "create_message",
    "render_markdown",
    "list_group_paths",
    "mark_team_read",
    "team_conversation_slugs_for_bans",
    "list_user_grants",
)


@dataclass
class Calls:
    """The functions `BanService` calls, each replaced by an autospecced mock."""

    lock_user_by_username: MagicMock
    get_user_by_username: MagicMock
    get_post: MagicMock
    get_comment: MagicMock
    lock_open_ban: MagicMock
    create_ban: MagicMock
    list_bans: MagicMock
    banned_user_ids: MagicMock
    delete_unused_invite_codes: MagicMock
    create_mod_note: MagicMock
    record_mod_action: MagicMock
    record_audit_event: MagicMock
    create_team_conversation: MagicMock
    create_message: MagicMock
    render_markdown: MagicMock
    list_group_paths: MagicMock
    mark_team_read: MagicMock
    team_conversation_slugs_for_bans: MagicMock
    list_user_grants: MagicMock


def _user(*, user_id: int = TARGET_ID, is_admin: bool = False) -> User:
    return User(id=user_id, username=f"User{user_id}", is_admin=is_admin)


def _actor(*grants: Grant, is_admin: bool = False, ban: ViewerBan | None = None) -> Viewer:
    return Viewer(id=ACTOR_ID, username="Mod", is_admin=is_admin, grants=frozenset(grants), ban=ban)


ACTOR_BAN = ViewerBan(id=51, expires_at=None)
HOLDER = _actor(Grant.USER_BAN)
ADMIN = _actor(is_admin=True)


def _ban(**values: object) -> Ban:
    return Ban(**({"id": 51, "user_id": TARGET_ID, "lifted_at": None, "expires_at": None} | values))


@pytest.fixture
def target() -> User:
    return _user()


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, target: User) -> Calls:
    mocks = {name: create_autospec(getattr(bans_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(bans_module, name, mock)
    calls = Calls(**mocks)
    calls.lock_user_by_username.return_value = target
    calls.get_user_by_username.return_value = target
    calls.get_post.return_value = None
    calls.get_comment.return_value = None
    calls.lock_open_ban.return_value = None
    calls.create_ban.return_value = Ban(id=52)
    calls.list_bans.return_value = []
    calls.banned_user_ids.return_value = set()
    calls.delete_unused_invite_codes.return_value = None
    calls.create_mod_note.return_value = ModNote(id=41, slug="nt1234")
    calls.record_mod_action.return_value = ModActionEntry(id=31)
    calls.record_audit_event.return_value = None
    calls.create_team_conversation.return_value = Conversation(id=61, slug="convaaaa")
    calls.create_message.return_value = Message(id=71, slug="msgaaaaa")
    calls.render_markdown.return_value = "<p>rendered</p>"
    calls.list_group_paths.return_value = ["anime"]
    calls.mark_team_read.return_value = None
    calls.team_conversation_slugs_for_bans.return_value = {}
    calls.list_user_grants.return_value = frozenset()
    return calls


@pytest.fixture
def service(session: MagicMock) -> BanService:
    return BanService(cast(AsyncSession, session))


def _post(**values: object) -> Post:
    post = Post(id=3, slug="abc12", user_id=TARGET_ID, title="Title", group=Group(path="anime"))
    for name, value in values.items():
        setattr(post, name, value)
    return post


def _comment(**values: object) -> Comment:
    comment = Comment(id=11, slug="k3x9qa", post_id=3, user_id=TARGET_ID, text="x")
    for name, value in values.items():
        setattr(comment, name, value)
    return comment


async def _ban_user(
    service: BanService,
    actor: Viewer = HOLDER,
    *,
    days: int | None = 7,
    reason: str = " spam ",
    message: str = "",
    post_slug: str | None = None,
    comment_slug: str | None = None,
) -> Ban:
    return await service.ban(
        actor=actor,
        username="target",
        days=days,
        reason=reason,
        message=message,
        post_slug=post_slug,
        comment_slug=comment_slug,
        origin=ORIGIN,
    )


def _nothing_written(calls: Calls) -> None:
    calls.lock_open_ban.assert_not_awaited()
    calls.create_ban.assert_not_awaited()
    calls.delete_unused_invite_codes.assert_not_awaited()
    calls.create_mod_note.assert_not_awaited()
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    calls.create_team_conversation.assert_not_awaited()
    calls.create_message.assert_not_awaited()


# banning


async def test_ban_temporary(
    service: BanService, session: MagicMock, calls: Calls, target: User
) -> None:
    order = MagicMock()
    order.attach_mock(calls.lock_user_by_username, "lock_user_by_username")
    order.attach_mock(calls.lock_open_ban, "lock_open_ban")
    order.attach_mock(calls.create_ban, "create_ban")
    order.attach_mock(calls.delete_unused_invite_codes, "delete_unused_invite_codes")
    order.attach_mock(calls.create_mod_note, "create_mod_note")
    order.attach_mock(calls.create_team_conversation, "create_team_conversation")
    order.attach_mock(calls.create_message, "create_message")
    order.attach_mock(calls.mark_team_read, "mark_team_read")
    order.attach_mock(calls.record_mod_action, "record_mod_action")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")

    ban = await _ban_user(service, message="Please stop.\r\nThanks.")

    assert ban is calls.create_ban.return_value
    assert order.mock_calls == [
        call.lock_user_by_username(session, "target"),
        call.lock_open_ban(session, TARGET_ID),
        call.create_ban(
            session,
            user_id=TARGET_ID,
            banned_by_id=ACTOR_ID,
            expires_at=ANY,
            reason="spam",
            message="Please stop.\nThanks.",
            post_id=None,
            comment_id=None,
        ),
        call.delete_unused_invite_codes(session, user=target),
        call.create_mod_note(
            session,
            user_id=TARGET_ID,
            author_id=ACTOR_ID,
            note_type=ModNoteType.BAN,
            text="7 days: spam",
            post_id=None,
            comment_id=None,
        ),
        call.create_team_conversation(
            session,
            user_id=target.id,
            creator_id=ACTOR_ID,
            subject="Your account has been banned",
            state=TeamState.IN_PROGRESS,
            at=ANY,
            ban_id=52,
        ),
        call.create_message(
            session,
            conversation=calls.create_team_conversation.return_value,
            author_id=ACTOR_ID,
            text=ANY,
            at=ANY,
            team_kind=TeamKind.TEAM,
        ),
        call.mark_team_read(session, conversation_id=61, user_id=ACTOR_ID, at=ANY),
        call.record_audit_event(
            session,
            action=AuditAction.MODMAIL_SENT,
            origin=ORIGIN,
            actor_id=ACTOR_ID,
            target_user_id=TARGET_ID,
            details={"conversation_id": 61, "kind": TeamKind.TEAM},
        ),
        call.record_mod_action(
            session,
            action=ModAction.USER_BANNED,
            actor_id=ACTOR_ID,
            target_user_id=TARGET_ID,
            post_id=None,
            comment_id=None,
            reason="spam",
            details={"days": 7, "replaced": False, "ban_id": 52},
        ),
        call.record_audit_event(
            session,
            action=AuditAction.USER_BANNED,
            origin=ORIGIN,
            actor_id=ACTOR_ID,
            target_user_id=TARGET_ID,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]
    expires_at = calls.create_ban.await_args.kwargs["expires_at"]
    assert abs(datetime.now(UTC) + timedelta(days=7) - expires_at) < timedelta(minutes=1)


async def test_ban_starts_conversation(
    service: BanService, session: MagicMock, calls: Calls
) -> None:
    await _ban_user(service, message="Please stop.")

    text = calls.create_message.await_args.kwargs["text"]
    assert text == ban_message_text(
        days=7,
        expires_at=calls.create_ban.await_args.kwargs["expires_at"],
        message="Please stop.",
    )
    calls.list_group_paths.assert_awaited_once_with(session)
    calls.render_markdown.assert_called_once_with(text, "message-msgaaaaa", ["anime"])
    assert calls.create_message.return_value.text_html == "<p>rendered</p>"
    # one time for the ban, its conversation and message, and the read mark
    now = calls.create_team_conversation.await_args.kwargs["at"]
    assert calls.create_message.await_args.kwargs["at"] == now
    assert calls.mark_team_read.await_args.kwargs["at"] == now
    assert abs(datetime.now(UTC) - now) < timedelta(minutes=1)
    session.commit.assert_awaited_once()


async def test_ban_conversation_has_no_reason(service: BanService, calls: Calls) -> None:
    await _ban_user(service, reason="R-secret", message="M-visible")

    text = calls.create_message.await_args.kwargs["text"]
    assert "R-secret" not in text
    assert "> M-visible" in text
    assert "User9" not in text


async def test_ban_permanent_conversation_text(service: BanService, calls: Calls) -> None:
    await _ban_user(service, days=None)

    text = calls.create_message.await_args.kwargs["text"]
    assert text.startswith("Your account is banned permanently.\n\n")
    assert "Message from the moderators" not in text


async def test_replace_starts_new_conversation(service: BanService, calls: Calls) -> None:
    calls.lock_open_ban.return_value = _ban(expires_at=datetime.now(UTC) + HOUR)
    calls.create_ban.return_value = Ban(id=53)

    await _ban_user(service)

    calls.create_team_conversation.assert_awaited_once()
    assert calls.create_team_conversation.await_args.kwargs["ban_id"] == 53
    calls.create_message.assert_awaited_once()


_UNTIL = datetime(2026, 11, 21, 14, 0, 30, tzinfo=UTC)
_SUMMARY = (
    "While banned you can still read the site, edit and delete your own posts and comments,"
    " change your settings, and delete your account. You can't post, comment, report, create"
    " invite codes, or message other users.\n\n"
    "You can reply to this conversation to reach the moderators."
)


def test_ban_message_text_temporary() -> None:
    text = ban_message_text(days=7, expires_at=_UNTIL, message="the message")

    assert text == (
        "Your account is banned for 7 days, until 2026-11-21 14:00 UTC.\n\n"
        f"{_SUMMARY}\n\n"
        "Message from the moderators:\n\n"
        "> the message"
    )
    validate_text(text)


def test_ban_message_text_one_day() -> None:
    text = ban_message_text(days=1, expires_at=_UNTIL, message=None)

    assert text == f"Your account is banned for 1 day, until 2026-11-21 14:00 UTC.\n\n{_SUMMARY}"


def test_ban_message_text_permanent() -> None:
    text = ban_message_text(days=None, expires_at=None, message=None)

    assert text == f"Your account is banned permanently.\n\n{_SUMMARY}"
    validate_text(text)


def test_ban_message_text_two_line_message() -> None:
    text = ban_message_text(days=None, expires_at=None, message="First line.\n\nSecond\tline.")

    assert text.endswith("Message from the moderators:\n\n> First line.\n> \n> Second\tline.")
    validate_text(text)


def test_ban_message_text_longest_message() -> None:
    # a message at its limit with the most lines, each quoted, still fits a message's text
    message = "x" + "\n" * 9_998 + "x"
    assert validate_ban_message(message) == message
    validate_text(ban_message_text(days=None, expires_at=None, message=message))


async def test_ban_one_day_note_text(service: BanService, calls: Calls) -> None:
    await _ban_user(service, days=1)

    assert calls.create_mod_note.await_args.kwargs["text"] == "1 day: spam"


async def test_ban_permanent(service: BanService, calls: Calls) -> None:
    await _ban_user(service, days=None)

    assert calls.create_ban.await_args.kwargs["expires_at"] is None
    assert calls.create_mod_note.await_args.kwargs["note_type"] == ModNoteType.PERMABAN
    assert calls.create_mod_note.await_args.kwargs["text"] == "Permanent: spam"
    assert calls.record_mod_action.await_args.kwargs["details"]["days"] is None


async def test_ban_no_reason_note_text(service: BanService, calls: Calls) -> None:
    await _ban_user(service, days=None, reason="  ")

    assert calls.create_mod_note.await_args.kwargs["text"] == "Permanent"
    assert calls.create_ban.await_args.kwargs["reason"] is None
    assert calls.record_mod_action.await_args.kwargs["reason"] is None


async def test_ban_from_post_stores_item(
    service: BanService, session: MagicMock, calls: Calls
) -> None:
    calls.get_post.return_value = _post()

    await _ban_user(service, post_slug="ABC12")

    calls.get_post.assert_awaited_once_with(session, "ABC12")
    calls.get_comment.assert_not_awaited()
    for mock in (calls.create_ban, calls.create_mod_note, calls.record_mod_action):
        assert mock.await_args.kwargs["post_id"] == 3
        assert mock.await_args.kwargs["comment_id"] is None


async def test_ban_from_comment_stores_items(
    service: BanService, session: MagicMock, calls: Calls
) -> None:
    post = _post(user_id=99)
    calls.get_post.return_value = post
    calls.get_comment.return_value = _comment()

    await _ban_user(service, post_slug="abc12", comment_slug="K3X9QA")

    calls.get_comment.assert_awaited_once_with(session, post, "K3X9QA", with_users=True)
    for mock in (calls.create_ban, calls.create_mod_note, calls.record_mod_action):
        assert mock.await_args.kwargs["post_id"] == 3
        assert mock.await_args.kwargs["comment_id"] == 11


async def test_ban_replaces_active(service: BanService, calls: Calls) -> None:
    old = _ban(expires_at=datetime.now(UTC) + HOUR)
    calls.lock_open_ban.return_value = old

    await _ban_user(service)

    assert old.lifted_by_id == ACTOR_ID
    assert old.lifted_at is not None
    assert abs(datetime.now(UTC) - old.lifted_at) < timedelta(minutes=1)
    assert calls.record_mod_action.await_args.kwargs["details"]["replaced"] is True
    calls.create_mod_note.assert_awaited_once()
    calls.create_ban.assert_awaited_once()


async def test_ban_over_expired_row(service: BanService, calls: Calls) -> None:
    old = _ban(expires_at=datetime.now(UTC) - HOUR)
    calls.lock_open_ban.return_value = old

    await _ban_user(service)

    assert old.lifted_by_id == ACTOR_ID
    assert old.lifted_at is not None
    assert calls.record_mod_action.await_args.kwargs["details"]["replaced"] is False


@pytest.mark.parametrize(
    "refused", [_user(is_admin=True), _user(user_id=ACTOR_ID)], ids=["admin", "self"]
)
async def test_ban_refusals(
    service: BanService, session: MagicMock, calls: Calls, refused: User
) -> None:
    calls.lock_user_by_username.return_value = refused

    with pytest.raises(NotAllowed):
        await _ban_user(service)

    session.commit.assert_awaited_once()
    _nothing_written(calls)


@pytest.mark.parametrize("grant", [Grant.USER_BAN, Grant.ALL])
async def test_ban_holder_refused(
    service: BanService, session: MagicMock, calls: Calls, grant: Grant
) -> None:
    calls.list_user_grants.return_value = frozenset({grant})

    with pytest.raises(NotAllowed):
        await _ban_user(service)

    calls.list_user_grants.assert_awaited_once_with(session, TARGET_ID)
    session.commit.assert_awaited_once()
    _nothing_written(calls)


async def test_ban_admin_by_admin(service: BanService, session: MagicMock, calls: Calls) -> None:
    calls.lock_user_by_username.return_value = _user(is_admin=True)

    with pytest.raises(NotAllowed):
        await _ban_user(service, ADMIN)

    _nothing_written(calls)


@pytest.mark.parametrize("grant", [Grant.USER_BAN, Grant.ALL])
async def test_admin_bans_holder_skips_grants_query(
    service: BanService, calls: Calls, grant: Grant
) -> None:
    calls.list_user_grants.return_value = frozenset({grant})

    await _ban_user(service, ADMIN)

    calls.create_ban.assert_awaited_once()
    calls.list_user_grants.assert_not_awaited()


async def test_ban_user_with_other_grants(service: BanService, calls: Calls) -> None:
    calls.list_user_grants.return_value = frozenset({Grant.POST_REMOVE, Grant.USER_MOD_NOTES})

    await _ban_user(service)

    calls.create_ban.assert_awaited_once()


async def test_ban_banned_holder_target_by_holder(
    service: BanService, session: MagicMock, calls: Calls
) -> None:
    # may() is False for the banned holder; their grants still protect them
    calls.list_user_grants.return_value = frozenset({Grant.USER_BAN})

    with pytest.raises(NotAllowed):
        await _ban_user(service)

    calls.list_user_grants.assert_awaited_once_with(session, TARGET_ID)
    _nothing_written(calls)


async def test_ban_deleted_user(service: BanService, session: MagicMock, calls: Calls) -> None:
    # deleted users have no username, so the lookup finds none
    calls.lock_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await _ban_user(service)

    _nothing_written(calls)


REMOVED_AT = datetime(2026, 11, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("post", "comment", "comment_slug", "error"),
    [
        (None, None, None, PostNotFound),
        (_post(user_id=99), None, None, PostNotFound),
        (_post(), None, "k3x9qa", CommentNotFound),
        (_post(), _comment(user_id=99), "k3x9qa", CommentNotFound),
    ],
    ids=["unknown-post", "post-author", "unknown-comment", "comment-author"],
)
async def test_ban_item_author_mismatch(
    service: BanService,
    session: MagicMock,
    calls: Calls,
    post: Post | None,
    comment: Comment | None,
    comment_slug: str | None,
    error: type[Exception],
) -> None:
    calls.get_post.return_value = post
    calls.get_comment.return_value = comment

    with pytest.raises(error):
        await _ban_user(service, post_slug="abc12", comment_slug=comment_slug)

    session.commit.assert_awaited_once()
    _nothing_written(calls)


@pytest.mark.parametrize(
    ("post", "comment", "comment_slug", "error"),
    [
        (_post(removed_at=REMOVED_AT), None, None, PostNotFound),
        (_post(), _comment(removed_at=REMOVED_AT), "k3x9qa", CommentNotFound),
    ],
    ids=["post", "comment"],
)
async def test_ban_item_not_visible(
    service: BanService,
    session: MagicMock,
    calls: Calls,
    post: Post,
    comment: Comment | None,
    comment_slug: str | None,
    error: type[Exception],
) -> None:
    # a holder of "Ban users" alone can't see removed items
    calls.get_post.return_value = post
    calls.get_comment.return_value = comment

    with pytest.raises(error):
        await _ban_user(service, post_slug="abc12", comment_slug=comment_slug)

    session.commit.assert_awaited_once()
    _nothing_written(calls)


async def test_ban_comment_without_post(
    service: BanService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(PostNotFound):
        await _ban_user(service, comment_slug="k3x9qa")

    calls.get_post.assert_not_awaited()
    session.commit.assert_awaited_once()
    _nothing_written(calls)


async def test_ban_invalid_reason(
    service: BanService, session: MagicMock, calls: Calls, target: User
) -> None:
    with pytest.raises(BanInvalid) as caught:
        await _ban_user(service, reason="x" * 501, message="hello")

    assert caught.value.target is target
    assert caught.value.values == {"reason": "x" * 501, "message": "hello"}
    assert set(caught.value.errors) == {"reason"}
    session.commit.assert_awaited_once()
    _nothing_written(calls)


@pytest.mark.parametrize("message", ["x" * 10_001, "a\x00b"])
async def test_ban_invalid_message(
    service: BanService, session: MagicMock, calls: Calls, message: str
) -> None:
    with pytest.raises(BanInvalid) as caught:
        await _ban_user(service, reason="bad\x00", message=message)

    assert set(caught.value.errors) == {"reason", "message"}
    session.commit.assert_awaited_once()
    _nothing_written(calls)


async def test_ban_message_keeps_line_breaks(service: BanService, calls: Calls) -> None:
    await _ban_user(service, message="  one\r\n\ttwo\rthree  ")

    assert calls.create_ban.await_args.kwargs["message"] == "one\n\ttwo\nthree"


async def test_ban_needs_grant(service: BanService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(NotAllowed):
        await _ban_user(service, _actor(Grant.USER_MOD_NOTES))

    calls.lock_user_by_username.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_ban_by_banned_holder(service: BanService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(NotAllowed):
        await _ban_user(service, _actor(Grant.USER_BAN, ban=ACTOR_BAN))

    calls.lock_user_by_username.assert_not_awaited()


# unbanning


async def _unban(service: BanService, actor: Viewer = HOLDER, *, reason: str = " sorry ") -> None:
    await service.unban(actor=actor, username="target", reason=reason, origin=ORIGIN)


async def test_unban(service: BanService, session: MagicMock, calls: Calls) -> None:
    active = _ban(expires_at=datetime.now(UTC) + HOUR)
    calls.lock_open_ban.return_value = active
    order = MagicMock()
    order.attach_mock(calls.record_mod_action, "record_mod_action")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")

    await _unban(service)

    assert active.lifted_by_id == ACTOR_ID
    assert active.lifted_at is not None
    assert abs(datetime.now(UTC) - active.lifted_at) < timedelta(minutes=1)
    calls.lock_user_by_username.assert_awaited_once_with(session, "target")
    calls.lock_open_ban.assert_awaited_once_with(session, TARGET_ID)
    assert order.mock_calls == [
        call.record_mod_action(
            session,
            action=ModAction.USER_UNBANNED,
            actor_id=ACTOR_ID,
            target_user_id=TARGET_ID,
            reason="sorry",
            details={},
        ),
        call.record_audit_event(
            session,
            action=AuditAction.USER_UNBANNED,
            origin=ORIGIN,
            actor_id=ACTOR_ID,
            target_user_id=TARGET_ID,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]
    calls.delete_unused_invite_codes.assert_not_awaited()
    calls.create_mod_note.assert_not_awaited()
    calls.create_ban.assert_not_awaited()


async def test_unban_permanent(service: BanService, calls: Calls) -> None:
    active = _ban()
    calls.lock_open_ban.return_value = active

    await _unban(service, reason="")

    assert active.lifted_at is not None
    assert calls.record_mod_action.await_args.kwargs["reason"] is None


@pytest.mark.parametrize(
    "refused", [_user(is_admin=True), _user(user_id=ACTOR_ID)], ids=["admin", "self"]
)
async def test_unban_refusals(
    service: BanService, session: MagicMock, calls: Calls, refused: User
) -> None:
    calls.lock_user_by_username.return_value = refused

    with pytest.raises(NotAllowed):
        await _unban(service)

    session.commit.assert_awaited_once()
    _nothing_written(calls)


@pytest.mark.parametrize("grant", [Grant.USER_BAN, Grant.ALL])
async def test_unban_holder_refused(
    service: BanService, session: MagicMock, calls: Calls, grant: Grant
) -> None:
    calls.list_user_grants.return_value = frozenset({grant})

    with pytest.raises(NotAllowed):
        await _unban(service)

    calls.list_user_grants.assert_awaited_once_with(session, TARGET_ID)
    session.commit.assert_awaited_once()
    _nothing_written(calls)


async def test_unban_holder_by_admin(service: BanService, calls: Calls) -> None:
    active = _ban()
    calls.list_user_grants.return_value = frozenset({Grant.USER_BAN})
    calls.lock_open_ban.return_value = active

    await _unban(service, ADMIN)

    assert active.lifted_by_id == ACTOR_ID
    calls.record_mod_action.assert_awaited_once()
    calls.list_user_grants.assert_not_awaited()


async def test_unban_not_banned(service: BanService, session: MagicMock, calls: Calls) -> None:
    await _unban(service)

    session.commit.assert_awaited_once()
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()


async def test_unban_expired(service: BanService, session: MagicMock, calls: Calls) -> None:
    expired = _ban(expires_at=datetime.now(UTC) - HOUR)
    calls.lock_open_ban.return_value = expired

    await _unban(service)

    assert expired.lifted_at is None
    assert expired.lifted_by_id is None
    session.commit.assert_awaited_once()
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()


async def test_unban_invalid_reason(service: BanService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(ValueError, match="500"):
        await _unban(service, reason="x" * 501)

    calls.lock_user_by_username.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_unban_needs_grant(service: BanService, calls: Calls) -> None:
    with pytest.raises(NotAllowed):
        await _unban(service, _actor())

    calls.lock_user_by_username.assert_not_awaited()


async def test_unban_unknown_user(service: BanService, calls: Calls) -> None:
    calls.lock_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await _unban(service)

    calls.lock_open_ban.assert_not_awaited()


# history


async def test_history_split(
    service: BanService, session: MagicMock, calls: Calls, target: User
) -> None:
    now = datetime.now(UTC)
    active = _ban(id=3, expires_at=now + HOUR)
    expired_unlifted = _ban(id=4, expires_at=now - HOUR)
    lifted = _ban(id=2, lifted_at=now - 2 * HOUR)
    calls.list_bans.return_value = [active, expired_unlifted, lifted]

    history = await service.history(HOLDER, "target")

    assert history == BanHistory(target, active, [expired_unlifted, lifted], {})
    calls.get_user_by_username.assert_awaited_once_with(session, "target")
    calls.list_bans.assert_awaited_once_with(session, TARGET_ID)
    # the holder lacks the modmail grant
    calls.team_conversation_slugs_for_bans.assert_not_awaited()


async def test_history_no_active(service: BanService, calls: Calls, target: User) -> None:
    expired = _ban(expires_at=datetime.now(UTC) - HOUR)
    calls.list_bans.return_value = [expired]

    assert await service.history(HOLDER, "target") == BanHistory(target, None, [expired], {})


async def test_history_conversation_slugs_for_modmail_holder(
    service: BanService, session: MagicMock, calls: Calls, target: User
) -> None:
    active = _ban(id=3, expires_at=datetime.now(UTC) + HOUR)
    lifted = _ban(id=2, lifted_at=datetime.now(UTC) - HOUR)
    calls.list_bans.return_value = [active, lifted]
    calls.team_conversation_slugs_for_bans.return_value = {3: "convaaaa"}
    viewer = _actor(Grant.USER_BAN, Grant.MODMAIL)

    history = await service.history(viewer, "target")

    assert history == BanHistory(target, active, [lifted], {3: "convaaaa"})
    calls.team_conversation_slugs_for_bans.assert_awaited_once_with(session, {2, 3})


async def test_history_unknown_user(service: BanService, calls: Calls) -> None:
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await service.history(HOLDER, "target")


async def test_history_needs_grant(service: BanService, calls: Calls) -> None:
    with pytest.raises(NotAllowed):
        await service.history(_actor(Grant.USER_MOD_NOTES), "target")

    calls.get_user_by_username.assert_not_awaited()


# conversation slug


async def test_conversation_slug_banned(
    service: BanService, session: MagicMock, calls: Calls
) -> None:
    calls.team_conversation_slugs_for_bans.return_value = {51: "convaaaa"}

    assert await service.conversation_slug(_actor(ban=ACTOR_BAN)) == "convaaaa"
    calls.team_conversation_slugs_for_bans.assert_awaited_once_with(session, {51})


async def test_conversation_slug_ban_without_conversation(
    service: BanService, calls: Calls
) -> None:
    assert await service.conversation_slug(_actor(ban=ACTOR_BAN)) is None


async def test_conversation_slug_not_banned(service: BanService, calls: Calls) -> None:
    # an expired ban never reaches the Viewer: load_viewer selects only a ban in force
    assert await service.conversation_slug(_actor()) is None
    calls.team_conversation_slugs_for_bans.assert_not_awaited()


# markers


async def test_markers_grant(service: BanService, session: MagicMock, calls: Calls) -> None:
    calls.banned_user_ids.return_value = {3}

    assert await service.markers(HOLDER, {3, 4}) == {3}
    calls.banned_user_ids.assert_awaited_once_with(session, {3, 4}, now=ANY)
    now = calls.banned_user_ids.await_args.kwargs["now"]
    assert abs(datetime.now(UTC) - now) < timedelta(minutes=1)


async def test_markers_empty_set(service: BanService, calls: Calls) -> None:
    # the data function skips the query for an empty set
    assert await service.markers(HOLDER, set()) == set()


@pytest.mark.parametrize(
    "viewer",
    [
        None,
        _actor(Grant.USER_MOD_NOTES),
        _actor(Grant.USER_BAN, ban=ACTOR_BAN),
    ],
    ids=["logged-out", "no-grant", "banned-holder"],
)
async def test_markers_without_grant(
    service: BanService, calls: Calls, viewer: Viewer | None
) -> None:
    assert await service.markers(viewer, {3}) == set()
    calls.banned_user_ids.assert_not_awaited()
