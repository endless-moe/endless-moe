from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.data.comments import CommentNotFound
from endless_moe.data.posts import PostNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import Comment, ModActionEntry, Post, PostLogEntry, User, UserGrant
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.mod_action import ModAction
from endless_moe.models.post_log import PostLogAction
from endless_moe.models.report import ReportOutcome
from endless_moe.models.user_grant import Grant
from endless_moe.services import moderation as moderation_module
from endless_moe.services.moderation import ModerationService

ORIGIN = Origin("203.0.113.5", "UA")
EARLIER = datetime(2026, 11, 17, tzinfo=UTC)
AUTHOR_ID = 7
OTHER = User(id=4, username="Other")

_PATCHED = (
    "get_post",
    "get_comment",
    "record_post_log_entry",
    "record_mod_action",
    "record_audit_event",
    "close_open_reports",
)


@dataclass
class Calls:
    """The functions `ModerationService` calls, each replaced by an autospecced mock."""

    get_post: MagicMock
    get_comment: MagicMock
    record_post_log_entry: MagicMock
    record_mod_action: MagicMock
    record_audit_event: MagicMock
    close_open_reports: MagicMock


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {name: create_autospec(getattr(moderation_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(moderation_module, name, mock)
    calls = Calls(**mocks)
    calls.get_post.return_value = None
    calls.get_comment.return_value = None
    calls.record_post_log_entry.return_value = PostLogEntry(id=21)
    calls.record_mod_action.return_value = ModActionEntry(id=31)
    calls.record_audit_event.return_value = None
    calls.close_open_reports.return_value = 0
    return calls


@pytest.fixture
def service(session: MagicMock) -> ModerationService:
    return ModerationService(cast(AsyncSession, session))


def _holder(*grants: Grant, user_id: int = 9, is_admin: bool = False) -> User:
    user = User(id=user_id, username="Mod", is_admin=is_admin)
    # the relationship is view-only
    set_committed_value(user, "grant_rows", [UserGrant(grant=grant) for grant in grants])
    return user


def _post(**values: object) -> Post:
    post = Post(id=3, slug="abc12", user_id=AUTHOR_ID, title="Title")
    for name, value in values.items():
        setattr(post, name, value)
    return post


def _comment(**values: object) -> Comment:
    comment = Comment(id=11, slug="k3x9qa", post_id=3, user_id=AUTHOR_ID, text="x")
    for name, value in values.items():
        setattr(comment, name, value)
    return comment


def _removed(**values: object) -> dict[str, object]:
    return {
        "removed_at": EARLIER,
        "removed_by_id": OTHER.id,
        "removed_by": OTHER,
        "removal_reason": "a",
        **values,
    }


def _nothing_written(session: MagicMock, calls: Calls) -> None:
    calls.record_post_log_entry.assert_not_awaited()
    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    calls.close_open_reports.assert_not_awaited()
    session.commit.assert_not_awaited()


def _order(session: MagicMock, calls: Calls) -> MagicMock:
    order = MagicMock()
    order.attach_mock(calls.record_post_log_entry, "record_post_log_entry")
    order.attach_mock(calls.record_mod_action, "record_mod_action")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")
    return order


async def _remove_post(
    service: ModerationService, actor: User, *, removed: bool = True, reason: str = " spam "
) -> Post:
    return await service.set_post_removed(
        actor=actor, slug="ABC12", removed=removed, reason=reason, origin=ORIGIN
    )


async def _remove_comment(
    service: ModerationService, actor: User, *, removed: bool = True, reason: str = " spam "
) -> Comment:
    return await service.set_comment_removed(
        actor=actor, post=_post(), slug="K3X9QA", removed=removed, reason=reason, origin=ORIGIN
    )


# posts


async def test_set_post_removed(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post()
    calls.get_post.return_value = post
    actor = _holder(Grant.POST_REMOVE)
    order = _order(session, calls)

    assert await _remove_post(service, actor) is post

    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)
    assert post.removed_at is not None
    assert abs(datetime.now(UTC) - post.removed_at) < timedelta(minutes=1)
    assert (post.removed_by_id, post.removal_reason) == (9, "spam")
    assert post.removed_by is actor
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


async def test_set_post_removed_no_reason(service: ModerationService, calls: Calls) -> None:
    post = _post()
    calls.get_post.return_value = post

    await _remove_post(service, _holder(Grant.POST_REMOVE), reason="  ")

    assert post.removal_reason is None
    assert calls.record_mod_action.await_args is not None
    assert calls.record_mod_action.await_args.kwargs["reason"] is None


async def test_set_post_restored(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post(**_removed())
    calls.get_post.return_value = post

    await _remove_post(service, _holder(Grant.POST_REMOVE), removed=False, reason="appealed")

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


async def test_set_post_removed_twice(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post(**_removed())
    calls.get_post.return_value = post

    assert await _remove_post(service, _holder(Grant.POST_REMOVE)) is post

    # the first remover and reason stay
    assert (post.removed_at, post.removed_by_id, post.removal_reason) == (EARLIER, 4, "a")
    _nothing_written(session, calls)


async def test_restore_live_post_noop(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post()
    calls.get_post.return_value = post

    assert await _remove_post(service, _holder(Grant.POST_REMOVE), removed=False) is post

    assert post.removed_at is None
    _nothing_written(session, calls)


async def test_set_post_removed_needs_grant(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(NotAllowed):
        await _remove_post(service, _holder(Grant.COMMENT_REMOVE, Grant.POST_LOCK))

    calls.get_post.assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    "actor", [_holder(user_id=1, is_admin=True), _holder(Grant.ALL)], ids=["admin", "all"]
)
async def test_set_post_removed_admin(
    service: ModerationService, session: MagicMock, calls: Calls, actor: User
) -> None:
    calls.get_post.return_value = _post()

    await _remove_post(service, actor)

    session.commit.assert_awaited_once()


async def test_set_post_removed_own_post(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post()
    calls.get_post.return_value = post

    await _remove_post(service, _holder(Grant.POST_REMOVE, user_id=AUTHOR_ID))

    assert post.removed_by_id == AUTHOR_ID
    session.commit.assert_awaited_once()


async def test_set_post_removed_deleted_post(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_post.return_value = _post(deleted_at=EARLIER)

    with pytest.raises(PostNotFound) as caught:
        await _remove_post(service, _holder(Grant.POST_REMOVE))

    assert caught.value.slug == "ABC12"
    _nothing_written(session, calls)


async def test_set_post_removed_unknown(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(PostNotFound):
        await _remove_post(service, _holder(Grant.POST_REMOVE))

    _nothing_written(session, calls)


async def test_set_post_removed_long_reason(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ValueError, match="at most 500"):
        await _remove_post(service, _holder(Grant.POST_REMOVE), reason="a" * 501)

    calls.get_post.assert_not_awaited()
    _nothing_written(session, calls)


# comments


async def test_set_comment_removed(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    comment = _comment()
    calls.get_comment.return_value = comment
    actor = _holder(Grant.COMMENT_REMOVE)
    order = _order(session, calls)

    assert await _remove_comment(service, actor) is comment

    assert calls.get_comment.await_args is not None
    assert calls.get_comment.await_args.args[2] == "K3X9QA"
    assert calls.get_comment.await_args.kwargs == {"lock": True, "with_users": True}
    assert comment.removed_at is not None
    assert abs(datetime.now(UTC) - comment.removed_at) < timedelta(minutes=1)
    assert (comment.removed_by_id, comment.removal_reason) == (9, "spam")
    assert comment.removed_by is actor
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
        call.commit(),
    ]


async def test_set_comment_removed_log_has_post_and_comment(
    service: ModerationService, calls: Calls
) -> None:
    calls.get_comment.return_value = _comment()

    await _remove_comment(service, _holder(Grant.COMMENT_REMOVE))

    assert calls.record_mod_action.await_args is not None
    kwargs = calls.record_mod_action.await_args.kwargs
    assert (kwargs["post_id"], kwargs["comment_id"]) == (3, 11)


async def test_set_comment_removed_no_post_log_entry(
    service: ModerationService, calls: Calls
) -> None:
    calls.get_comment.return_value = _comment()

    await _remove_comment(service, _holder(Grant.COMMENT_REMOVE))
    await _remove_comment(service, _holder(Grant.COMMENT_REMOVE), removed=False)

    calls.record_post_log_entry.assert_not_awaited()


async def test_set_comment_removed_no_reason(service: ModerationService, calls: Calls) -> None:
    comment = _comment()
    calls.get_comment.return_value = comment

    await _remove_comment(service, _holder(Grant.COMMENT_REMOVE), reason="")

    assert comment.removal_reason is None


async def test_set_comment_restored(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    comment = _comment(**_removed())
    calls.get_comment.return_value = comment

    await _remove_comment(service, _holder(Grant.COMMENT_REMOVE), removed=False, reason="appealed")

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


async def test_set_comment_removed_twice(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    comment = _comment(**_removed())
    calls.get_comment.return_value = comment

    assert await _remove_comment(service, _holder(Grant.COMMENT_REMOVE)) is comment

    assert (comment.removed_by_id, comment.removal_reason) == (4, "a")
    _nothing_written(session, calls)


async def test_restore_live_comment_noop(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_comment.return_value = _comment()

    await _remove_comment(service, _holder(Grant.COMMENT_REMOVE), removed=False)

    _nothing_written(session, calls)


async def test_set_comment_removed_needs_grant(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(NotAllowed):
        await _remove_comment(service, _holder(Grant.POST_REMOVE, Grant.COMMENT_LOCK))

    calls.get_comment.assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    "actor", [_holder(user_id=1, is_admin=True), _holder(Grant.ALL)], ids=["admin", "all"]
)
async def test_set_comment_removed_admin(
    service: ModerationService, session: MagicMock, calls: Calls, actor: User
) -> None:
    calls.get_comment.return_value = _comment()

    await _remove_comment(service, actor)

    session.commit.assert_awaited_once()


async def test_set_comment_removed_own_comment(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_comment.return_value = _comment()

    await _remove_comment(service, _holder(Grant.COMMENT_REMOVE, user_id=AUTHOR_ID))

    session.commit.assert_awaited_once()


async def test_set_comment_removed_deleted_comment(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_comment.return_value = _comment(deleted_at=EARLIER)

    with pytest.raises(CommentNotFound) as caught:
        await _remove_comment(service, _holder(Grant.COMMENT_REMOVE))

    assert caught.value.slug == "K3X9QA"
    _nothing_written(session, calls)


async def test_set_comment_removed_unknown(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(CommentNotFound):
        await _remove_comment(service, _holder(Grant.COMMENT_REMOVE))

    _nothing_written(session, calls)


async def test_set_comment_removed_long_reason(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ValueError, match="at most 500"):
        await _remove_comment(service, _holder(Grant.COMMENT_REMOVE), reason="a" * 501)

    calls.get_comment.assert_not_awaited()
    _nothing_written(session, calls)


# locking


async def _lock_post(
    service: ModerationService, actor: User, *, locked: bool = True, reason: str = " heated "
) -> Post:
    return await service.set_post_locked(
        actor=actor, slug="ABC12", locked=locked, reason=reason, origin=ORIGIN
    )


async def _lock_comment(
    service: ModerationService, actor: User, *, locked: bool = True, reason: str = " heated "
) -> Comment:
    return await service.set_comment_locked(
        actor=actor, post=_post(), slug="K3X9QA", locked=locked, reason=reason, origin=ORIGIN
    )


async def test_set_post_locked(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post()
    calls.get_post.return_value = post
    order = _order(session, calls)

    assert await _lock_post(service, _holder(Grant.POST_LOCK)) is post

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


async def test_set_post_unlocked(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post(locked_at=EARLIER)
    calls.get_post.return_value = post

    await _lock_post(service, _holder(Grant.POST_LOCK), locked=False, reason="")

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


@pytest.mark.parametrize("locked_at", [EARLIER, None], ids=["lock", "unlock"])
async def test_set_post_locked_twice(
    service: ModerationService, session: MagicMock, calls: Calls, locked_at: datetime | None
) -> None:
    post = _post(locked_at=locked_at)
    calls.get_post.return_value = post

    await _lock_post(service, _holder(Grant.POST_LOCK), locked=locked_at is not None)

    assert post.locked_at == locked_at
    _nothing_written(session, calls)


async def test_set_post_locked_needs_grant(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(NotAllowed):
        await _lock_post(service, _holder(Grant.POST_REMOVE, Grant.COMMENT_LOCK))

    calls.get_post.assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    "actor", [_holder(user_id=1, is_admin=True), _holder(Grant.ALL)], ids=["admin", "all"]
)
async def test_set_post_locked_admin(
    service: ModerationService, session: MagicMock, calls: Calls, actor: User
) -> None:
    calls.get_post.return_value = _post()

    await _lock_post(service, actor)

    session.commit.assert_awaited_once()


async def test_set_post_locked_deleted_post(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_post.return_value = _post(deleted_at=EARLIER)

    with pytest.raises(PostNotFound) as caught:
        await _lock_post(service, _holder(Grant.POST_LOCK))

    assert caught.value.slug == "ABC12"
    _nothing_written(session, calls)


async def test_set_post_locked_unknown(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(PostNotFound):
        await _lock_post(service, _holder(Grant.POST_LOCK))

    _nothing_written(session, calls)


async def test_set_post_locked_long_reason(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ValueError, match="at most 500"):
        await _lock_post(service, _holder(Grant.POST_LOCK), reason="a" * 501)

    calls.get_post.assert_not_awaited()
    _nothing_written(session, calls)


async def test_lock_removed_post_allowed(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    # the lock-holder can't see the removed post, and can still lock it
    post = _post(**_removed())
    calls.get_post.return_value = post

    await _lock_post(service, _holder(Grant.POST_LOCK))

    assert post.locked_at is not None
    assert post.removed_at == EARLIER
    session.commit.assert_awaited_once()


async def test_set_comment_locked_stores_reason(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    comment = _comment()
    calls.get_comment.return_value = comment
    order = _order(session, calls)

    assert await _lock_comment(service, _holder(Grant.COMMENT_LOCK)) is comment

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


async def test_set_comment_locked_no_reason(service: ModerationService, calls: Calls) -> None:
    comment = _comment()
    calls.get_comment.return_value = comment

    await _lock_comment(service, _holder(Grant.COMMENT_LOCK), reason=" ")

    assert comment.locked_at is not None
    assert comment.lock_reason is None


async def test_set_comment_unlocked_clears_reason(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    comment = _comment(locked_at=EARLIER, lock_reason="heated")
    calls.get_comment.return_value = comment

    await _lock_comment(service, _holder(Grant.COMMENT_LOCK), locked=False, reason="cooled")

    assert (comment.locked_at, comment.lock_reason) == (None, None)
    assert calls.record_mod_action.await_args is not None
    kwargs = calls.record_mod_action.await_args.kwargs
    assert (kwargs["action"], kwargs["reason"]) == (ModAction.COMMENT_UNLOCKED, "cooled")
    assert calls.record_audit_event.call_args is not None
    assert calls.record_audit_event.call_args.kwargs["action"] == AuditAction.COMMENT_UNLOCKED
    calls.record_post_log_entry.assert_not_awaited()
    session.commit.assert_awaited_once()


@pytest.mark.parametrize("locked_at", [EARLIER, None], ids=["lock", "unlock"])
async def test_set_comment_locked_twice(
    service: ModerationService, session: MagicMock, calls: Calls, locked_at: datetime | None
) -> None:
    comment = _comment(locked_at=locked_at, lock_reason="a" if locked_at else None)
    calls.get_comment.return_value = comment

    await _lock_comment(service, _holder(Grant.COMMENT_LOCK), locked=locked_at is not None)

    # the first lock's reason stays
    assert (comment.locked_at, comment.lock_reason) == (locked_at, "a" if locked_at else None)
    _nothing_written(session, calls)


async def test_set_comment_locked_needs_grant(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(NotAllowed):
        await _lock_comment(service, _holder(Grant.COMMENT_REMOVE, Grant.POST_LOCK))

    calls.get_comment.assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    "actor", [_holder(user_id=1, is_admin=True), _holder(Grant.ALL)], ids=["admin", "all"]
)
async def test_set_comment_locked_admin(
    service: ModerationService, session: MagicMock, calls: Calls, actor: User
) -> None:
    calls.get_comment.return_value = _comment()

    await _lock_comment(service, actor)

    session.commit.assert_awaited_once()


async def test_set_comment_locked_deleted_comment(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_comment.return_value = _comment(deleted_at=EARLIER)

    with pytest.raises(CommentNotFound) as caught:
        await _lock_comment(service, _holder(Grant.COMMENT_LOCK))

    assert caught.value.slug == "K3X9QA"
    _nothing_written(session, calls)


async def test_set_comment_locked_unknown(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(CommentNotFound):
        await _lock_comment(service, _holder(Grant.COMMENT_LOCK))

    _nothing_written(session, calls)


async def test_set_comment_locked_long_reason(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ValueError, match="at most 500"):
        await _lock_comment(service, _holder(Grant.COMMENT_LOCK), reason="a" * 501)

    calls.get_comment.assert_not_awaited()
    _nothing_written(session, calls)


async def test_lock_removed_comment_allowed(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    comment = _comment(**_removed())
    calls.get_comment.return_value = comment

    await _lock_comment(service, _holder(Grant.COMMENT_LOCK))

    assert comment.locked_at is not None
    assert comment.removed_at == EARLIER
    session.commit.assert_awaited_once()


# admin deletion

ADMIN = _holder(user_id=1, is_admin=True)


async def _delete_post(service: ModerationService, actor: User, reason: str = " spam ") -> Post:
    return await service.admin_delete_post(actor=actor, slug="ABC12", reason=reason, origin=ORIGIN)


async def _delete_comment(
    service: ModerationService, actor: User, reason: str = " spam "
) -> Comment:
    return await service.admin_delete_comment(
        actor=actor, post=_post(), slug="K3X9QA", reason=reason, origin=ORIGIN
    )


async def test_admin_delete_post(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post()
    calls.get_post.return_value = post
    order = _order(session, calls)

    assert await _delete_post(service, ADMIN) is post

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


async def test_admin_delete_post_no_reason(service: ModerationService, calls: Calls) -> None:
    calls.get_post.return_value = _post()

    await _delete_post(service, ADMIN, reason="")

    assert calls.record_mod_action.await_args is not None
    assert calls.record_mod_action.await_args.kwargs["reason"] is None


async def test_admin_delete_removed_post(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post(**_removed())
    calls.get_post.return_value = post

    await _delete_post(service, ADMIN)

    assert post.deleted_at is not None
    # the removal stays as it was
    assert (post.removed_at, post.removed_by_id, post.removal_reason) == (EARLIER, 4, "a")
    session.commit.assert_awaited_once()


@pytest.mark.parametrize(
    "actor",
    [_holder(Grant.ALL), _holder(Grant.POST_REMOVE, Grant.COMMENT_REMOVE, Grant.POST_LOCK)],
    ids=["all", "grants"],
)
async def test_admin_delete_post_not_admin(
    service: ModerationService, session: MagicMock, calls: Calls, actor: User
) -> None:
    with pytest.raises(NotAllowed):
        await _delete_post(service, actor)

    calls.get_post.assert_not_awaited()
    _nothing_written(session, calls)


async def test_admin_delete_own_post(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post(user_id=ADMIN.id)
    calls.get_post.return_value = post

    with pytest.raises(NotAllowed):
        await _delete_post(service, ADMIN)

    assert post.deleted_at is None
    _nothing_written(session, calls)


async def test_admin_delete_post_already_deleted(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post(deleted_at=EARLIER)
    calls.get_post.return_value = post

    assert await _delete_post(service, ADMIN) is post

    assert post.deleted_at == EARLIER
    # an author's deletion stays one
    assert not post.admin_deleted
    _nothing_written(session, calls)


async def test_admin_delete_post_unknown(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(PostNotFound) as caught:
        await _delete_post(service, ADMIN)

    assert caught.value.slug == "ABC12"
    _nothing_written(session, calls)


async def test_admin_delete_post_long_reason(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ValueError, match="at most 500"):
        await _delete_post(service, ADMIN, reason="a" * 501)

    calls.get_post.assert_not_awaited()
    _nothing_written(session, calls)


async def test_admin_delete_comment(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    comment = _comment()
    calls.get_comment.return_value = comment
    order = _order(session, calls)

    assert await _delete_comment(service, ADMIN) is comment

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
        call.commit(),
    ]
    calls.record_post_log_entry.assert_not_awaited()


async def test_admin_delete_removed_comment(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    comment = _comment(**_removed())
    calls.get_comment.return_value = comment

    await _delete_comment(service, ADMIN)

    assert comment.deleted_at is not None
    assert (comment.removed_at, comment.removed_by_id, comment.removal_reason) == (EARLIER, 4, "a")
    session.commit.assert_awaited_once()


@pytest.mark.parametrize(
    "actor",
    [_holder(Grant.ALL), _holder(Grant.COMMENT_REMOVE, Grant.COMMENT_LOCK)],
    ids=["all", "grants"],
)
async def test_admin_delete_comment_not_admin(
    service: ModerationService, session: MagicMock, calls: Calls, actor: User
) -> None:
    with pytest.raises(NotAllowed):
        await _delete_comment(service, actor)

    calls.get_comment.assert_not_awaited()
    _nothing_written(session, calls)


async def test_admin_delete_own_comment(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    comment = _comment(user_id=ADMIN.id)
    calls.get_comment.return_value = comment

    with pytest.raises(NotAllowed):
        await _delete_comment(service, ADMIN)

    assert comment.deleted_at is None
    _nothing_written(session, calls)


async def test_admin_delete_comment_already_deleted(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    comment = _comment(deleted_at=EARLIER)
    calls.get_comment.return_value = comment

    assert await _delete_comment(service, ADMIN) is comment

    assert comment.deleted_at == EARLIER
    # an author's deletion stays one
    assert not comment.admin_deleted
    _nothing_written(session, calls)


async def test_admin_delete_comment_unknown(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(CommentNotFound) as caught:
        await _delete_comment(service, ADMIN)

    assert caught.value.slug == "K3X9QA"
    _nothing_written(session, calls)


async def test_admin_delete_comment_long_reason(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ValueError, match="at most 500"):
        await _delete_comment(service, ADMIN, reason="a" * 501)

    calls.get_comment.assert_not_awaited()
    _nothing_written(session, calls)


# reports


def _commit_order(session: MagicMock, calls: Calls) -> MagicMock:
    order = MagicMock()
    order.attach_mock(calls.close_open_reports, "close_open_reports")
    order.attach_mock(session.commit, "commit")
    return order


async def test_set_post_removed_closes_reports(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post()
    calls.get_post.return_value = post
    order = _commit_order(session, calls)

    await _remove_post(service, _holder(Grant.POST_REMOVE))

    assert order.mock_calls == [
        call.close_open_reports(
            session,
            post_id=3,
            outcome=ReportOutcome.REMOVED,
            closed_by_id=9,
            at=post.removed_at,
        ),
        call.commit(),
    ]


async def test_set_comment_removed_closes_reports(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    comment = _comment()
    calls.get_comment.return_value = comment
    order = _commit_order(session, calls)

    await _remove_comment(service, _holder(Grant.COMMENT_REMOVE))

    assert order.mock_calls == [
        call.close_open_reports(
            session,
            comment_id=11,
            outcome=ReportOutcome.REMOVED,
            closed_by_id=9,
            at=comment.removed_at,
        ),
        call.commit(),
    ]


async def test_admin_delete_post_closes_reports(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post()
    calls.get_post.return_value = post
    order = _commit_order(session, calls)

    await _delete_post(service, ADMIN)

    # post_id only: reports on the post's comments stay open
    assert order.mock_calls == [
        call.close_open_reports(
            session,
            post_id=3,
            outcome=ReportOutcome.REMOVED,
            closed_by_id=1,
            at=post.deleted_at,
        ),
        call.commit(),
    ]


async def test_admin_delete_comment_closes_reports(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    comment = _comment()
    calls.get_comment.return_value = comment
    order = _commit_order(session, calls)

    await _delete_comment(service, ADMIN)

    assert order.mock_calls == [
        call.close_open_reports(
            session,
            comment_id=11,
            outcome=ReportOutcome.REMOVED,
            closed_by_id=1,
            at=comment.deleted_at,
        ),
        call.commit(),
    ]


async def test_restore_does_not_touch_reports(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_post.return_value = _post(**_removed())
    calls.get_comment.return_value = _comment(**_removed())

    await _remove_post(service, _holder(Grant.POST_REMOVE), removed=False)
    await _remove_comment(service, _holder(Grant.COMMENT_REMOVE), removed=False)

    assert session.commit.await_count == 2
    calls.close_open_reports.assert_not_awaited()


async def test_lock_does_not_touch_reports(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_post.return_value = _post()
    calls.get_comment.return_value = _comment()

    await _lock_post(service, _holder(Grant.POST_LOCK))
    await _lock_comment(service, _holder(Grant.COMMENT_LOCK))

    assert session.commit.await_count == 2
    calls.close_open_reports.assert_not_awaited()
