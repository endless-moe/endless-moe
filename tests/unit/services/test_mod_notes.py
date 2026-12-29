from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, call

import pytest

from endless_moe.data.comments import CommentNotFound
from endless_moe.data.mod_notes import ModNoteNotFound, ModNoteSummaryRow
from endless_moe.data.posts import PostNotFound
from endless_moe.data.users import UserNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import ModActionEntry, ModNote, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.mod_action import ModAction
from endless_moe.models.mod_note import ModNoteType
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services import mod_notes as mod_notes_module
from endless_moe.services.mod_notes import (
    ModNoteInvalid,
    ModNoteService,
    ModNoteSummary,
    ModNoteView,
)
from tests.unit.builders import make_comment, make_post, make_user, make_viewer
from tests.unit.mocks import patch_calls

ORIGIN = Origin("203.0.113.5", "UA")
AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
EARLIER = datetime(2026, 11, 19, tzinfo=UTC)
SUBJECT_ID = 7

HOLDER = make_viewer(Grant.USER_MOD_NOTES, id=9)
ADMIN = make_viewer(id=1, is_admin=True)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        mod_notes_module,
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
    calls.get_user_by_username.return_value = make_user(id=SUBJECT_ID)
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
    return ModNoteService(session)


def _set_items(
    calls: SimpleNamespace, post: dict[str, Any] | None, comment: dict[str, Any] | None
) -> None:
    """Make the service find post 3 and comment 11 by the subject. One that's None isn't found."""
    subject = make_user(id=SUBJECT_ID)
    if post is not None:
        calls.get_post.return_value = make_post(**{"id": 3, "user": subject, **post})
    if comment is not None:
        calls.get_comment.return_value = make_comment(**{"id": 11, "user": subject, **comment})


def _note(**values: Any) -> ModNote:
    defaults = {
        "id": 41,
        "slug": "nt1234",
        "user_id": SUBJECT_ID,
        "author_id": HOLDER.id,
        "author": make_user(id=HOLDER.id),
        "type": "spam_warning",
        "text": "x",
        "created_at": AT,
        "post": None,
        "comment": None,
    }
    return ModNote(**(defaults | values))


async def _add(
    service: ModNoteService,
    actor: Viewer = HOLDER,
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


async def _history(
    service: ModNoteService, viewer: Viewer = HOLDER
) -> tuple[User, list[ModNoteView]]:
    return await service.history(viewer, "subject")


async def _delete(service: ModNoteService, actor: Viewer = HOLDER) -> User:
    return await service.delete(actor=actor, username="subject", slug="NT1234", origin=ORIGIN)


def _nothing_written(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.create_mod_note.assert_not_awaited()
    calls.delete_mod_note.assert_not_awaited()
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


# several operations


@pytest.mark.parametrize("operation", [_add, _history, _delete])
@pytest.mark.parametrize(
    "viewer",
    [make_viewer(id=HOLDER.id), make_viewer(Grant.POST_REMOVE, id=HOLDER.id)],
    ids=["no-grants", "other-grant"],
)
async def test_needs_grant(
    service: ModNoteService,
    session: MagicMock,
    calls: SimpleNamespace,
    operation: Callable[..., Awaitable[object]],
    viewer: Viewer,
) -> None:
    # the viewer wrote this note before losing the grant
    calls.lock_mod_note.return_value = _note()

    with pytest.raises(NotAllowed):
        await operation(service, viewer)

    calls.get_user_by_username.assert_not_awaited()
    calls.list_mod_notes.assert_not_awaited()
    calls.lock_mod_note.assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize("operation", [_add, _history, _delete])
async def test_unknown_user(
    service: ModNoteService,
    session: MagicMock,
    calls: SimpleNamespace,
    operation: Callable[..., Awaitable[object]],
) -> None:
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await operation(service)

    calls.list_mod_notes.assert_not_awaited()
    calls.lock_mod_note.assert_not_awaited()
    _nothing_written(session, calls)


# adding


async def test_add_from_user_page(
    service: ModNoteService, session: MagicMock, calls: SimpleNamespace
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


async def test_add_from_post(
    service: ModNoteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(id=3, user=make_user(id=SUBJECT_ID))
    calls.get_post.return_value = post
    calls.create_mod_note.return_value = ModNote(id=41, slug="nt1234", post_id=3)

    note = await _add(service, post_slug="ABC12")

    assert note.post is post
    calls.get_post.assert_awaited_once_with(session, "ABC12")
    calls.get_comment.assert_not_awaited()
    assert calls.create_mod_note.await_args.kwargs["post_id"] == 3
    assert calls.create_mod_note.await_args.kwargs["comment_id"] is None
    assert calls.record_mod_action.await_args.kwargs["post_id"] == 3


async def test_add_from_comment(
    service: ModNoteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    # only the comment is by the subject
    post = make_post(id=3, user=make_user(id=99))
    comment = make_comment(id=11, user=make_user(id=SUBJECT_ID))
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


async def test_add_type_only(service: ModNoteService, calls: SimpleNamespace) -> None:
    await _add(service, note_type=ModNoteType.HELPFUL_USER, text="   ")

    assert calls.create_mod_note.await_args.kwargs["text"] is None


@pytest.mark.parametrize("text", ["", "   "])
async def test_add_general_needs_text(
    service: ModNoteService, session: MagicMock, calls: SimpleNamespace, text: str
) -> None:
    _set_items(calls, {}, {})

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


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("x" * 1001, "Notes may be at most 1000 characters."),
        ("a\nb", "Notes can't contain line breaks or control characters."),
    ],
    ids=["too-long", "line-break"],
)
async def test_add_invalid_text(
    service: ModNoteService, session: MagicMock, calls: SimpleNamespace, text: str, error: str
) -> None:
    with pytest.raises(ModNoteInvalid) as caught:
        await _add(service, text=text)

    assert caught.value.values == {
        "type": "spam_warning",
        "text": text,
        "post": "",
        "comment": "",
    }
    assert caught.value.errors == {"text": error}
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("actor", "is_admin"),
    [
        (make_viewer(Grant.USER_MOD_NOTES, id=SUBJECT_ID), False),
        (HOLDER, True),
        (make_viewer(Grant.ALL, id=9), False),
    ],
    ids=["about-self", "about-admin", "holder-of-all"],
)
async def test_add_allowed(
    service: ModNoteService, calls: SimpleNamespace, actor: Viewer, is_admin: bool
) -> None:
    calls.get_user_by_username.return_value = make_user(id=SUBJECT_ID, is_admin=is_admin)

    await _add(service, actor)

    calls.create_mod_note.assert_awaited_once()
    assert calls.create_mod_note.await_args.kwargs["author_id"] == actor.id


@pytest.mark.parametrize(
    ("post", "comment", "comment_slug", "error"),
    [
        (None, None, None, PostNotFound),
        ({"user_id": 99}, None, None, PostNotFound),
        ({"removed_at": EARLIER}, None, None, PostNotFound),
        ({}, None, "k3x9qa", CommentNotFound),
        ({}, {"user_id": 99}, "k3x9qa", CommentNotFound),
        ({}, {"deleted_at": EARLIER}, "k3x9qa", CommentNotFound),
    ],
    ids=[
        "unknown-post",
        "post-author",
        "removed-post",
        "unknown-comment",
        "comment-author",
        "deleted-comment",
    ],
)
async def test_add_item_refused(
    service: ModNoteService,
    session: MagicMock,
    calls: SimpleNamespace,
    post: dict[str, Any] | None,
    comment: dict[str, Any] | None,
    comment_slug: str | None,
    error: type[Exception],
) -> None:
    # a holder of "Mod notes" alone can't see removed or deleted items
    _set_items(calls, post, comment)

    with pytest.raises(error):
        await _add(service, post_slug="abc12", comment_slug=comment_slug)

    _nothing_written(session, calls)


async def test_add_comment_without_post(
    service: ModNoteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    with pytest.raises(PostNotFound):
        await _add(service, comment_slug="k3x9qa")

    calls.get_post.assert_not_awaited()
    calls.get_comment.assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("actor", "post", "comment", "comment_slug"),
    [
        (
            make_viewer(Grant.USER_MOD_NOTES, Grant.POST_REMOVE, id=9),
            {"removed_at": EARLIER},
            None,
            None,
        ),
        (ADMIN, {}, {"deleted_at": EARLIER}, "k3x9qa"),
    ],
    ids=["removed-post-holder", "deleted-comment-admin"],
)
async def test_add_hidden_item_visible_to_actor(
    service: ModNoteService,
    calls: SimpleNamespace,
    actor: Viewer,
    post: dict[str, Any],
    comment: dict[str, Any] | None,
    comment_slug: str | None,
) -> None:
    _set_items(calls, post, comment)

    await _add(service, actor, post_slug="abc12", comment_slug=comment_slug)

    calls.create_mod_note.assert_awaited_once()


# history


async def test_history_order_and_links(
    service: ModNoteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post, comment = make_post(), make_comment(slug="k3x9qa")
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


async def test_history_hidden_item_link(service: ModNoteService, calls: SimpleNamespace) -> None:
    calls.list_mod_notes.return_value = [
        _note(post=make_post(deleted_at=EARLIER)),
        _note(post=make_post(deleted_at=EARLIER, title=None)),
        _note(post=make_post(removed_at=EARLIER)),
        _note(post=make_post(), comment=make_comment(deleted_at=EARLIER)),
        _note(post=make_post(), comment=make_comment(removed_at=EARLIER)),
        _note(post=make_post(removed_at=EARLIER), comment=make_comment()),
    ]

    _, views = await _history(service)

    assert [(view.item_url, view.item_hidden) for view in views] == [
        (None, "[deleted]"),
        (None, "[deleted]"),
        (None, "[removed]"),
        (None, "[deleted]"),
        (None, "[removed]"),
        (None, "[removed]"),
    ]


async def test_history_deleted_writer(service: ModNoteService, calls: SimpleNamespace) -> None:
    writer = make_user(id=HOLDER.id, username=None, deleted_at=EARLIER)
    calls.list_mod_notes.return_value = [_note(author=writer)]

    _, views = await _history(service)

    assert views[0].note.author.deleted_at == EARLIER


@pytest.mark.parametrize(
    ("viewer", "deletable"),
    [
        (HOLDER, True),
        (ADMIN, True),
        (make_viewer(Grant.USER_MOD_NOTES, id=5), False),
        (make_viewer(Grant.USER_MOD_NOTES, id=SUBJECT_ID), False),
    ],
    ids=["writer", "admin", "other-holder", "subject"],
)
async def test_history_deletable(
    service: ModNoteService, calls: SimpleNamespace, viewer: Viewer, deletable: bool
) -> None:
    calls.list_mod_notes.return_value = [_note()]

    _, views = await _history(service, viewer)

    assert [view.deletable for view in views] == [deletable]


# deleting


@pytest.mark.parametrize("actor", [HOLDER, ADMIN], ids=["writer", "admin"])
async def test_delete(
    service: ModNoteService, session: MagicMock, calls: SimpleNamespace, actor: Viewer
) -> None:
    note = _note(text="secret words")
    calls.lock_mod_note.return_value = note
    order = MagicMock()
    order.attach_mock(calls.delete_mod_note, "delete_mod_note")
    order.attach_mock(calls.record_mod_action, "record_mod_action")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")

    assert await _delete(service, actor) is calls.get_user_by_username.return_value

    calls.lock_mod_note.assert_awaited_once_with(session, user_id=SUBJECT_ID, slug="NT1234")
    assert order.mock_calls == [
        call.delete_mod_note(session, note),
        call.record_mod_action(
            session,
            action=ModAction.MOD_NOTE_DELETED,
            actor_id=actor.id,
            target_user_id=SUBJECT_ID,
            details={"type": "spam_warning"},
        ),
        call.record_audit_event(
            session,
            action=AuditAction.MOD_NOTE_DELETED,
            origin=ORIGIN,
            actor_id=actor.id,
            target_user_id=SUBJECT_ID,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]
    assert "secret words" not in repr(calls.record_mod_action.await_args)
    assert "secret words" not in repr(calls.record_audit_event.call_args)


async def test_delete_other_holder(
    service: ModNoteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.lock_mod_note.return_value = _note()

    with pytest.raises(NotAllowed):
        await _delete(service, make_viewer(Grant.USER_MOD_NOTES, id=5))

    _nothing_written(session, calls)


async def test_delete_unknown_note(
    service: ModNoteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    with pytest.raises(ModNoteNotFound):
        await _delete(service, HOLDER)

    _nothing_written(session, calls)


# summaries


async def test_summaries(
    service: ModNoteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.summarize_mod_notes.return_value = {
        7: ModNoteSummaryRow(3, "spam_warning", "x", AT),
        8: ModNoteSummaryRow(1, "retired_type", None, EARLIER),
    }

    assert await service.summaries(HOLDER, {7, 8, 9}) == {
        7: ModNoteSummary(3, "spam_warning", "Spam warning", "x", AT),
        8: ModNoteSummary(1, "retired_type", "retired_type", None, EARLIER),
    }
    calls.summarize_mod_notes.assert_awaited_once_with(session, {7, 8, 9})


@pytest.mark.parametrize(
    "viewer", [None, make_viewer(Grant.POST_REMOVE)], ids=["logged-out", "other-grant"]
)
async def test_summaries_without_grant(
    service: ModNoteService, calls: SimpleNamespace, viewer: Viewer | None
) -> None:
    assert await service.summaries(viewer, {7}) == {}
    calls.summarize_mod_notes.assert_not_awaited()


@pytest.mark.parametrize(
    ("rows", "summary"),
    [
        ({7: ModNoteSummaryRow(2, "ban", None, AT)}, ModNoteSummary(2, "ban", "Ban", None, AT)),
        ({}, None),
    ],
    ids=["notes", "without-notes"],
)
async def test_summary_one_user(
    service: ModNoteService,
    session: MagicMock,
    calls: SimpleNamespace,
    rows: dict[int, ModNoteSummaryRow],
    summary: ModNoteSummary | None,
) -> None:
    calls.summarize_mod_notes.return_value = rows

    assert await service.summary(HOLDER, 7) == summary
    calls.summarize_mod_notes.assert_awaited_once_with(session, {7})
