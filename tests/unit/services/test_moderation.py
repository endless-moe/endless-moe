from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.comments import CommentNotFound
from endless_moe.data.groups import GroupNotFound
from endless_moe.data.posts import PostNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import Comment, Group, ModActionEntry, Post, PostLogEntry, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.mod_action import ModAction
from endless_moe.models.post import DistinguishedAs
from endless_moe.models.post_log import PostLogAction
from endless_moe.models.report import ReportOutcome
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer, ViewerBan
from endless_moe.services import moderation as moderation_module
from endless_moe.services.moderation import ModerationService
from endless_moe.services.posts import PostingRestricted

ORIGIN = Origin("203.0.113.5", "UA")
EARLIER = datetime(2026, 11, 17, tzinfo=UTC)
AUTHOR_ID = 7
OTHER = User(id=4, username="Other")

_PATCHED = (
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


@dataclass
class Calls:
    """The functions `ModerationService` calls, each replaced by an autospecced mock."""

    get_post: MagicMock
    get_comment: MagicMock
    get_group: MagicMock
    record_post_log_entry: MagicMock
    record_mod_action: MagicMock
    record_audit_event: MagicMock
    close_open_reports: MagicMock
    get_user: MagicMock
    refresh_post_activity: MagicMock


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {name: create_autospec(getattr(moderation_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(moderation_module, name, mock)
    calls = Calls(**mocks)
    calls.get_post.return_value = None
    calls.get_comment.return_value = None
    calls.get_group.return_value = None
    calls.record_post_log_entry.return_value = PostLogEntry(id=21)
    calls.record_mod_action.return_value = ModActionEntry(id=31)
    calls.record_audit_event.return_value = None
    calls.close_open_reports.return_value = 0
    calls.get_user.return_value = User(id=9, username="Mod")
    calls.refresh_post_activity.return_value = None
    return calls


@pytest.fixture
def service(session: MagicMock) -> ModerationService:
    return ModerationService(cast(AsyncSession, session))


def _holder(*grants: Grant, user_id: int = 9, is_admin: bool = False) -> Viewer:
    user = Viewer(id=user_id, username="Mod", is_admin=is_admin, grants=frozenset(grants), ban=None)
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
    calls.refresh_post_activity.assert_not_awaited()
    session.commit.assert_not_awaited()


def _order(session: MagicMock, calls: Calls) -> MagicMock:
    order = MagicMock()
    order.attach_mock(calls.record_post_log_entry, "record_post_log_entry")
    order.attach_mock(calls.record_mod_action, "record_mod_action")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(calls.refresh_post_activity, "refresh_post_activity")
    order.attach_mock(session.commit, "commit")
    return order


async def _remove_post(
    service: ModerationService, actor: Viewer, *, removed: bool = True, reason: str = " spam "
) -> Post:
    return await service.set_post_removed(
        actor=actor, slug="ABC12", removed=removed, reason=reason, origin=ORIGIN
    )


async def _remove_comment(
    service: ModerationService, actor: Viewer, *, removed: bool = True, reason: str = " spam "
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
    service: ModerationService, session: MagicMock, calls: Calls, actor: Viewer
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


async def test_set_comment_removed_refreshes(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_comment.return_value = _comment()
    await _remove_comment(service, _holder(Grant.COMMENT_REMOVE))
    calls.refresh_post_activity.assert_awaited_once_with(session, {3})

    calls.refresh_post_activity.reset_mock()
    calls.get_comment.return_value = _comment(**_removed())
    await _remove_comment(service, _holder(Grant.COMMENT_REMOVE), removed=False)
    calls.refresh_post_activity.assert_awaited_once_with(session, {3})


@pytest.mark.parametrize(("removed", "state"), [(True, _removed()), (False, {})])
async def test_set_comment_removed_unchanged_skips_refresh(
    service: ModerationService, calls: Calls, removed: bool, state: dict[str, object]
) -> None:
    calls.get_comment.return_value = _comment(**state)

    await _remove_comment(service, _holder(Grant.COMMENT_REMOVE), removed=removed)

    calls.refresh_post_activity.assert_not_awaited()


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
    service: ModerationService, session: MagicMock, calls: Calls, actor: Viewer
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
    service: ModerationService, actor: Viewer, *, locked: bool = True, reason: str = " heated "
) -> Post:
    return await service.set_post_locked(
        actor=actor, slug="ABC12", locked=locked, reason=reason, origin=ORIGIN
    )


async def _lock_comment(
    service: ModerationService, actor: Viewer, *, locked: bool = True, reason: str = " heated "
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
    service: ModerationService, session: MagicMock, calls: Calls, actor: Viewer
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
    service: ModerationService, session: MagicMock, calls: Calls, actor: Viewer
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


async def _delete_post(service: ModerationService, actor: Viewer, reason: str = " spam ") -> Post:
    return await service.admin_delete_post(actor=actor, slug="ABC12", reason=reason, origin=ORIGIN)


async def _delete_comment(
    service: ModerationService, actor: Viewer, reason: str = " spam "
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
    service: ModerationService, session: MagicMock, calls: Calls, actor: Viewer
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
        call.refresh_post_activity(session, {3}),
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


async def test_admin_delete_comment_refreshes(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_comment.return_value = _comment()

    await _delete_comment(service, ADMIN)

    calls.refresh_post_activity.assert_awaited_once_with(session, {3})


async def test_admin_delete_comment_already_deleted_skips_refresh(
    service: ModerationService, calls: Calls
) -> None:
    calls.get_comment.return_value = _comment(deleted_at=EARLIER)

    await _delete_comment(service, ADMIN)

    calls.refresh_post_activity.assert_not_awaited()


@pytest.mark.parametrize(
    "actor",
    [_holder(Grant.ALL), _holder(Grant.COMMENT_REMOVE, Grant.COMMENT_LOCK)],
    ids=["all", "grants"],
)
async def test_admin_delete_comment_not_admin(
    service: ModerationService, session: MagicMock, calls: Calls, actor: Viewer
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


# distinguishing

KINDS = ["post", "comment"]


def _author(*grants: Grant, is_admin: bool = False) -> Viewer:
    return _holder(*grants, user_id=AUTHOR_ID, is_admin=is_admin)


def _banned(viewer: Viewer) -> Viewer:
    return replace(viewer, ban=ViewerBan(id=1, expires_at=None))


def _set_item(calls: Calls, kind: str, **values: object) -> Post | Comment:
    if kind == "post":
        post = _post(**values)
        calls.get_post.return_value = post
        return post
    comment = _comment(**values)
    calls.get_comment.return_value = comment
    return comment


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
        post=_post(),
        slug="K3X9QA",
        distinguished_as=distinguished_as,
        origin=ORIGIN,
    )


def _read(calls: Calls, kind: str) -> MagicMock:
    return calls.get_post if kind == "post" else calls.get_comment


async def test_distinguish_post_moderator(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post()
    calls.get_post.return_value = post
    order = _order(session, calls)

    assert await _distinguish(service, "post", _author(Grant.DISTINGUISH)) is post

    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)
    assert post.distinguished_as == "moderator"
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
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    comment = _comment()
    calls.get_comment.return_value = comment
    order = _order(session, calls)

    assert await _distinguish(service, "comment", _author(Grant.DISTINGUISH)) is comment

    assert calls.get_comment.await_args is not None
    assert calls.get_comment.await_args.args[2] == "K3X9QA"
    assert calls.get_comment.await_args.kwargs == {"lock": True, "with_users": True}
    assert comment.distinguished_as == "moderator"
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


@pytest.mark.parametrize("kind", KINDS)
async def test_distinguish_admin(service: ModerationService, calls: Calls, kind: str) -> None:
    item = _set_item(calls, kind)

    await _distinguish(service, kind, _author(is_admin=True), DistinguishedAs.ADMIN)

    assert item.distinguished_as == "admin"
    assert calls.record_post_log_entry.await_args is not None
    assert calls.record_post_log_entry.await_args.kwargs["details"] == {"as": "admin"}


@pytest.mark.parametrize("kind", KINDS)
async def test_admin_distinguishes_as_moderator(
    service: ModerationService, calls: Calls, kind: str
) -> None:
    # an admin who also moderates picks the capacity
    item = _set_item(calls, kind)

    await _distinguish(service, kind, _author(is_admin=True), DistinguishedAs.MODERATOR)

    assert item.distinguished_as == "moderator"
    assert calls.record_post_log_entry.await_args is not None
    assert calls.record_post_log_entry.await_args.kwargs["details"] == {"as": "moderator"}


@pytest.mark.parametrize("kind", KINDS)
async def test_distinguished_as_recorded_at_action(
    service: ModerationService, session: MagicMock, calls: Calls, kind: str
) -> None:
    item = _set_item(calls, kind)
    actor = _author(Grant.ALL)

    await _distinguish(service, kind, actor)
    assert item.distinguished_as == "moderator"

    # made an admin afterwards: the recorded capacity stays
    await _distinguish(service, kind, replace(actor, is_admin=True), DistinguishedAs.ADMIN)

    assert item.distinguished_as == "moderator"
    session.commit.assert_awaited_once()


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("actor", "distinguished_as"),
    [
        (_author(Grant.POST_REMOVE, Grant.COMMENT_REMOVE), DistinguishedAs.MODERATOR),
        (_banned(_author(Grant.DISTINGUISH)), DistinguishedAs.MODERATOR),
        (_author(Grant.ALL), DistinguishedAs.ADMIN),
        (_banned(_author(is_admin=True)), DistinguishedAs.ADMIN),
    ],
    ids=["no-grant", "banned", "admin-label-by-holder", "banned-admin"],
)
async def test_distinguish_refused_before_read(
    service: ModerationService,
    session: MagicMock,
    calls: Calls,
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
    [_holder(Grant.DISTINGUISH), _holder(user_id=1, is_admin=True)],
    ids=["holder", "admin"],
)
async def test_distinguish_refusals(
    service: ModerationService, session: MagicMock, calls: Calls, kind: str, actor: Viewer
) -> None:
    # someone else's item, even for an admin
    item = _set_item(calls, kind)

    with pytest.raises(NotAllowed):
        await _distinguish(service, kind, actor)

    assert item.distinguished_as is None
    _nothing_written(session, calls)


@pytest.mark.parametrize("kind", KINDS)
async def test_distinguish_deleted(
    service: ModerationService, session: MagicMock, calls: Calls, kind: str
) -> None:
    _set_item(calls, kind, deleted_at=EARLIER)
    error: type[PostNotFound] | type[CommentNotFound] = (
        PostNotFound if kind == "post" else CommentNotFound
    )

    with pytest.raises(error) as caught:
        await _distinguish(service, kind, _author(Grant.DISTINGUISH))

    assert isinstance(caught.value, (PostNotFound, CommentNotFound))
    assert caught.value.slug == ("ABC12" if kind == "post" else "K3X9QA")
    _nothing_written(session, calls)


async def test_distinguish_comment_on_deleted_post(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    calls.get_comment.return_value = _comment()

    with pytest.raises(CommentNotFound) as caught:
        await service.set_comment_distinguished(
            actor=_author(Grant.DISTINGUISH),
            post=_post(deleted_at=EARLIER),
            slug="K3X9QA",
            distinguished_as=DistinguishedAs.MODERATOR,
            origin=ORIGIN,
        )

    assert caught.value.slug == "K3X9QA"
    calls.get_comment.assert_not_awaited()
    _nothing_written(session, calls)


async def test_distinguish_unknown(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(PostNotFound):
        await _distinguish(service, "post", _author(Grant.DISTINGUISH))
    with pytest.raises(CommentNotFound):
        await _distinguish(service, "comment", _author(Grant.DISTINGUISH))

    _nothing_written(session, calls)


@pytest.mark.parametrize("kind", KINDS)
async def test_distinguish_removed_allowed(
    service: ModerationService, session: MagicMock, calls: Calls, kind: str
) -> None:
    item = _set_item(calls, kind, **_removed())

    await _distinguish(service, kind, _author(Grant.DISTINGUISH))

    assert item.distinguished_as == "moderator"
    assert item.removed_at == EARLIER
    session.commit.assert_awaited_once()


@pytest.mark.parametrize("kind", KINDS)
async def test_distinguish_locked_allowed(
    service: ModerationService, session: MagicMock, calls: Calls, kind: str
) -> None:
    item = _set_item(calls, kind, locked_at=EARLIER)

    await _distinguish(service, kind, _author(Grant.DISTINGUISH))

    assert item.distinguished_as == "moderator"
    assert item.locked_at == EARLIER
    session.commit.assert_awaited_once()


@pytest.mark.parametrize("kind", KINDS)
async def test_distinguish_twice(
    service: ModerationService, session: MagicMock, calls: Calls, kind: str
) -> None:
    item = _set_item(calls, kind, distinguished_as="moderator")
    actor = _author(is_admin=True)

    assert await _distinguish(service, kind, actor, DistinguishedAs.MODERATOR) is item
    # already distinguished as the other value: unchanged; undistinguish first
    assert await _distinguish(service, kind, actor, DistinguishedAs.ADMIN) is item

    assert item.distinguished_as == "moderator"
    _nothing_written(session, calls)


@pytest.mark.parametrize("kind", KINDS)
async def test_distinguish_no_edit_marker(
    service: ModerationService, calls: Calls, kind: str
) -> None:
    item = _set_item(calls, kind)

    await _distinguish(service, kind, _author(Grant.DISTINGUISH))

    assert item.edited_at is None


@pytest.mark.parametrize("kind", KINDS)
async def test_undistinguish_own(
    service: ModerationService, session: MagicMock, calls: Calls, kind: str
) -> None:
    item = _set_item(calls, kind, distinguished_as="moderator")

    assert await _distinguish(service, kind, _author(Grant.DISTINGUISH), None) is item

    assert item.distinguished_as is None
    assert calls.record_post_log_entry.await_args is not None
    entry_kwargs = calls.record_post_log_entry.await_args.kwargs
    assert entry_kwargs["action"] == f"{kind}_undistinguished"
    assert entry_kwargs["details"] == {"as": "moderator"}
    assert entry_kwargs.get("comment_id") == (11 if kind == "comment" else None)
    assert calls.record_mod_action.await_args is not None
    mod_kwargs = calls.record_mod_action.await_args.kwargs
    assert mod_kwargs["action"] == f"{kind}_undistinguished"
    assert mod_kwargs["post_log_entry_id"] == 21
    assert mod_kwargs.get("comment_id") == (11 if kind == "comment" else None)
    assert calls.record_audit_event.call_args is not None
    assert calls.record_audit_event.call_args.kwargs["action"] == f"{kind}_undistinguished"
    session.commit.assert_awaited_once()


@pytest.mark.parametrize("kind", KINDS)
async def test_undistinguish_by_admin(
    service: ModerationService, session: MagicMock, calls: Calls, kind: str
) -> None:
    item = _set_item(calls, kind, distinguished_as="moderator")

    await _distinguish(service, kind, _holder(user_id=1, is_admin=True), None)

    assert item.distinguished_as is None
    assert calls.record_audit_event.call_args is not None
    kwargs = calls.record_audit_event.call_args.kwargs
    assert (kwargs["actor_id"], kwargs["target_user_id"]) == (1, AUTHOR_ID)
    session.commit.assert_awaited_once()


@pytest.mark.parametrize("kind", KINDS)
async def test_undistinguish_details_hold_cleared_value(
    service: ModerationService, calls: Calls, kind: str
) -> None:
    _set_item(calls, kind, distinguished_as="admin")

    await _distinguish(service, kind, _author(is_admin=True), None)

    assert calls.record_post_log_entry.await_args is not None
    assert calls.record_post_log_entry.await_args.kwargs["details"] == {"as": "admin"}


@pytest.mark.parametrize("kind", KINDS)
async def test_undistinguish_banned_admin_refused(
    service: ModerationService, session: MagicMock, calls: Calls, kind: str
) -> None:
    item = _set_item(calls, kind, distinguished_as="moderator")

    with pytest.raises(NotAllowed):
        await _distinguish(service, kind, _banned(_holder(user_id=1, is_admin=True)), None)

    assert item.distinguished_as == "moderator"
    _read(calls, kind).assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize("kind", KINDS)
async def test_undistinguish_author_without_grant(
    service: ModerationService, session: MagicMock, calls: Calls, kind: str
) -> None:
    # the grant was taken away after distinguishing
    item = _set_item(calls, kind, distinguished_as="moderator")

    with pytest.raises(NotAllowed):
        await _distinguish(service, kind, _author(), None)

    assert item.distinguished_as == "moderator"
    _nothing_written(session, calls)


@pytest.mark.parametrize("kind", KINDS)
async def test_undistinguish_others_by_holder_refused(
    service: ModerationService, session: MagicMock, calls: Calls, kind: str
) -> None:
    item = _set_item(calls, kind, distinguished_as="moderator")

    with pytest.raises(NotAllowed):
        await _distinguish(service, kind, _holder(Grant.ALL), None)

    assert item.distinguished_as == "moderator"
    _nothing_written(session, calls)


@pytest.mark.parametrize("kind", KINDS)
async def test_undistinguish_unmarked(
    service: ModerationService, session: MagicMock, calls: Calls, kind: str
) -> None:
    item = _set_item(calls, kind)

    result = await _distinguish(service, kind, _author(Grant.DISTINGUISH), None)

    assert result is item
    assert item.distinguished_as is None
    _nothing_written(session, calls)


# moving


def _group(group_id: int, path: str, *, restricted: bool = False) -> Group:
    return Group(id=group_id, path=path, restricted=restricted)


ANIME = _group(1, "anime")
MANGA = _group(2, "manga")
ANNOUNCEMENTS = _group(3, "meta.announcements", restricted=True)


def _post_in(group: Group, **values: object) -> Post:
    return _post(group_id=group.id, group=group, last_activity_at=EARLIER, **values)


async def _move(
    service: ModerationService, actor: Viewer, *, reason: str = " wrong group "
) -> Post:
    return await service.move_post(
        actor=actor, slug="ABC12", group_path="Manga", reason=reason, origin=ORIGIN
    )


@pytest.mark.parametrize("actor_id", [9, AUTHOR_ID], ids=["other", "own-post"])
async def test_move_post(
    service: ModerationService, session: MagicMock, calls: Calls, actor_id: int
) -> None:
    post = _post_in(ANIME)
    calls.get_post.return_value = post
    calls.get_group.return_value = MANGA
    order = _order(session, calls)

    assert await _move(service, _holder(Grant.POST_MOVE, user_id=actor_id)) is post

    calls.get_post.assert_awaited_once_with(session, "ABC12", lock=True)
    calls.get_group.assert_awaited_once_with(session, "Manga")
    assert post.group is MANGA
    assert post.last_activity_at == EARLIER
    assert order.mock_calls == [
        call.record_post_log_entry(
            session,
            action=PostLogAction.POST_MOVED,
            actor_id=actor_id,
            post_id=3,
            details={"old": "anime", "new": "manga"},
        ),
        call.record_mod_action(
            session,
            action=ModAction.POST_MOVED,
            actor_id=actor_id,
            post_id=3,
            post_log_entry_id=21,
            reason="wrong group",
        ),
        call.record_audit_event(
            session,
            action=AuditAction.POST_MOVED,
            origin=ORIGIN,
            actor_id=actor_id,
            target_user_id=AUTHOR_ID,
            details={"mod_action_id": 31},
        ),
        call.commit(),
    ]
    calls.close_open_reports.assert_not_awaited()


@pytest.mark.parametrize(
    "actor",
    [
        _holder(Grant.POST_REMOVE, Grant.POST_RESTRICTED),
        _banned(_holder(Grant.POST_MOVE)),
    ],
    ids=["other-grants", "banned"],
)
async def test_move_post_needs_grant(
    service: ModerationService, session: MagicMock, calls: Calls, actor: Viewer
) -> None:
    with pytest.raises(NotAllowed):
        await _move(service, actor)

    calls.get_post.assert_not_awaited()
    calls.get_group.assert_not_awaited()
    _nothing_written(session, calls)


async def test_move_post_long_reason(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    with pytest.raises(ValueError, match="at most 500"):
        await _move(service, _holder(Grant.POST_MOVE), reason="a" * 501)

    calls.get_post.assert_not_awaited()
    calls.get_group.assert_not_awaited()
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    "post",
    [None, _post_in(ANIME, deleted_at=EARLIER), _post_in(ANIME, **_removed())],
    ids=["unknown", "deleted", "removed"],
)
async def test_move_post_not_found(
    service: ModerationService, session: MagicMock, calls: Calls, post: Post | None
) -> None:
    calls.get_post.return_value = post
    calls.get_group.return_value = MANGA

    with pytest.raises(PostNotFound) as caught:
        await _move(service, _holder(Grant.POST_MOVE))

    assert caught.value.slug == "ABC12"
    assert post is None or post.group is ANIME
    _nothing_written(session, calls)


async def test_move_deleted_post_admin(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    # admins see deleted posts, and still can't move them
    calls.get_post.return_value = _post_in(ANIME, deleted_at=EARLIER)
    calls.get_group.return_value = MANGA

    with pytest.raises(PostNotFound):
        await _move(service, _holder(user_id=1, is_admin=True))

    _nothing_written(session, calls)


async def test_move_removed_post_visible(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post_in(ANIME, **_removed())
    calls.get_post.return_value = post
    calls.get_group.return_value = MANGA

    await _move(service, _holder(Grant.POST_MOVE, Grant.POST_REMOVE))

    assert post.group is MANGA
    assert post.removed_at == EARLIER
    session.commit.assert_awaited_once()


async def test_move_post_unknown_group(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post_in(ANIME)
    calls.get_post.return_value = post

    with pytest.raises(GroupNotFound):
        await _move(service, _holder(Grant.POST_MOVE))

    assert post.group is ANIME
    _nothing_written(session, calls)


async def test_move_post_restricted_group_refused(
    service: ModerationService, session: MagicMock, calls: Calls
) -> None:
    post = _post_in(ANIME)
    calls.get_post.return_value = post
    calls.get_group.return_value = ANNOUNCEMENTS

    with pytest.raises(PostingRestricted):
        await _move(service, _holder(Grant.POST_MOVE))

    assert post.group is ANIME
    _nothing_written(session, calls)


@pytest.mark.parametrize(
    ("grants", "source", "target"),
    [
        ((Grant.POST_MOVE, Grant.POST_RESTRICTED), ANIME, ANNOUNCEMENTS),
        ((Grant.POST_MOVE,), ANNOUNCEMENTS, ANIME),
    ],
    ids=["into", "out-of"],
)
async def test_move_post_restricted_group_allowed(
    service: ModerationService,
    session: MagicMock,
    calls: Calls,
    grants: tuple[Grant, ...],
    source: Group,
    target: Group,
) -> None:
    post = _post_in(source)
    calls.get_post.return_value = post
    calls.get_group.return_value = target

    await _move(service, _holder(*grants))

    assert post.group is target
    session.commit.assert_awaited_once()


@pytest.mark.parametrize("group", [MANGA, ANNOUNCEMENTS], ids=["open", "restricted"])
async def test_move_post_same_group(
    service: ModerationService, session: MagicMock, calls: Calls, group: Group
) -> None:
    post = _post_in(group)
    calls.get_post.return_value = post
    calls.get_group.return_value = group

    assert await _move(service, _holder(Grant.POST_MOVE)) is post

    assert post.group is group
    _nothing_written(session, calls)
