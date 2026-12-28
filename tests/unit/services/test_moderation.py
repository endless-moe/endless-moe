from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, call

import pytest

from endless_moe.data.comments import CommentNotFound
from endless_moe.data.groups import GroupNotFound
from endless_moe.data.posts import PostNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import Comment, Group, ModActionEntry, Post, PostLogEntry
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.mod_action import ModAction
from endless_moe.models.post import DistinguishedAs
from endless_moe.models.post_log import PostLogAction
from endless_moe.models.report import ReportOutcome
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services import moderation as moderation_module
from endless_moe.services.moderation import ModerationService
from endless_moe.services.posts import PostingRestricted
from tests.unit.builders import make_comment, make_post, make_user, make_viewer
from tests.unit.mocks import patch_calls

ORIGIN = Origin("203.0.113.5", "UA")
EARLIER = datetime(2026, 11, 17, tzinfo=UTC)
# also `make_viewer`'s default id, so a viewer without an id wrote the item
AUTHOR_ID = 7
ADMIN = make_viewer(id=1, is_admin=True)
KINDS = ["post", "comment"]

type Operation = Callable[..., Awaitable[Post | Comment]]


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        moderation_module,
        "get_post",
        "get_comment",
        "get_group",
        "record_post_log_entry",
        "record_mod_action",
        "record_audit_event",
        "close_open_reports",
        "get_user",
        "refresh_post_activity",
    )
    calls.get_post.return_value = None
    calls.get_comment.return_value = None
    calls.get_group.return_value = None
    calls.record_post_log_entry.return_value = PostLogEntry(id=21)
    calls.record_mod_action.return_value = ModActionEntry(id=31)
    calls.record_audit_event.return_value = None
    calls.close_open_reports.return_value = 0
    calls.get_user.return_value = make_user(id=9, username="Mod")
    calls.refresh_post_activity.return_value = None
    return calls


@pytest.fixture
def service(session: MagicMock) -> ModerationService:
    return ModerationService(session)


def _set_item(calls: SimpleNamespace, kind: str, **values: Any) -> Post | Comment:
    """Return post 3 or comment 11 by `AUTHOR_ID`, which the service then finds."""
    user = make_user(id=AUTHOR_ID)
    if kind == "post":
        post = make_post(**{"id": 3, "user": user, **values})
        calls.get_post.return_value = post
        return post
    comment = make_comment(**{"id": 11, "user": user, **values})
    calls.get_comment.return_value = comment
    return comment


def _read(calls: SimpleNamespace, kind: str) -> MagicMock:
    read: MagicMock = calls.get_post if kind == "post" else calls.get_comment
    return read


def _nothing_written(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.record_post_log_entry.assert_not_awaited()
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    calls.close_open_reports.assert_not_awaited()
    calls.refresh_post_activity.assert_not_awaited()
    session.commit.assert_not_awaited()


def _order(session: MagicMock, calls: SimpleNamespace) -> MagicMock:
    order = MagicMock()
    order.attach_mock(calls.record_post_log_entry, "record_post_log_entry")
    order.attach_mock(calls.record_mod_action, "record_mod_action")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(calls.refresh_post_activity, "refresh_post_activity")
    order.attach_mock(session.commit, "commit")
    return order


async def _remove(
    service: ModerationService,
    kind: str,
    actor: Viewer,
    *,
    removed: bool = True,
    reason: str = " spam ",
) -> Post | Comment:
    if kind == "post":
        return await service.set_post_removed(
            actor=actor, slug="ABC12", removed=removed, reason=reason, origin=ORIGIN
        )
    return await service.set_comment_removed(
        actor=actor,
        post=make_post(id=3),
        slug="K3X9QA",
        removed=removed,
        reason=reason,
        origin=ORIGIN,
    )


async def _lock(
    service: ModerationService,
    kind: str,
    actor: Viewer,
    *,
    locked: bool = True,
    reason: str = " heated ",
) -> Post | Comment:
    if kind == "post":
        return await service.set_post_locked(
            actor=actor, slug="ABC12", locked=locked, reason=reason, origin=ORIGIN
        )
    return await service.set_comment_locked(
        actor=actor,
        post=make_post(id=3),
        slug="K3X9QA",
        locked=locked,
        reason=reason,
        origin=ORIGIN,
    )


async def _delete(
    service: ModerationService, kind: str, actor: Viewer, *, reason: str = " spam "
) -> Post | Comment:
    if kind == "post":
        return await service.admin_delete_post(
            actor=actor, slug="ABC12", reason=reason, origin=ORIGIN
        )
    return await service.admin_delete_comment(
        actor=actor, post=make_post(id=3), slug="K3X9QA", reason=reason, origin=ORIGIN
    )


async def _distinguish(
    service: ModerationService,
    kind: str,
    actor: Viewer,
    distinguished_as: DistinguishedAs | None = DistinguishedAs.MODERATOR,
) -> Post | Comment:
    if kind == "post":
        return await service.set_post_distinguished(
            actor=actor, slug="ABC12", distinguished_as=distinguished_as, origin=ORIGIN
        )
    return await service.set_comment_distinguished(
        actor=actor,
        post=make_post(id=3),
        slug="K3X9QA",
        distinguished_as=distinguished_as,
        origin=ORIGIN,
    )


# several operations


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("operation", [_remove, _lock, _delete])
async def test_reason_too_long(
    service: ModerationService,
    session: MagicMock,
    calls: SimpleNamespace,
    kind: str,
    operation: Operation,
) -> None:
    with pytest.raises(ValueError, match="at most 500"):
        await operation(service, kind, ADMIN, reason="a" * 501)

    _read(calls, kind).assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("kind", "error", "message"),
    [
        ("post", PostNotFound, "no post ABC12"),
        ("comment", CommentNotFound, "no comment K3X9QA"),
    ],
    ids=KINDS,
)
@pytest.mark.parametrize("operation", [_remove, _lock, _delete, _distinguish])
async def test_unknown_item(
    service: ModerationService,
    session: MagicMock,
    calls: SimpleNamespace,
    kind: str,
    error: type[Exception],
    message: str,
    operation: Operation,
) -> None:
    with pytest.raises(error) as caught:
        await operation(service, kind, ADMIN)

    assert str(caught.value) == message
    _nothing_written(session, calls)


# only the item's own id is given: reports on a post's comments stay open
@pytest.mark.parametrize(
    ("kind", "target"),
    [("post", {"post_id": 3}), ("comment", {"comment_id": 11})],
    ids=KINDS,
)
@pytest.mark.parametrize(
    ("operation", "actor", "closed_at"),
    [
        (_remove, make_viewer(Grant.POST_REMOVE, Grant.COMMENT_REMOVE, id=9), "removed_at"),
        (_delete, ADMIN, "deleted_at"),
    ],
    ids=["remove", "delete"],
)
async def test_closes_reports(
    service: ModerationService,
    session: MagicMock,
    calls: SimpleNamespace,
    kind: str,
    target: dict[str, int],
    operation: Operation,
    actor: Viewer,
    closed_at: str,
) -> None:
    item = _set_item(calls, kind)
    order = MagicMock()
    order.attach_mock(calls.close_open_reports, "close_open_reports")
    order.attach_mock(session.commit, "commit")

    await operation(service, kind, actor)

    assert order.mock_calls == [
        call.close_open_reports(
            session,
            **target,
            outcome=ReportOutcome.REMOVED,
            closed_by_id=actor.id,
            at=getattr(item, closed_at),
        ),
        call.commit(),
    ]


# removing


async def test_set_post_removed(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(id=3, user=make_user(id=AUTHOR_ID))
    calls.get_post.return_value = post
    actor = make_viewer(Grant.POST_REMOVE, id=9)
    order = _order(session, calls)

    assert await _remove(service, "post", actor) is post

    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)
    assert post.removed_at is not None
    assert abs(datetime.now(UTC) - post.removed_at) < timedelta(minutes=1)
    assert (post.removed_by_id, post.removal_reason) == (9, "spam")
    # the remover's row, for rendering "Removed by"
    calls.get_user.assert_awaited_once_with(session, 9)
    assert post.removed_by is calls.get_user.return_value
    assert order.mock_calls == [
        call.record_post_log_entry(
            session, action=PostLogAction.POST_REMOVED, actor_id=9, post_id=3
        ),
        call.record_mod_action(
            session,
            action=ModAction.POST_REMOVED,
            actor_id=9,
            post_id=3,
            post_log_entry_id=21,
            reason="spam",
        ),
        call.record_audit_event(
            session,
            action=AuditAction.POST_REMOVED,
            origin=ORIGIN,
            actor_id=9,
            target_user_id=AUTHOR_ID,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]


async def test_set_comment_removed(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    comment = make_comment(id=11, user=make_user(id=AUTHOR_ID))
    calls.get_comment.return_value = comment
    actor = make_viewer(Grant.COMMENT_REMOVE, id=9)
    order = _order(session, calls)

    assert await _remove(service, "comment", actor) is comment

    assert calls.get_comment.await_args is not None
    assert calls.get_comment.await_args.args[2] == "K3X9QA"
    assert calls.get_comment.await_args.kwargs == {"lock": True, "with_users": True}
    assert comment.removed_at is not None
    assert abs(datetime.now(UTC) - comment.removed_at) < timedelta(minutes=1)
    assert (comment.removed_by_id, comment.removal_reason) == (9, "spam")
    calls.get_user.assert_awaited_once_with(session, 9)
    assert comment.removed_by is calls.get_user.return_value
    assert order.mock_calls == [
        call.record_mod_action(
            session,
            action=ModAction.COMMENT_REMOVED,
            actor_id=9,
            post_id=3,
            comment_id=11,
            reason="spam",
        ),
        call.record_audit_event(
            session,
            action=AuditAction.COMMENT_REMOVED,
            origin=ORIGIN,
            actor_id=9,
            target_user_id=AUTHOR_ID,
            details={"mod_action_id": 31},
        ),
        call.refresh_post_activity(session, {3}),
        call.commit(),
    ]
    calls.record_post_log_entry.assert_not_awaited()


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("reason", ["", "  "], ids=["empty", "blank"])
async def test_set_removed_no_reason(
    service: ModerationService, calls: SimpleNamespace, kind: str, reason: str
) -> None:
    item = _set_item(calls, kind)

    await _remove(
        service, kind, make_viewer(Grant.POST_REMOVE, Grant.COMMENT_REMOVE, id=9), reason=reason
    )

    assert item.removal_reason is None
    assert calls.record_mod_action.await_args is not None
    assert calls.record_mod_action.await_args.kwargs["reason"] is None


async def test_set_post_restored(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(id=3, removed_at=EARLIER, removed_by=make_user(id=4), removal_reason="a")
    calls.get_post.return_value = post

    await _remove(
        service, "post", make_viewer(Grant.POST_REMOVE, id=9), removed=False, reason="appealed"
    )

    assert (post.removed_at, post.removed_by_id, post.removal_reason) == (None, None, None)
    assert post.removed_by is None
    calls.record_post_log_entry.assert_awaited_once_with(
        session, action=PostLogAction.POST_UNREMOVED, actor_id=9, post_id=3
    )
    assert calls.record_mod_action.await_args is not None
    kwargs = calls.record_mod_action.await_args.kwargs
    assert (kwargs["action"], kwargs["reason"]) == (ModAction.POST_UNREMOVED, "appealed")
    assert calls.record_audit_event.call_args is not None
    assert calls.record_audit_event.call_args.kwargs["action"] == AuditAction.POST_UNREMOVED
    session.commit.assert_awaited_once()
    calls.close_open_reports.assert_not_awaited()


async def test_set_comment_restored(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    comment = make_comment(
        id=11, removed_at=EARLIER, removed_by=make_user(id=4), removal_reason="a"
    )
    calls.get_comment.return_value = comment

    await _remove(
        service,
        "comment",
        make_viewer(Grant.COMMENT_REMOVE, id=9),
        removed=False,
        reason="appealed",
    )

    assert (comment.removed_at, comment.removed_by_id, comment.removal_reason) == (
        None,
        None,
        None,
    )
    assert comment.removed_by is None
    assert calls.record_mod_action.await_args is not None
    kwargs = calls.record_mod_action.await_args.kwargs
    assert (kwargs["action"], kwargs["reason"]) == (ModAction.COMMENT_UNREMOVED, "appealed")
    assert calls.record_audit_event.call_args is not None
    assert calls.record_audit_event.call_args.kwargs["action"] == AuditAction.COMMENT_UNREMOVED
    session.commit.assert_awaited_once()
    calls.refresh_post_activity.assert_awaited_once_with(session, {3})
    calls.record_post_log_entry.assert_not_awaited()
    calls.close_open_reports.assert_not_awaited()


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("removed", "removed_at", "removed_by_id", "removal_reason"),
    [(True, EARLIER, 4, "a"), (False, None, None, None)],
    ids=["remove", "restore"],
)
async def test_set_removed_unchanged(
    service: ModerationService,
    session: MagicMock,
    calls: SimpleNamespace,
    kind: str,
    removed: bool,
    removed_at: datetime | None,
    removed_by_id: int | None,
    removal_reason: str | None,
) -> None:
    item = _set_item(
        calls,
        kind,
        removed_at=removed_at,
        removed_by_id=removed_by_id,
        removal_reason=removal_reason,
    )
    actor = make_viewer(Grant.POST_REMOVE, Grant.COMMENT_REMOVE, id=9)

    assert await _remove(service, kind, actor, removed=removed) is item

    # the first remover and reason stay
    assert item.removed_at == removed_at
    assert (item.removed_by_id, item.removal_reason) == (removed_by_id, removal_reason)
    _nothing_written(session, calls)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "actor",
    [ADMIN, make_viewer(Grant.ALL, id=9), make_viewer(Grant.POST_REMOVE, Grant.COMMENT_REMOVE)],
    ids=["admin", "all", "author"],
)
async def test_set_removed_allowed(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace, kind: str, actor: Viewer
) -> None:
    item = _set_item(calls, kind)

    await _remove(service, kind, actor)

    assert item.removed_by_id == actor.id
    session.commit.assert_awaited_once()


@pytest.mark.parametrize(
    ("kind", "fields", "actor", "error", "message", "reads"),
    [
        (
            "post",
            {},
            make_viewer(Grant.COMMENT_REMOVE, Grant.POST_LOCK, id=9),
            NotAllowed,
            "remove refused on post ABC12",
            0,
        ),
        (
            "post",
            {"deleted_at": EARLIER},
            make_viewer(Grant.POST_REMOVE, id=9),
            PostNotFound,
            "no post ABC12",
            1,
        ),
        (
            "comment",
            {},
            make_viewer(Grant.POST_REMOVE, Grant.COMMENT_LOCK, id=9),
            NotAllowed,
            "remove refused on comment K3X9QA",
            0,
        ),
        (
            "comment",
            {"deleted_at": EARLIER},
            make_viewer(Grant.COMMENT_REMOVE, id=9),
            CommentNotFound,
            "no comment K3X9QA",
            1,
        ),
    ],
    ids=["post-no-grant", "post-deleted", "comment-no-grant", "comment-deleted"],
)
async def test_set_removed_refused(
    service: ModerationService,
    session: MagicMock,
    calls: SimpleNamespace,
    kind: str,
    fields: dict[str, datetime],
    actor: Viewer,
    error: type[Exception],
    message: str,
    reads: int,
) -> None:
    _set_item(calls, kind, **fields)

    with pytest.raises(error) as caught:
        await _remove(service, kind, actor)

    assert str(caught.value) == message
    assert _read(calls, kind).await_count == reads
    _nothing_written(session, calls)


# locking


async def test_set_post_locked(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(id=3, user=make_user(id=AUTHOR_ID))
    calls.get_post.return_value = post
    order = _order(session, calls)

    assert await _lock(service, "post", make_viewer(Grant.POST_LOCK, id=9)) is post

    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)
    assert post.locked_at is not None
    assert abs(datetime.now(UTC) - post.locked_at) < timedelta(minutes=1)
    assert order.mock_calls == [
        call.record_post_log_entry(
            session, action=PostLogAction.POST_LOCKED, actor_id=9, post_id=3
        ),
        call.record_mod_action(
            session,
            action=ModAction.POST_LOCKED,
            actor_id=9,
            post_id=3,
            post_log_entry_id=21,
            reason="heated",
        ),
        call.record_audit_event(
            session,
            action=AuditAction.POST_LOCKED,
            origin=ORIGIN,
            actor_id=9,
            target_user_id=AUTHOR_ID,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]
    calls.close_open_reports.assert_not_awaited()


async def test_set_comment_locked(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    comment = make_comment(id=11, user=make_user(id=AUTHOR_ID))
    calls.get_comment.return_value = comment
    order = _order(session, calls)

    assert await _lock(service, "comment", make_viewer(Grant.COMMENT_LOCK, id=9)) is comment

    assert calls.get_comment.await_args is not None
    assert calls.get_comment.await_args.args[2] == "K3X9QA"
    assert calls.get_comment.await_args.kwargs == {"lock": True, "with_users": True}
    assert comment.locked_at is not None
    assert abs(datetime.now(UTC) - comment.locked_at) < timedelta(minutes=1)
    assert comment.lock_reason == "heated"
    assert order.mock_calls == [
        call.record_mod_action(
            session,
            action=ModAction.COMMENT_LOCKED,
            actor_id=9,
            post_id=3,
            comment_id=11,
            reason="heated",
        ),
        call.record_audit_event(
            session,
            action=AuditAction.COMMENT_LOCKED,
            origin=ORIGIN,
            actor_id=9,
            target_user_id=AUTHOR_ID,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]
    calls.close_open_reports.assert_not_awaited()


async def test_set_comment_locked_no_reason(
    service: ModerationService, calls: SimpleNamespace
) -> None:
    comment = make_comment(id=11, user=make_user(id=AUTHOR_ID))
    calls.get_comment.return_value = comment

    await _lock(service, "comment", make_viewer(Grant.COMMENT_LOCK, id=9), reason=" ")

    assert comment.locked_at is not None
    assert comment.lock_reason is None


async def test_set_post_unlocked(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(id=3, locked_at=EARLIER)
    calls.get_post.return_value = post

    await _lock(service, "post", make_viewer(Grant.POST_LOCK, id=9), locked=False, reason="")

    assert post.locked_at is None
    calls.record_post_log_entry.assert_awaited_once_with(
        session, action=PostLogAction.POST_UNLOCKED, actor_id=9, post_id=3
    )
    assert calls.record_mod_action.await_args is not None
    kwargs = calls.record_mod_action.await_args.kwargs
    assert (kwargs["action"], kwargs["reason"]) == (ModAction.POST_UNLOCKED, None)
    assert calls.record_audit_event.call_args is not None
    assert calls.record_audit_event.call_args.kwargs["action"] == AuditAction.POST_UNLOCKED
    session.commit.assert_awaited_once()


async def test_set_comment_unlocked(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    comment = make_comment(id=11, locked_at=EARLIER, lock_reason="heated")
    calls.get_comment.return_value = comment

    await _lock(
        service, "comment", make_viewer(Grant.COMMENT_LOCK, id=9), locked=False, reason="cooled"
    )

    assert (comment.locked_at, comment.lock_reason) == (None, None)
    assert calls.record_mod_action.await_args is not None
    kwargs = calls.record_mod_action.await_args.kwargs
    assert (kwargs["action"], kwargs["reason"]) == (ModAction.COMMENT_UNLOCKED, "cooled")
    assert calls.record_audit_event.call_args is not None
    assert calls.record_audit_event.call_args.kwargs["action"] == AuditAction.COMMENT_UNLOCKED
    calls.record_post_log_entry.assert_not_awaited()
    session.commit.assert_awaited_once()


@pytest.mark.parametrize("locked_at", [EARLIER, None], ids=["lock", "unlock"])
async def test_set_post_locked_unchanged(
    service: ModerationService,
    session: MagicMock,
    calls: SimpleNamespace,
    locked_at: datetime | None,
) -> None:
    post = make_post(locked_at=locked_at)
    calls.get_post.return_value = post
    actor = make_viewer(Grant.POST_LOCK, id=9)

    assert await _lock(service, "post", actor, locked=locked_at is not None) is post

    assert post.locked_at == locked_at
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("locked_at", "lock_reason"), [(EARLIER, "a"), (None, None)], ids=["lock", "unlock"]
)
async def test_set_comment_locked_unchanged(
    service: ModerationService,
    session: MagicMock,
    calls: SimpleNamespace,
    locked_at: datetime | None,
    lock_reason: str | None,
) -> None:
    comment = make_comment(locked_at=locked_at, lock_reason=lock_reason)
    calls.get_comment.return_value = comment
    actor = make_viewer(Grant.COMMENT_LOCK, id=9)

    assert await _lock(service, "comment", actor, locked=locked_at is not None) is comment

    # the first lock's reason stays
    assert (comment.locked_at, comment.lock_reason) == (locked_at, lock_reason)
    _nothing_written(session, calls)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("actor", [ADMIN, make_viewer(Grant.ALL, id=9)], ids=["admin", "all"])
async def test_set_locked_allowed(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace, kind: str, actor: Viewer
) -> None:
    item = _set_item(calls, kind)

    await _lock(service, kind, actor)

    assert item.locked_at is not None
    session.commit.assert_awaited_once()


@pytest.mark.parametrize("kind", KINDS)
async def test_lock_removed_allowed(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace, kind: str
) -> None:
    # the lock-holder can't see the removed item, and can still lock it
    item = _set_item(calls, kind, removed_at=EARLIER)

    await _lock(service, kind, make_viewer(Grant.POST_LOCK, Grant.COMMENT_LOCK, id=9))

    assert item.locked_at is not None
    assert item.removed_at == EARLIER
    session.commit.assert_awaited_once()


@pytest.mark.parametrize(
    ("kind", "fields", "actor", "error", "message", "reads"),
    [
        (
            "post",
            {},
            make_viewer(Grant.POST_REMOVE, Grant.COMMENT_LOCK, id=9),
            NotAllowed,
            "lock refused on post ABC12",
            0,
        ),
        (
            "post",
            {"deleted_at": EARLIER},
            make_viewer(Grant.POST_LOCK, id=9),
            PostNotFound,
            "no post ABC12",
            1,
        ),
        (
            "comment",
            {},
            make_viewer(Grant.COMMENT_REMOVE, Grant.POST_LOCK, id=9),
            NotAllowed,
            "lock refused on comment K3X9QA",
            0,
        ),
        (
            "comment",
            {"deleted_at": EARLIER},
            make_viewer(Grant.COMMENT_LOCK, id=9),
            CommentNotFound,
            "no comment K3X9QA",
            1,
        ),
    ],
    ids=["post-no-grant", "post-deleted", "comment-no-grant", "comment-deleted"],
)
async def test_set_locked_refused(
    service: ModerationService,
    session: MagicMock,
    calls: SimpleNamespace,
    kind: str,
    fields: dict[str, datetime],
    actor: Viewer,
    error: type[Exception],
    message: str,
    reads: int,
) -> None:
    _set_item(calls, kind, **fields)

    with pytest.raises(error) as caught:
        await _lock(service, kind, actor)

    assert str(caught.value) == message
    assert _read(calls, kind).await_count == reads
    _nothing_written(session, calls)


# admin deletion


async def test_admin_delete_post(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(id=3, user=make_user(id=AUTHOR_ID))
    calls.get_post.return_value = post
    order = _order(session, calls)

    assert await _delete(service, "post", ADMIN) is post

    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)
    assert post.deleted_at is not None
    assert abs(datetime.now(UTC) - post.deleted_at) < timedelta(minutes=1)
    assert post.admin_deleted
    assert post.removed_at is None
    assert order.mock_calls == [
        call.record_mod_action(
            session, action=ModAction.POST_DELETED, actor_id=1, post_id=3, reason="spam"
        ),
        call.record_audit_event(
            session,
            action=AuditAction.POST_DELETED,
            origin=ORIGIN,
            actor_id=1,
            target_user_id=AUTHOR_ID,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]


async def test_admin_delete_comment(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    comment = make_comment(id=11, user=make_user(id=AUTHOR_ID))
    calls.get_comment.return_value = comment
    order = _order(session, calls)

    assert await _delete(service, "comment", ADMIN) is comment

    assert calls.get_comment.await_args is not None
    assert calls.get_comment.await_args.args[2] == "K3X9QA"
    assert calls.get_comment.await_args.kwargs == {"lock": True, "with_users": True}
    assert comment.deleted_at is not None
    assert abs(datetime.now(UTC) - comment.deleted_at) < timedelta(minutes=1)
    assert comment.admin_deleted
    assert order.mock_calls == [
        call.record_mod_action(
            session,
            action=ModAction.COMMENT_DELETED,
            actor_id=1,
            post_id=3,
            comment_id=11,
            reason="spam",
        ),
        call.record_audit_event(
            session,
            action=AuditAction.COMMENT_DELETED,
            origin=ORIGIN,
            actor_id=1,
            target_user_id=AUTHOR_ID,
            details={"mod_action_id": 31},
        ),
        call.refresh_post_activity(session, {3}),
        call.commit(),
    ]
    calls.record_post_log_entry.assert_not_awaited()


@pytest.mark.parametrize("kind", KINDS)
async def test_admin_delete_no_reason(
    service: ModerationService, calls: SimpleNamespace, kind: str
) -> None:
    _set_item(calls, kind)

    await _delete(service, kind, ADMIN, reason="")

    assert calls.record_mod_action.await_args is not None
    assert calls.record_mod_action.await_args.kwargs["reason"] is None


@pytest.mark.parametrize("kind", KINDS)
async def test_admin_delete_removed(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace, kind: str
) -> None:
    item = _set_item(
        calls, kind, removed_at=EARLIER, removed_by=make_user(id=4), removal_reason="a"
    )

    await _delete(service, kind, ADMIN)

    assert item.deleted_at is not None
    # the removal stays as it was
    assert (item.removed_at, item.removed_by_id, item.removal_reason) == (EARLIER, 4, "a")
    session.commit.assert_awaited_once()


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "actor",
    [
        make_viewer(Grant.ALL, id=9),
        make_viewer(
            Grant.POST_REMOVE, Grant.COMMENT_REMOVE, Grant.POST_LOCK, Grant.COMMENT_LOCK, id=9
        ),
    ],
    ids=["all", "grants"],
)
async def test_admin_delete_not_admin(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace, kind: str, actor: Viewer
) -> None:
    _set_item(calls, kind)

    with pytest.raises(NotAllowed):
        await _delete(service, kind, actor)

    _read(calls, kind).assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize("kind", KINDS)
async def test_admin_delete_own(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace, kind: str
) -> None:
    item = _set_item(calls, kind, user=make_user(id=ADMIN.id))

    with pytest.raises(NotAllowed):
        await _delete(service, kind, ADMIN)

    assert item.deleted_at is None
    _nothing_written(session, calls)


@pytest.mark.parametrize("kind", KINDS)
async def test_admin_delete_already_deleted(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace, kind: str
) -> None:
    item = _set_item(calls, kind, deleted_at=EARLIER)

    assert await _delete(service, kind, ADMIN) is item

    assert item.deleted_at == EARLIER
    # an author's deletion stays one
    assert not item.admin_deleted
    _nothing_written(session, calls)


# distinguishing


async def test_distinguish_post_moderator(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    post = make_post(id=3, user=make_user(id=AUTHOR_ID))
    calls.get_post.return_value = post
    order = _order(session, calls)

    assert await _distinguish(service, "post", make_viewer(Grant.DISTINGUISH)) is post

    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)
    assert post.distinguished_as == "moderator"
    assert post.edited_at is None
    assert order.mock_calls == [
        call.record_post_log_entry(
            session,
            action=PostLogAction.POST_DISTINGUISHED,
            actor_id=AUTHOR_ID,
            post_id=3,
            details={"as": "moderator"},
        ),
        call.record_mod_action(
            session,
            action=ModAction.POST_DISTINGUISHED,
            actor_id=AUTHOR_ID,
            post_id=3,
            post_log_entry_id=21,
        ),
        call.record_audit_event(
            session,
            action=AuditAction.POST_DISTINGUISHED,
            origin=ORIGIN,
            actor_id=AUTHOR_ID,
            target_user_id=AUTHOR_ID,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]
    calls.close_open_reports.assert_not_awaited()


async def test_distinguish_comment_moderator(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    comment = make_comment(id=11, user=make_user(id=AUTHOR_ID))
    calls.get_comment.return_value = comment
    order = _order(session, calls)

    assert await _distinguish(service, "comment", make_viewer(Grant.DISTINGUISH)) is comment

    assert calls.get_comment.await_args is not None
    assert calls.get_comment.await_args.args[2] == "K3X9QA"
    assert calls.get_comment.await_args.kwargs == {"lock": True, "with_users": True}
    assert comment.distinguished_as == "moderator"
    assert comment.edited_at is None
    assert order.mock_calls == [
        call.record_post_log_entry(
            session,
            action=PostLogAction.COMMENT_DISTINGUISHED,
            actor_id=AUTHOR_ID,
            post_id=3,
            comment_id=11,
            details={"as": "moderator"},
        ),
        call.record_mod_action(
            session,
            action=ModAction.COMMENT_DISTINGUISHED,
            actor_id=AUTHOR_ID,
            post_id=3,
            comment_id=11,
            post_log_entry_id=21,
        ),
        call.record_audit_event(
            session,
            action=AuditAction.COMMENT_DISTINGUISHED,
            origin=ORIGIN,
            actor_id=AUTHOR_ID,
            target_user_id=AUTHOR_ID,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]
    calls.close_open_reports.assert_not_awaited()


# an admin who also moderates picks the capacity
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("distinguished_as", "value"),
    [(DistinguishedAs.ADMIN, "admin"), (DistinguishedAs.MODERATOR, "moderator")],
    ids=["admin", "moderator"],
)
async def test_distinguish_by_admin(
    service: ModerationService,
    calls: SimpleNamespace,
    kind: str,
    distinguished_as: DistinguishedAs,
    value: str,
) -> None:
    item = _set_item(calls, kind)

    await _distinguish(service, kind, make_viewer(is_admin=True), distinguished_as)

    assert item.distinguished_as == value
    assert calls.record_post_log_entry.await_args is not None
    assert calls.record_post_log_entry.await_args.kwargs["details"] == {"as": value}


@pytest.mark.parametrize("kind", KINDS)
async def test_distinguished_as_recorded_at_action(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace, kind: str
) -> None:
    item = _set_item(calls, kind)

    await _distinguish(service, kind, make_viewer(Grant.ALL))
    assert item.distinguished_as == "moderator"

    # made an admin afterwards: the recorded capacity stays
    await _distinguish(service, kind, make_viewer(Grant.ALL, is_admin=True), DistinguishedAs.ADMIN)

    assert item.distinguished_as == "moderator"
    session.commit.assert_awaited_once()


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("actor", "distinguished_as"),
    [
        (make_viewer(Grant.POST_REMOVE, Grant.COMMENT_REMOVE), DistinguishedAs.MODERATOR),
        (make_viewer(Grant.DISTINGUISH, banned=True), DistinguishedAs.MODERATOR),
        (make_viewer(Grant.ALL), DistinguishedAs.ADMIN),
        (make_viewer(is_admin=True, banned=True), DistinguishedAs.ADMIN),
    ],
    ids=["no-grant", "banned", "admin-label-by-holder", "banned-admin"],
)
async def test_distinguish_refused_before_read(
    service: ModerationService,
    session: MagicMock,
    calls: SimpleNamespace,
    kind: str,
    actor: Viewer,
    distinguished_as: DistinguishedAs,
) -> None:
    _set_item(calls, kind)

    with pytest.raises(NotAllowed):
        await _distinguish(service, kind, actor, distinguished_as)

    _read(calls, kind).assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "actor",
    [make_viewer(Grant.DISTINGUISH, id=9), ADMIN],
    ids=["holder", "admin"],
)
async def test_distinguish_others_refused(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace, kind: str, actor: Viewer
) -> None:
    # someone else's item, even for an admin
    item = _set_item(calls, kind)

    with pytest.raises(NotAllowed):
        await _distinguish(service, kind, actor)

    assert item.distinguished_as is None
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("kind", "error", "message"),
    [
        ("post", PostNotFound, "no post ABC12"),
        ("comment", CommentNotFound, "no comment K3X9QA"),
    ],
    ids=KINDS,
)
async def test_distinguish_deleted(
    service: ModerationService,
    session: MagicMock,
    calls: SimpleNamespace,
    kind: str,
    error: type[Exception],
    message: str,
) -> None:
    _set_item(calls, kind, deleted_at=EARLIER)

    with pytest.raises(error) as caught:
        await _distinguish(service, kind, make_viewer(Grant.DISTINGUISH))

    assert str(caught.value) == message
    _nothing_written(session, calls)


async def test_distinguish_comment_on_deleted_post(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_comment.return_value = make_comment(user=make_user(id=AUTHOR_ID))

    with pytest.raises(CommentNotFound) as caught:
        await service.set_comment_distinguished(
            actor=make_viewer(Grant.DISTINGUISH),
            post=make_post(deleted_at=EARLIER),
            slug="K3X9QA",
            distinguished_as=DistinguishedAs.MODERATOR,
            origin=ORIGIN,
        )

    assert caught.value.slug == "K3X9QA"
    calls.get_comment.assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize("kind", KINDS)
async def test_distinguish_removed_allowed(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace, kind: str
) -> None:
    item = _set_item(calls, kind, removed_at=EARLIER)

    await _distinguish(service, kind, make_viewer(Grant.DISTINGUISH))

    assert item.distinguished_as == "moderator"
    assert item.removed_at == EARLIER
    session.commit.assert_awaited_once()


@pytest.mark.parametrize("kind", KINDS)
async def test_distinguish_locked_allowed(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace, kind: str
) -> None:
    item = _set_item(calls, kind, locked_at=EARLIER)

    await _distinguish(service, kind, make_viewer(Grant.DISTINGUISH))

    assert item.distinguished_as == "moderator"
    assert item.locked_at == EARLIER
    session.commit.assert_awaited_once()


# already distinguished as either value: undistinguish first
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("distinguished_as", [DistinguishedAs.MODERATOR, DistinguishedAs.ADMIN])
async def test_distinguish_twice(
    service: ModerationService,
    session: MagicMock,
    calls: SimpleNamespace,
    kind: str,
    distinguished_as: DistinguishedAs,
) -> None:
    item = _set_item(calls, kind, distinguished_as="moderator")
    actor = make_viewer(is_admin=True)

    assert await _distinguish(service, kind, actor, distinguished_as) is item

    assert item.distinguished_as == "moderator"
    _nothing_written(session, calls)


@pytest.mark.parametrize(("kind", "comment_id"), [("post", None), ("comment", 11)], ids=KINDS)
@pytest.mark.parametrize(
    ("actor", "value"),
    [
        (make_viewer(Grant.DISTINGUISH), "moderator"),
        (make_viewer(is_admin=True), "admin"),
        (ADMIN, "moderator"),
    ],
    ids=["own", "own-admin", "by-admin"],
)
async def test_undistinguish(
    service: ModerationService,
    session: MagicMock,
    calls: SimpleNamespace,
    kind: str,
    comment_id: int | None,
    actor: Viewer,
    value: str,
) -> None:
    item = _set_item(calls, kind, distinguished_as=value)

    assert await _distinguish(service, kind, actor, None) is item

    assert item.distinguished_as is None
    assert calls.record_post_log_entry.await_args is not None
    entry_kwargs = calls.record_post_log_entry.await_args.kwargs
    assert entry_kwargs["action"] == f"{kind}_undistinguished"
    # the value cleared
    assert entry_kwargs["details"] == {"as": value}
    assert entry_kwargs.get("comment_id") == comment_id
    assert calls.record_mod_action.await_args is not None
    mod_kwargs = calls.record_mod_action.await_args.kwargs
    assert mod_kwargs["action"] == f"{kind}_undistinguished"
    assert mod_kwargs["post_log_entry_id"] == 21
    assert mod_kwargs.get("comment_id") == comment_id
    assert calls.record_audit_event.call_args is not None
    audit_kwargs = calls.record_audit_event.call_args.kwargs
    assert audit_kwargs["action"] == f"{kind}_undistinguished"
    assert (audit_kwargs["actor_id"], audit_kwargs["target_user_id"]) == (actor.id, AUTHOR_ID)
    session.commit.assert_awaited_once()


# "own-no-grant": the grant was taken away after distinguishing
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("actor", "reads"),
    [
        (make_viewer(id=1, is_admin=True, banned=True), 0),
        (make_viewer(), 0),
        (make_viewer(Grant.ALL, id=9), 1),
    ],
    ids=["banned-admin", "own-no-grant", "others-by-holder"],
)
async def test_undistinguish_refused(
    service: ModerationService,
    session: MagicMock,
    calls: SimpleNamespace,
    kind: str,
    actor: Viewer,
    reads: int,
) -> None:
    item = _set_item(calls, kind, distinguished_as="moderator")

    with pytest.raises(NotAllowed):
        await _distinguish(service, kind, actor, None)

    assert item.distinguished_as == "moderator"
    assert _read(calls, kind).await_count == reads
    _nothing_written(session, calls)


@pytest.mark.parametrize("kind", KINDS)
async def test_undistinguish_unmarked(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace, kind: str
) -> None:
    item = _set_item(calls, kind)

    result = await _distinguish(service, kind, make_viewer(Grant.DISTINGUISH), None)

    assert result is item
    assert item.distinguished_as is None
    _nothing_written(session, calls)


# moving


async def _move(
    service: ModerationService, actor: Viewer, *, reason: str = " wrong group "
) -> Post:
    return await service.move_post(
        actor=actor, slug="ABC12", group_path="Manga", reason=reason, origin=ORIGIN
    )


@pytest.mark.parametrize(
    "actor",
    [make_viewer(Grant.POST_MOVE, id=9), make_viewer(Grant.POST_MOVE)],
    ids=["other", "own-post"],
)
async def test_move_post(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace, actor: Viewer
) -> None:
    manga = Group(id=2, path="manga")
    post = make_post(
        id=3,
        group=Group(id=1, path="anime"),
        user=make_user(id=AUTHOR_ID),
        last_activity_at=EARLIER,
    )
    calls.get_post.return_value = post
    calls.get_group.return_value = manga
    order = _order(session, calls)

    assert await _move(service, actor) is post

    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)
    calls.get_group.assert_awaited_once_with(session, "Manga")
    assert post.group is manga
    assert post.last_activity_at == EARLIER
    assert order.mock_calls == [
        call.record_post_log_entry(
            session,
            action=PostLogAction.POST_MOVED,
            actor_id=actor.id,
            post_id=3,
            details={"old": "anime", "new": "manga"},
        ),
        call.record_mod_action(
            session,
            action=ModAction.POST_MOVED,
            actor_id=actor.id,
            post_id=3,
            post_log_entry_id=21,
            reason="wrong group",
        ),
        call.record_audit_event(
            session,
            action=AuditAction.POST_MOVED,
            origin=ORIGIN,
            actor_id=actor.id,
            target_user_id=AUTHOR_ID,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]
    calls.close_open_reports.assert_not_awaited()


@pytest.mark.parametrize(
    "actor",
    [
        make_viewer(Grant.POST_REMOVE, Grant.POST_RESTRICTED, id=9),
        make_viewer(Grant.POST_MOVE, id=9, banned=True),
    ],
    ids=["other-grants", "banned"],
)
async def test_move_post_needs_grant(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace, actor: Viewer
) -> None:
    with pytest.raises(NotAllowed):
        await _move(service, actor)

    calls.get_post.assert_not_awaited()
    calls.get_group.assert_not_awaited()
    _nothing_written(session, calls)


async def test_move_post_long_reason(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    with pytest.raises(ValueError, match="at most 500"):
        await _move(service, make_viewer(Grant.POST_MOVE, id=9), reason="a" * 501)

    calls.get_post.assert_not_awaited()
    calls.get_group.assert_not_awaited()
    _nothing_written(session, calls)


async def test_move_post_unknown(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.get_group.return_value = Group(id=2, path="manga")

    with pytest.raises(PostNotFound) as caught:
        await _move(service, make_viewer(Grant.POST_MOVE, id=9))

    assert caught.value.slug == "ABC12"
    _nothing_written(session, calls)


# admins see deleted posts, and still can't move them
@pytest.mark.parametrize(
    ("deleted_at", "removed_at", "actor"),
    [
        (EARLIER, None, make_viewer(Grant.POST_MOVE, id=9)),
        (EARLIER, None, ADMIN),
        (None, EARLIER, make_viewer(Grant.POST_MOVE, id=9)),
    ],
    ids=["deleted", "deleted-admin", "removed"],
)
async def test_move_post_hidden(
    service: ModerationService,
    session: MagicMock,
    calls: SimpleNamespace,
    deleted_at: datetime | None,
    removed_at: datetime | None,
    actor: Viewer,
) -> None:
    anime = Group(id=1, path="anime")
    post = make_post(group=anime, deleted_at=deleted_at, removed_at=removed_at)
    calls.get_post.return_value = post
    calls.get_group.return_value = Group(id=2, path="manga")

    with pytest.raises(PostNotFound) as caught:
        await _move(service, actor)

    assert caught.value.slug == "ABC12"
    assert post.group is anime
    _nothing_written(session, calls)


async def test_move_removed_post_visible(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    manga = Group(id=2, path="manga")
    post = make_post(removed_at=EARLIER)
    calls.get_post.return_value = post
    calls.get_group.return_value = manga

    await _move(service, make_viewer(Grant.POST_MOVE, Grant.POST_REMOVE, id=9))

    assert post.group is manga
    assert post.removed_at == EARLIER
    session.commit.assert_awaited_once()


async def test_move_post_unknown_group(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    anime = Group(id=1, path="anime")
    post = make_post(group=anime)
    calls.get_post.return_value = post

    with pytest.raises(GroupNotFound):
        await _move(service, make_viewer(Grant.POST_MOVE, id=9))

    assert post.group is anime
    _nothing_written(session, calls)


async def test_move_post_restricted_group_refused(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    anime = Group(id=1, path="anime")
    post = make_post(group=anime)
    calls.get_post.return_value = post
    calls.get_group.return_value = Group(id=3, path="meta.announcements", restricted=True)

    with pytest.raises(PostingRestricted):
        await _move(service, make_viewer(Grant.POST_MOVE, id=9))

    assert post.group is anime
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("actor", "from_restricted", "to_restricted"),
    [
        (make_viewer(Grant.POST_MOVE, Grant.POST_RESTRICTED, id=9), False, True),
        (make_viewer(Grant.POST_MOVE, id=9), True, False),
    ],
    ids=["into", "out-of"],
)
async def test_move_post_restricted_group_allowed(
    service: ModerationService,
    session: MagicMock,
    calls: SimpleNamespace,
    actor: Viewer,
    from_restricted: bool,
    to_restricted: bool,
) -> None:
    source = Group(id=1, path="anime", restricted=from_restricted)
    target = Group(id=2, path="manga", restricted=to_restricted)
    post = make_post(group=source)
    calls.get_post.return_value = post
    calls.get_group.return_value = target

    await _move(service, actor)

    assert post.group is target
    session.commit.assert_awaited_once()


@pytest.mark.parametrize("restricted", [False, True], ids=["open", "restricted"])
async def test_move_post_same_group(
    service: ModerationService, session: MagicMock, calls: SimpleNamespace, restricted: bool
) -> None:
    group = Group(id=2, path="manga", restricted=restricted)
    post = make_post(group=group)
    calls.get_post.return_value = post
    calls.get_group.return_value = group

    assert await _move(service, make_viewer(Grant.POST_MOVE, id=9)) is post

    assert post.group is group
    _nothing_written(session, calls)
