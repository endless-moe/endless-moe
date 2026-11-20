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
)


@dataclass
class Calls:
    """The functions `ModerationService` calls, each replaced by an autospecced mock."""

    get_post: MagicMock
    get_comment: MagicMock
    record_post_log_entry: MagicMock
    record_mod_action: MagicMock
    record_audit_event: MagicMock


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
