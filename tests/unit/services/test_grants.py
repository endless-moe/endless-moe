from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest

from endless_moe.data.users import UserNotFound
from endless_moe.errors import NotAllowed
from endless_moe.models import ModActionEntry, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.mod_action import ModAction
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services import grants as grant_service_module
from endless_moe.services.grants import GrantService
from tests.unit.builders import make_user, make_viewer
from tests.unit.mocks import patch_calls

ORIGIN = Origin("203.0.113.5", "UA")
ADMIN = make_viewer(id=1, is_admin=True)
MOD = make_viewer(Grant.ALL, id=9)


@pytest.fixture
def target() -> User:
    return make_user(id=3)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, target: User) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        grant_service_module,
        "lock_user_by_username",
        "list_user_grants",
        "replace_user_grants",
        "record_mod_action",
        "record_audit_event",
        "list_site_grant_holders",
        "banned_user_ids",
    )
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
    return GrantService(session)


async def _set(service: GrantService, grants: set[Grant]) -> User:
    return await service.set_grants(actor=ADMIN, username="someone", grants=grants, origin=ORIGIN)


def _order(session: MagicMock, calls: SimpleNamespace) -> MagicMock:
    order = MagicMock()
    order.attach_mock(calls.record_mod_action, "record_mod_action")
    order.attach_mock(calls.record_audit_event, "record_audit_event")
    order.attach_mock(session.commit, "commit")
    return order


async def test_set_grants_adds(
    service: GrantService, session: MagicMock, calls: SimpleNamespace, target: User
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


async def test_set_grants_removes(
    service: GrantService, session: MagicMock, calls: SimpleNamespace
) -> None:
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
    service: GrantService, session: MagicMock, calls: SimpleNamespace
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
    service: GrantService, session: MagicMock, calls: SimpleNamespace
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
    service: GrantService, session: MagicMock, calls: SimpleNamespace, target: User
) -> None:
    assert await _set(service, {Grant.EDIT_TAGS}) is target

    calls.record_mod_action.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    # the commit releases the target's row lock
    session.commit.assert_awaited_once()


async def test_set_grants_unknown_user(
    service: GrantService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.lock_user_by_username.return_value = None

    with pytest.raises(UserNotFound) as raised:
        await _set(service, {Grant.EDIT_TAGS})

    assert raised.value.username == "someone"
    calls.replace_user_grants.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_set_grants_target_admin(
    service: GrantService, session: MagicMock, calls: SimpleNamespace, target: User
) -> None:
    target.is_admin = True

    with pytest.raises(NotAllowed):
        await _set(service, {Grant.EDIT_TAGS})

    calls.replace_user_grants.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_site_grants(
    service: GrantService, session: MagicMock, calls: SimpleNamespace, target: User
) -> None:
    calls.list_user_grants.return_value = frozenset({"post.lock"})

    assert await service.site_grants(target) == frozenset({"post.lock"})
    calls.list_user_grants.assert_awaited_once_with(session, 3)


async def test_roster(service: GrantService, calls: SimpleNamespace) -> None:
    calls.list_site_grant_holders.return_value = [
        (make_user(id=1, username="Zed"), frozenset({"all"})),
        (make_user(id=2, username="Amy"), frozenset({"post.edit_title", "post.edit_tags"})),
        (make_user(id=3, username="bob"), frozenset({"all"})),
        (make_user(id=4, username="root", is_admin=True), frozenset()),
        (make_user(id=5, username="Boss", is_admin=True), frozenset({"all"})),
    ]

    entries = await service.roster(MOD)

    # by role, then name
    assert [(entry.user.username, entry.role, entry.grants) for entry in entries] == [
        ("Boss", "Admin", []),
        ("root", "Admin", []),
        ("bob", "Moderator", ["Everything"]),
        ("Zed", "Moderator", ["Everything"]),
        ("Amy", "Trusted user", ["Edit tags", "Edit title"]),
    ]
    assert calls.banned_user_ids.await_args is not None
    assert calls.banned_user_ids.await_args.args[1] == {1, 2, 3, 4, 5}


@pytest.mark.parametrize(
    ("viewer", "listed"),
    [(MOD, [("a", False)]), (ADMIN, [("a", False), ("b", True)])],
    ids=["moderator", "admin"],
)
async def test_roster_banned_holder(
    service: GrantService, calls: SimpleNamespace, viewer: Viewer, listed: list[tuple[str, bool]]
) -> None:
    calls.list_site_grant_holders.return_value = [
        (make_user(id=1, username="a"), frozenset({"all"})),
        (make_user(id=2, username="b"), frozenset({"all"})),
    ]
    calls.banned_user_ids.return_value = {2}

    entries = await service.roster(viewer)

    assert [(entry.user.username, entry.banned) for entry in entries] == listed


async def test_roster_empty(service: GrantService, calls: SimpleNamespace) -> None:
    assert await service.roster(MOD) == []
