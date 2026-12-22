from dataclasses import dataclass
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.users import UserNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import ModActionEntry, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.mod_action import ModAction
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services import grants as grant_service_module
from endless_moe.services.grants import GrantService

ORIGIN = Origin("203.0.113.5", "UA")
ADMIN = Viewer(id=1, username="Admin", is_admin=True, grants=frozenset(), ban=None)

_PATCHED = (
    "lock_user_by_username",
    "list_user_grants",
    "replace_user_grants",
    "record_mod_action",
    "record_audit_event",
    "list_site_grant_holders",
    "banned_user_ids",
)


@dataclass
class Calls:
    """The functions `GrantService` calls, each replaced by an autospecced mock."""

    lock_user_by_username: MagicMock
    list_user_grants: MagicMock
    replace_user_grants: MagicMock
    record_mod_action: MagicMock
    record_audit_event: MagicMock
    list_site_grant_holders: MagicMock
    banned_user_ids: MagicMock


@pytest.fixture
def target() -> User:
    return User(id=3, username="SomeOne", is_admin=False)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, target: User) -> Calls:
    mocks = {name: create_autospec(getattr(grant_service_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(grant_service_module, name, mock)
    calls = Calls(**mocks)
    calls.lock_user_by_username.return_value = target
    calls.list_user_grants.return_value = frozenset()
    calls.replace_user_grants.return_value = ([], [])
    calls.record_mod_action.side_effect = [ModActionEntry(id=11), ModActionEntry(id=12)]
    calls.record_audit_event.return_value = None
    calls.list_site_grant_holders.return_value = []
    calls.banned_user_ids.return_value = set()
    return calls


@pytest.fixture
def service(session: MagicMock) -> GrantService:
    return GrantService(cast(AsyncSession, session))


async def _set(service: GrantService, grants: set[Grant]) -> User:
    return await service.set_grants(actor=ADMIN, username="someone", grants=grants, origin=ORIGIN)


def _order(session: MagicMock, calls: Calls) -> MagicMock:
    order = MagicMock()
    order.attach_mock(calls.record_mod_action, "record_mod_action")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")
    return order


async def test_set_grants_adds(
    service: GrantService, session: MagicMock, calls: Calls, target: User
) -> None:
    calls.replace_user_grants.return_value = ([Grant.EDIT_TAGS, Grant.EDIT_TITLE], [])
    order = _order(session, calls)

    assert await _set(service, {Grant.EDIT_TAGS, Grant.EDIT_TITLE}) is target

    calls.lock_user_by_username.assert_awaited_once_with(session, "someone")
    calls.replace_user_grants.assert_awaited_once_with(
        session, user_id=3, grants={Grant.EDIT_TAGS, Grant.EDIT_TITLE}, granted_by_id=1
    )
    assert order.mock_calls == [
        call.record_mod_action(
            session,
            action=ModAction.GRANT_ADDED,
            actor_id=1,
            target_user_id=3,
            details={"grant": "post.edit_tags"},
        ),
        call.record_audit_event(
            session,
            action=AuditAction.GRANT_ADDED,
            origin=ORIGIN,
            actor_id=1,
            target_user_id=3,
            details={"mod_action_id": 11},
        ),
        call.record_mod_action(
            session,
            action=ModAction.GRANT_ADDED,
            actor_id=1,
            target_user_id=3,
            details={"grant": "post.edit_title"},
        ),
        call.record_audit_event(
            session,
            action=AuditAction.GRANT_ADDED,
            origin=ORIGIN,
            actor_id=1,
            target_user_id=3,
            details={"mod_action_id": 12},
        ),
        call.commit(),
    ]


async def test_set_grants_removes(service: GrantService, session: MagicMock, calls: Calls) -> None:
    calls.replace_user_grants.return_value = ([Grant.EDIT_TITLE], [Grant.EDIT_TAGS])
    order = _order(session, calls)

    await _set(service, {Grant.EDIT_TITLE})

    assert order.mock_calls[2:5] == [
        call.record_mod_action(
            session,
            action=ModAction.GRANT_REMOVED,
            actor_id=1,
            target_user_id=3,
            details={"grant": "post.edit_tags"},
        ),
        call.record_audit_event(
            session,
            action=AuditAction.GRANT_REMOVED,
            origin=ORIGIN,
            actor_id=1,
            target_user_id=3,
            details={"mod_action_id": 12},
        ),
        call.commit(),
    ]


async def test_set_grants_everything_drops_others(
    service: GrantService, session: MagicMock, calls: Calls
) -> None:
    calls.replace_user_grants.return_value = ([Grant.ALL], [])

    await _set(service, {Grant.ALL, Grant.EDIT_TAGS})

    calls.replace_user_grants.assert_awaited_once_with(
        session, user_id=3, grants={Grant.ALL}, granted_by_id=1
    )
    calls.record_mod_action.assert_awaited_once_with(
        session,
        action=ModAction.GRANT_ADDED,
        actor_id=1,
        target_user_id=3,
        details={"grant": "all"},
    )


async def test_set_grants_empty_removes_all(
    service: GrantService, session: MagicMock, calls: Calls
) -> None:
    calls.replace_user_grants.return_value = ([], [Grant.ALL])

    await _set(service, set())

    calls.replace_user_grants.assert_awaited_once_with(
        session, user_id=3, grants=set(), granted_by_id=1
    )
    calls.record_mod_action.assert_awaited_once_with(
        session,
        action=ModAction.GRANT_REMOVED,
        actor_id=1,
        target_user_id=3,
        details={"grant": "all"},
    )
    session.commit.assert_awaited_once()


async def test_set_grants_unchanged_records_nothing(
    service: GrantService, session: MagicMock, calls: Calls, target: User
) -> None:
    assert await _set(service, {Grant.EDIT_TAGS}) is target

    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    # the commit releases the target's row lock
    session.commit.assert_awaited_once()


async def test_set_grants_unknown_user(
    service: GrantService, session: MagicMock, calls: Calls
) -> None:
    calls.lock_user_by_username.return_value = None

    with pytest.raises(UserNotFound) as raised:
        await _set(service, {Grant.EDIT_TAGS})

    assert raised.value.username == "someone"
    calls.replace_user_grants.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_set_grants_target_admin(
    service: GrantService, session: MagicMock, calls: Calls, target: User
) -> None:
    target.is_admin = True

    with pytest.raises(NotAllowed):
        await _set(service, {Grant.EDIT_TAGS})

    calls.replace_user_grants.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_site_grants(service: GrantService, session: MagicMock, calls: Calls) -> None:
    calls.list_user_grants.return_value = frozenset({"post.lock"})

    assert await service.site_grants(User(id=3, username="someone")) == frozenset({"post.lock"})
    calls.list_user_grants.assert_awaited_once_with(session, 3)


MOD = Viewer(id=9, username="Mod", is_admin=False, grants=frozenset({"all"}), ban=None)


def _user(user_id: int, username: str, *, is_admin: bool = False) -> User:
    return User(id=user_id, username=username, is_admin=is_admin)


async def test_roster_orders_by_role_then_name(service: GrantService, calls: Calls) -> None:
    calls.list_site_grant_holders.return_value = [
        (_user(1, "zed"), frozenset({"all"})),
        (_user(2, "Amy"), frozenset({"post.edit_tags"})),
        (_user(3, "bob"), frozenset({"all"})),
        (_user(4, "root", is_admin=True), frozenset()),
    ]

    entries = await service.roster(MOD)

    assert [entry.user.username for entry in entries] == ["root", "bob", "zed", "Amy"]
    assert [entry.role for entry in entries] == ["Admin", "Moderator", "Moderator", "Trusted user"]
    assert calls.banned_user_ids.await_args is not None
    assert calls.banned_user_ids.await_args.args[1] == {1, 2, 3, 4}


async def test_roster_grant_labels(service: GrantService, calls: Calls) -> None:
    calls.list_site_grant_holders.return_value = [
        (_user(1, "a"), frozenset({"post.edit_title", "post.edit_tags"})),
        (_user(2, "b"), frozenset({"all"})),
        (_user(3, "c", is_admin=True), frozenset({"all"})),
    ]

    entries = await service.roster(MOD)

    assert [(entry.user.username, entry.grants) for entry in entries] == [
        ("c", []),
        ("b", ["Everything"]),
        ("a", ["Edit tags", "Edit title"]),
    ]


async def test_roster_banned_holder_hidden_for_non_admin(
    service: GrantService, calls: Calls
) -> None:
    calls.list_site_grant_holders.return_value = [
        (_user(1, "a"), frozenset({"all"})),
        (_user(2, "b"), frozenset({"all"})),
    ]
    calls.banned_user_ids.return_value = {2}

    entries = await service.roster(MOD)

    assert [(entry.user.username, entry.banned) for entry in entries] == [("a", False)]


async def test_roster_banned_holder_marked_for_admin(service: GrantService, calls: Calls) -> None:
    calls.list_site_grant_holders.return_value = [(_user(2, "b"), frozenset({"all"}))]
    calls.banned_user_ids.return_value = {2}

    entries = await service.roster(ADMIN)

    assert [(entry.user.username, entry.banned) for entry in entries] == [("b", True)]


async def test_roster_empty(service: GrantService, calls: Calls) -> None:
    assert await service.roster(MOD) == []
