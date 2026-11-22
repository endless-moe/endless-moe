from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.data.comments import CommentNotFound
from endless_moe.data.mod_notes import ModNoteNotFound, ModNoteSummaryRow
from endless_moe.data.posts import PostNotFound
from endless_moe.data.users import UserNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import Comment, Group, ModActionEntry, ModNote, Post, User, UserGrant
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.mod_action import ModAction
from endless_moe.models.mod_note import ModNoteType
from endless_moe.models.user_grant import Grant
from endless_moe.services import mod_notes as mod_notes_module
from endless_moe.services.mod_notes import (
    ModNoteInvalid,
    ModNoteService,
    ModNoteSummary,
    ModNoteView,
)

ORIGIN = Origin("203.0.113.5", "UA")
AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
EARLIER = datetime(2026, 11, 19, tzinfo=UTC)
SUBJECT_ID = 7

_PATCHED = (
    "get_user_by_username",
    "get_post",
    "get_comment",
    "create_mod_note",
    "list_mod_notes",
    "lock_mod_note",
    "delete_mod_note",
    "summarize_mod_notes",
    "record_mod_action",
    "record_audit_event",
)


@dataclass
class Calls:
    """The functions `ModNoteService` calls, each replaced by an autospecced mock."""

    get_user_by_username: MagicMock
    get_post: MagicMock
    get_comment: MagicMock
    create_mod_note: MagicMock
    list_mod_notes: MagicMock
    lock_mod_note: MagicMock
    delete_mod_note: MagicMock
    summarize_mod_notes: MagicMock
    record_mod_action: MagicMock
    record_audit_event: MagicMock


def _subject() -> User:
    return User(id=SUBJECT_ID, username="Subject")


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {name: create_autospec(getattr(mod_notes_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(mod_notes_module, name, mock)
    calls = Calls(**mocks)
    calls.get_user_by_username.return_value = _subject()
    calls.get_post.return_value = None
    calls.get_comment.return_value = None
    calls.create_mod_note.return_value = ModNote(id=41, slug="nt1234")
    calls.list_mod_notes.return_value = []
    calls.lock_mod_note.return_value = None
    calls.delete_mod_note.return_value = None
    calls.summarize_mod_notes.return_value = {}
    calls.record_mod_action.return_value = ModActionEntry(id=31)
    calls.record_audit_event.return_value = None
    return calls


@pytest.fixture
def service(session: MagicMock) -> ModNoteService:
    return ModNoteService(cast(AsyncSession, session))


def _holder(*grants: Grant, user_id: int = 9, is_admin: bool = False) -> User:
    user = User(id=user_id, username="Mod", is_admin=is_admin)
    # the relationship is view-only
    set_committed_value(user, "grant_rows", [UserGrant(grant=grant) for grant in grants])
    return user


HOLDER = _holder(Grant.USER_MOD_NOTES)


def _post(**values: object) -> Post:
    post = Post(id=3, slug="abc12", user_id=SUBJECT_ID, title="Title", group=Group(path="anime"))
    for name, value in values.items():
        setattr(post, name, value)
    return post


def _comment(**values: object) -> Comment:
    comment = Comment(id=11, slug="k3x9qa", post_id=3, user_id=SUBJECT_ID, text="x")
    for name, value in values.items():
        setattr(comment, name, value)
    return comment


async def _add(
    service: ModNoteService,
    actor: User = HOLDER,
    *,
    note_type: ModNoteType = ModNoteType.SPAM_WARNING,
    text: str = " links to spam ",
    post_slug: str | None = None,
    comment_slug: str | None = None,
) -> ModNote:
    return await service.add(
        actor=actor,
        username="subject",
        note_type=note_type,
        text=text,
        post_slug=post_slug,
        comment_slug=comment_slug,
        origin=ORIGIN,
    )


def _nothing_written(session: MagicMock, calls: Calls) -> None:
    calls.create_mod_note.assert_not_awaited()
    calls.delete_mod_note.assert_not_awaited()
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


# adding


async def test_add_from_user_page(
    service: ModNoteService, session: MagicMock, calls: Calls
) -> None:
    order = MagicMock()
    order.attach_mock(calls.create_mod_note, "create_mod_note")
    order.attach_mock(calls.record_mod_action, "record_mod_action")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")

    note = await _add(service)

    assert note is calls.create_mod_note.return_value
    assert note.subject is calls.get_user_by_username.return_value
    assert note.post is None
    assert note.comment is None
    calls.get_user_by_username.assert_awaited_once_with(session, "subject")
    calls.get_post.assert_not_awaited()
    assert order.mock_calls == [
        call.create_mod_note(
            session,
            user_id=SUBJECT_ID,
            author_id=HOLDER.id,
            note_type=ModNoteType.SPAM_WARNING,
            text="links to spam",
            post_id=None,
            comment_id=None,
        ),
        call.record_mod_action(
            session,
            action=ModAction.MOD_NOTE_ADDED,
            actor_id=HOLDER.id,
            target_user_id=SUBJECT_ID,
            post_id=None,
            comment_id=None,
            details={"type": "spam_warning", "note_id": 41},
        ),
        call.record_audit_event(
            session,
            action=AuditAction.MOD_NOTE_ADDED,
            origin=ORIGIN,
            actor_id=HOLDER.id,
            target_user_id=SUBJECT_ID,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]


async def test_add_from_post(service: ModNoteService, session: MagicMock, calls: Calls) -> None:
    post = _post()
    calls.get_post.return_value = post
    calls.create_mod_note.return_value = ModNote(id=41, slug="nt1234", post_id=3)

    note = await _add(service, post_slug="ABC12")

    assert note.post is post
    calls.get_post.assert_awaited_once_with(session, "ABC12")
    calls.get_comment.assert_not_awaited()
    assert calls.create_mod_note.await_args.kwargs["post_id"] == 3
    assert calls.create_mod_note.await_args.kwargs["comment_id"] is None
    assert calls.record_mod_action.await_args.kwargs["post_id"] == 3


async def test_add_from_comment(service: ModNoteService, session: MagicMock, calls: Calls) -> None:
    post, comment = _post(), _comment()
    calls.get_post.return_value = post
    calls.get_comment.return_value = comment
    calls.create_mod_note.return_value = ModNote(id=41, slug="nt1234", post_id=3, comment_id=11)

    note = await _add(service, post_slug="abc12", comment_slug="K3X9QA")

    assert note.post is post
    assert note.comment is comment
    calls.get_comment.assert_awaited_once_with(session, post, "K3X9QA", with_users=True)
    assert calls.create_mod_note.await_args.kwargs["post_id"] == 3
    assert calls.create_mod_note.await_args.kwargs["comment_id"] == 11
    assert calls.record_mod_action.await_args.kwargs["post_id"] == 3
    assert calls.record_mod_action.await_args.kwargs["comment_id"] == 11


async def test_add_comment_on_other_users_post(service: ModNoteService, calls: Calls) -> None:
    calls.get_post.return_value = _post(user_id=99)
    calls.get_comment.return_value = _comment()

    await _add(service, post_slug="abc12", comment_slug="k3x9qa")

    calls.create_mod_note.assert_awaited_once()


async def test_add_type_only(service: ModNoteService, calls: Calls) -> None:
    await _add(service, note_type=ModNoteType.HELPFUL_USER, text="   ")

    assert calls.create_mod_note.await_args.kwargs["text"] is None


@pytest.mark.parametrize("text", ["", "   "])
async def test_add_general_needs_text(
    service: ModNoteService, session: MagicMock, calls: Calls, text: str
) -> None:
    calls.get_post.return_value = _post()
    calls.get_comment.return_value = _comment()

    with pytest.raises(ModNoteInvalid) as caught:
        await _add(
            service,
            note_type=ModNoteType.GENERAL,
            text=text,
            post_slug="abc12",
            comment_slug="k3x9qa",
        )

    assert caught.value.subject is calls.get_user_by_username.return_value
    assert caught.value.values == {
        "type": "general",
        "text": text,
        "post": "abc12",
        "comment": "k3x9qa",
    }
    assert caught.value.errors == {"text": "General notes need text."}
    _nothing_written(session, calls)


async def test_add_text_too_long(service: ModNoteService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(ModNoteInvalid) as caught:
        await _add(service, text="x" * 1001)

    assert caught.value.values == {
        "type": "spam_warning",
        "text": "x" * 1001,
        "post": "",
        "comment": "",
    }
    assert caught.value.errors == {"text": "Notes may be at most 1000 characters."}
    _nothing_written(session, calls)


async def test_add_line_break(service: ModNoteService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(ModNoteInvalid) as caught:
        await _add(service, text="a\nb")

    assert caught.value.errors == {"text": "Notes can't contain line breaks or control characters."}
    _nothing_written(session, calls)


async def test_add_needs_grant(service: ModNoteService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(NotAllowed):
        await _add(service, _holder(Grant.POST_REMOVE))

    calls.get_user_by_username.assert_not_awaited()
    _nothing_written(session, calls)


async def test_add_about_self_allowed(service: ModNoteService, calls: Calls) -> None:
    actor = _holder(Grant.USER_MOD_NOTES, user_id=SUBJECT_ID)

    await _add(service, actor)

    assert calls.create_mod_note.await_args.kwargs["author_id"] == SUBJECT_ID


async def test_add_about_admin_allowed(service: ModNoteService, calls: Calls) -> None:
    calls.get_user_by_username.return_value = User(id=SUBJECT_ID, username="Subject", is_admin=True)

    await _add(service)

    calls.create_mod_note.assert_awaited_once()


async def test_add_by_holder_of_all(service: ModNoteService, calls: Calls) -> None:
    await _add(service, _holder(Grant.ALL))

    calls.create_mod_note.assert_awaited_once()


async def test_add_deleted_subject(
    service: ModNoteService, session: MagicMock, calls: Calls
) -> None:
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await _add(service)

    _nothing_written(session, calls)


async def test_add_unknown_post(service: ModNoteService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(PostNotFound):
        await _add(service, post_slug="nope00")

    _nothing_written(session, calls)


async def test_add_item_author_mismatch(
    service: ModNoteService, session: MagicMock, calls: Calls
) -> None:
    calls.get_post.return_value = _post(user_id=99)
    with pytest.raises(PostNotFound):
        await _add(service, post_slug="abc12")

    calls.get_post.return_value = _post()
    calls.get_comment.return_value = _comment(user_id=99)
    with pytest.raises(CommentNotFound):
        await _add(service, post_slug="abc12", comment_slug="k3x9qa")

    _nothing_written(session, calls)


async def test_add_comment_wrong_post(
    service: ModNoteService, session: MagicMock, calls: Calls
) -> None:
    calls.get_post.return_value = _post()

    with pytest.raises(CommentNotFound):
        await _add(service, post_slug="abc12", comment_slug="k3x9qa")

    _nothing_written(session, calls)


async def test_add_comment_without_post(
    service: ModNoteService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(PostNotFound):
        await _add(service, comment_slug="k3x9qa")

    calls.get_post.assert_not_awaited()
    calls.get_comment.assert_not_awaited()
    _nothing_written(session, calls)


async def test_add_item_not_visible(
    service: ModNoteService, session: MagicMock, calls: Calls
) -> None:
    calls.get_post.return_value = _post(removed_at=EARLIER)
    with pytest.raises(PostNotFound):
        await _add(service, post_slug="abc12")

    calls.get_post.return_value = _post()
    calls.get_comment.return_value = _comment(deleted_at=EARLIER)
    with pytest.raises(CommentNotFound):
        await _add(service, post_slug="abc12", comment_slug="k3x9qa")

    _nothing_written(session, calls)


async def test_add_removed_item_holder(service: ModNoteService, calls: Calls) -> None:
    calls.get_post.return_value = _post(removed_at=EARLIER)

    await _add(service, _holder(Grant.USER_MOD_NOTES, Grant.POST_REMOVE), post_slug="abc12")

    calls.create_mod_note.assert_awaited_once()


async def test_add_deleted_item_admin(service: ModNoteService, calls: Calls) -> None:
    calls.get_post.return_value = _post()
    calls.get_comment.return_value = _comment(deleted_at=EARLIER)

    await _add(service, _holder(is_admin=True), post_slug="abc12", comment_slug="k3x9qa")

    calls.create_mod_note.assert_awaited_once()


# history


def _note(**values: object) -> ModNote:
    note = ModNote(
        id=41,
        slug="nt1234",
        user_id=SUBJECT_ID,
        author_id=HOLDER.id,
        type="spam_warning",
        text="x",
        created_at=AT,
        post_id=None,
        comment_id=None,
    )
    set_committed_value(note, "author", HOLDER)
    set_committed_value(note, "post", values.pop("post", None))
    set_committed_value(note, "comment", values.pop("comment", None))
    for name, value in values.items():
        setattr(note, name, value)
    return note


async def test_history_order_and_links(
    service: ModNoteService, session: MagicMock, calls: Calls
) -> None:
    post, comment = _post(), _comment()
    on_comment = _note(slug="nt0003", post=post, comment=comment)
    on_post = _note(slug="nt0002", post=post)
    plain = _note(slug="nt0001")
    calls.list_mod_notes.return_value = [on_comment, on_post, plain]

    subject, views = await service.history(HOLDER, "subject")

    assert subject is calls.get_user_by_username.return_value
    calls.get_user_by_username.assert_awaited_once_with(session, "subject")
    calls.list_mod_notes.assert_awaited_once_with(session, SUBJECT_ID)
    assert views == [
        ModNoteView(on_comment, f"{post.url_path}#comment-k3x9qa", None, True),
        ModNoteView(on_post, post.url_path, None, True),
        ModNoteView(plain, None, None, True),
    ]


async def test_history_hidden_item_link(service: ModNoteService, calls: Calls) -> None:
    calls.list_mod_notes.return_value = [
        _note(post=_post(deleted_at=EARLIER)),
        _note(post=_post(deleted_at=EARLIER, title=None)),
        _note(post=_post(removed_at=EARLIER)),
        _note(post=_post(), comment=_comment(deleted_at=EARLIER)),
        _note(post=_post(), comment=_comment(removed_at=EARLIER)),
        _note(post=_post(removed_at=EARLIER), comment=_comment()),
    ]

    _, views = await service.history(HOLDER, "subject")

    assert [(view.item_url, view.item_hidden) for view in views] == [
        (None, "[deleted]"),
        (None, "[deleted]"),
        (None, "[removed]"),
        (None, "[deleted]"),
        (None, "[removed]"),
        (None, "[removed]"),
    ]


async def test_history_deleted_writer(service: ModNoteService, calls: Calls) -> None:
    note = _note()
    set_committed_value(note, "author", User(id=HOLDER.id, deleted_at=EARLIER))
    calls.list_mod_notes.return_value = [note]

    _, views = await service.history(HOLDER, "subject")

    assert views[0].note.author.deleted_at == EARLIER


async def test_history_about_self_allowed(service: ModNoteService, calls: Calls) -> None:
    viewer = _holder(Grant.USER_MOD_NOTES, user_id=SUBJECT_ID)
    calls.list_mod_notes.return_value = [_note()]

    _, views = await service.history(viewer, "subject")

    assert len(views) == 1


async def test_history_needs_grant(service: ModNoteService, calls: Calls) -> None:
    with pytest.raises(NotAllowed):
        await service.history(_holder(Grant.POST_REMOVE), "subject")

    calls.get_user_by_username.assert_not_awaited()
    calls.list_mod_notes.assert_not_awaited()


async def test_history_unknown_user(service: ModNoteService, calls: Calls) -> None:
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await service.history(HOLDER, "nobody")

    calls.list_mod_notes.assert_not_awaited()


async def test_history_deletable_flags(service: ModNoteService, calls: Calls) -> None:
    calls.list_mod_notes.return_value = [_note()]

    for viewer, deletable in [
        (HOLDER, True),
        (_holder(is_admin=True, user_id=1), True),
        (_holder(Grant.USER_MOD_NOTES, user_id=5), False),
    ]:
        _, views = await service.history(viewer, "subject")
        assert views[0].deletable is deletable


# deleting


async def _delete(service: ModNoteService, actor: User) -> User:
    return await service.delete(actor=actor, username="subject", slug="NT1234", origin=ORIGIN)


async def test_delete_writer(service: ModNoteService, session: MagicMock, calls: Calls) -> None:
    note = _note()
    calls.lock_mod_note.return_value = note
    order = MagicMock()
    order.attach_mock(calls.delete_mod_note, "delete_mod_note")
    order.attach_mock(calls.record_mod_action, "record_mod_action")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")

    assert await _delete(service, HOLDER) is calls.get_user_by_username.return_value

    calls.lock_mod_note.assert_awaited_once_with(session, user_id=SUBJECT_ID, slug="NT1234")
    assert order.mock_calls == [
        call.delete_mod_note(session, note),
        call.record_mod_action(
            session,
            action=ModAction.MOD_NOTE_DELETED,
            actor_id=HOLDER.id,
            target_user_id=SUBJECT_ID,
            details={"type": "spam_warning"},
        ),
        call.record_audit_event(
            session,
            action=AuditAction.MOD_NOTE_DELETED,
            origin=ORIGIN,
            actor_id=HOLDER.id,
            target_user_id=SUBJECT_ID,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]


async def test_delete_admin(service: ModNoteService, calls: Calls) -> None:
    note = _note()
    calls.lock_mod_note.return_value = note

    await _delete(service, _holder(is_admin=True, user_id=1))

    calls.delete_mod_note.assert_awaited_once()
    assert calls.record_mod_action.await_args.kwargs["actor_id"] == 1


async def test_delete_other_holder(
    service: ModNoteService, session: MagicMock, calls: Calls
) -> None:
    calls.lock_mod_note.return_value = _note()

    with pytest.raises(NotAllowed):
        await _delete(service, _holder(Grant.USER_MOD_NOTES, user_id=5))

    _nothing_written(session, calls)


async def test_delete_writer_without_grant(
    service: ModNoteService, session: MagicMock, calls: Calls
) -> None:
    calls.lock_mod_note.return_value = _note()

    with pytest.raises(NotAllowed):
        await _delete(service, _holder(user_id=HOLDER.id))

    calls.lock_mod_note.assert_not_awaited()
    _nothing_written(session, calls)


async def test_delete_unknown_user(
    service: ModNoteService, session: MagicMock, calls: Calls
) -> None:
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await _delete(service, HOLDER)

    calls.lock_mod_note.assert_not_awaited()
    _nothing_written(session, calls)


async def test_delete_unknown_note(
    service: ModNoteService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ModNoteNotFound):
        await _delete(service, HOLDER)

    _nothing_written(session, calls)


async def test_delete_log_has_no_text(service: ModNoteService, calls: Calls) -> None:
    calls.lock_mod_note.return_value = _note(text="secret words")

    await _delete(service, HOLDER)

    assert "secret words" not in repr(calls.record_mod_action.await_args)
    assert "secret words" not in repr(calls.record_audit_event.call_args)


# summaries


async def test_summaries(service: ModNoteService, session: MagicMock, calls: Calls) -> None:
    calls.summarize_mod_notes.return_value = {
        7: ModNoteSummaryRow(3, "spam_warning", "x", AT),
        8: ModNoteSummaryRow(1, "retired_type", None, EARLIER),
    }

    assert await service.summaries(HOLDER, {7, 8, 9}) == {
        7: ModNoteSummary(3, "spam_warning", "Spam warning", "x", AT),
        8: ModNoteSummary(1, "retired_type", "retired_type", None, EARLIER),
    }
    calls.summarize_mod_notes.assert_awaited_once_with(session, {7, 8, 9})


async def test_summaries_empty_without_grant(service: ModNoteService, calls: Calls) -> None:
    assert await service.summaries(None, {7}) == {}
    assert await service.summaries(_holder(Grant.POST_REMOVE), {7}) == {}
    calls.summarize_mod_notes.assert_not_awaited()


async def test_summary_one_user(service: ModNoteService, session: MagicMock, calls: Calls) -> None:
    calls.summarize_mod_notes.return_value = {7: ModNoteSummaryRow(2, "ban", None, AT)}

    assert await service.summary(HOLDER, 7) == ModNoteSummary(2, "ban", "Ban", None, AT)
    calls.summarize_mod_notes.assert_awaited_once_with(session, {7})

    calls.summarize_mod_notes.return_value = {}
    assert await service.summary(HOLDER, 7) is None
