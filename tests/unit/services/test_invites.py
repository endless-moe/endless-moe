from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.users import UserNotFound
from endless_moe.errors import Banned, NotAllowed
from endless_moe.models import InviteCode, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.viewer import Viewer, ViewerBan
from endless_moe.services import invites as invite_service_module
from endless_moe.services.invites import (
    InviteOverview,
    InviteService,
    InviteTree,
    NoInvitesLeft,
)

EXPIRY = timedelta(days=10)
ORIGIN = Origin("203.0.113.5", "UA")

_PATCHED = (
    "get_user",
    "get_user_by_username",
    "lock_user",
    "lock_user_by_username",
    "count_live_invite_codes",
    "list_live_invite_codes",
    "create_invite_code",
    "revoke_invite_code",
    "record_audit_event",
    "get_inviter",
    "list_invitees",
    "count_invitees",
)


@dataclass
class Calls:
    """The functions `InviteService` calls, each replaced by an autospecced mock."""

    get_user: MagicMock
    get_user_by_username: MagicMock
    lock_user: MagicMock
    lock_user_by_username: MagicMock
    count_live_invite_codes: MagicMock
    list_live_invite_codes: MagicMock
    create_invite_code: MagicMock
    revoke_invite_code: MagicMock
    record_audit_event: MagicMock
    get_inviter: MagicMock
    list_invitees: MagicMock
    count_invitees: MagicMock


def _member(invites_available: int) -> User:
    return User(id=7, username="MyUser", is_admin=False, invites_available=invites_available)


def _admin() -> User:
    return User(id=7, username="MyUser", is_admin=True, invites_available=0)


def _viewer(*, is_admin: bool = False, ban: ViewerBan | None = None) -> Viewer:
    return Viewer(id=7, username="MyUser", is_admin=is_admin, grants=frozenset(), ban=ban)


def _banned() -> Viewer:
    return _viewer(ban=ViewerBan(id=1, expires_at=None))


def _codes(count: int) -> list[InviteCode]:
    return [InviteCode(id=i, code=f"ABCDEFGHJKMNPQ{i}") for i in range(2, 2 + count)]


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {name: create_autospec(getattr(invite_service_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(invite_service_module, name, mock)
    calls = Calls(**mocks)
    calls.get_user_by_username.return_value = User(
        id=3, username="SomeOne", is_admin=False, invites_available=2
    )
    calls.get_user.return_value = _member(1)
    calls.lock_user.return_value = _member(1)
    calls.lock_user_by_username.return_value = User(
        id=3, username="SomeOne", is_admin=False, invites_available=0
    )
    calls.count_live_invite_codes.return_value = 0
    calls.list_live_invite_codes.return_value = []
    calls.create_invite_code.return_value = InviteCode(id=1, code="ABCDEFGHJKMNPQR")
    calls.revoke_invite_code.return_value = True
    calls.record_audit_event.return_value = None
    calls.get_inviter.return_value = User(id=2, username="Inviter")
    calls.list_invitees.return_value = [
        (User(id=4, username="Invitee"), datetime(2026, 11, 5, tzinfo=UTC))
    ]
    calls.count_invitees.return_value = 1
    return calls


@pytest.fixture
def service(session: MagicMock) -> InviteService:
    return InviteService(cast(AsyncSession, session), Settings(database_url="", redis_url=""))


async def test_overview_member(service: InviteService, session: MagicMock, calls: Calls) -> None:
    # the allowance is read from the row: it isn't on the Viewer
    codes = _codes(2)
    calls.list_live_invite_codes.return_value = codes
    calls.get_user.return_value = _member(3)

    assert await service.overview(_viewer()) == InviteOverview(codes, 1)
    calls.list_live_invite_codes.assert_awaited_once_with(session, user_id=7, expiry=EXPIRY)
    calls.get_user.assert_awaited_once_with(session, 7)
    session.commit.assert_not_awaited()


async def test_overview_never_negative(service: InviteService, calls: Calls) -> None:
    calls.list_live_invite_codes.return_value = _codes(2)

    calls.get_user.return_value = _member(1)

    assert (await service.overview(_viewer())).remaining == 0


async def test_overview_admin_unlimited(service: InviteService, calls: Calls) -> None:
    calls.list_live_invite_codes.return_value = _codes(2)

    assert (await service.overview(_viewer(is_admin=True))).remaining is None
    calls.get_user.assert_not_awaited()


async def test_generate_locks_then_creates(
    service: InviteService, session: MagicMock, calls: Calls
) -> None:
    locked = calls.lock_user.return_value
    order = MagicMock()
    order.attach_mock(calls.lock_user, "lock_user")
    order.attach_mock(calls.count_live_invite_codes, "count_live")
    order.attach_mock(calls.create_invite_code, "create")
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    invite = await service.generate(_viewer(), ORIGIN)

    assert invite is calls.create_invite_code.return_value
    assert order.mock_calls == [
        call.lock_user(session, 7),
        call.count_live(session, user_id=locked.id, expiry=EXPIRY),
        call.create(session, user_id=locked.id),
        call.record(
            session,
            action=AuditAction.INVITE_GENERATED,
            origin=ORIGIN,
            actor_id=7,
            details={"code": "ABCDEFGHJKMNPQR"},
        ),
        call.commit(),
    ]


async def test_generate_banned(service: InviteService, session: MagicMock, calls: Calls) -> None:
    with pytest.raises(Banned):
        await service.generate(_banned(), ORIGIN)

    calls.lock_user.assert_not_awaited()
    calls.create_invite_code.assert_not_awaited()


async def test_generate_uses_locked_row(
    service: InviteService, session: MagicMock, calls: Calls
) -> None:
    calls.lock_user.return_value = _member(0)

    with pytest.raises(NoInvitesLeft):
        await service.generate(_viewer(), ORIGIN)

    calls.create_invite_code.assert_not_awaited()


async def test_generate_at_allowance_refused(
    service: InviteService, session: MagicMock, calls: Calls
) -> None:
    calls.count_live_invite_codes.return_value = 1

    with pytest.raises(NoInvitesLeft):
        await service.generate(_viewer(), ORIGIN)

    calls.create_invite_code.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    # ends the transaction, releasing the user row lock
    session.rollback.assert_awaited_once()
    session.commit.assert_not_awaited()


async def test_generate_admin_ignores_allowance(
    service: InviteService, session: MagicMock, calls: Calls
) -> None:
    calls.lock_user.return_value = _admin()

    await service.generate(_viewer(), ORIGIN)

    calls.count_live_invite_codes.assert_not_awaited()
    calls.create_invite_code.assert_awaited_once_with(session, user_id=7)
    session.commit.assert_awaited_once()


async def test_revoke_records_event(
    service: InviteService, session: MagicMock, calls: Calls
) -> None:
    user = _viewer()
    order = MagicMock()
    order.attach_mock(calls.revoke_invite_code, "revoke")
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    await service.revoke(user, "ABCDEFGHJKMNPQR", ORIGIN)

    assert order.mock_calls == [
        call.revoke(session, user_id=7, code="ABCDEFGHJKMNPQR"),
        call.record(
            session,
            action=AuditAction.INVITE_REVOKED,
            origin=ORIGIN,
            actor_id=7,
            details={"code": "ABCDEFGHJKMNPQR"},
        ),
        call.commit(),
    ]


async def test_revoke_invite_banned_allowed(
    service: InviteService, session: MagicMock, calls: Calls
) -> None:
    user = _banned()

    await service.revoke(user, "ABCDEFGHJKMNPQR", ORIGIN)

    calls.revoke_invite_code.assert_awaited_once_with(session, user_id=7, code="ABCDEFGHJKMNPQR")
    session.commit.assert_awaited_once_with()


async def test_revoke_nothing_revoked_records_nothing(
    service: InviteService, session: MagicMock, calls: Calls
) -> None:
    calls.revoke_invite_code.return_value = False

    await service.revoke(_viewer(), "ABCDEFGHJKMNPQR", ORIGIN)

    calls.record_audit_event.assert_not_called()
    session.commit.assert_awaited_once()


async def test_invite_target(service: InviteService, session: MagicMock, calls: Calls) -> None:
    target = await service.invite_target("someone")

    assert target is calls.get_user_by_username.return_value
    calls.get_user_by_username.assert_awaited_once_with(session, "someone", with_grants=True)
    calls.lock_user_by_username.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_invite_target_unknown(service: InviteService, calls: Calls) -> None:
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await service.invite_target("someone")


async def test_set_invites_available(
    service: InviteService, session: MagicMock, calls: Calls
) -> None:
    order = MagicMock()
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    target = await service.set_invites_available(
        actor=_viewer(is_admin=True), username="someone", value=3, origin=ORIGIN
    )

    assert target is calls.lock_user_by_username.return_value
    assert target.invites_available == 3
    calls.lock_user_by_username.assert_awaited_once_with(session, "someone", with_grants=True)
    assert order.mock_calls == [
        call.record(
            session,
            action=AuditAction.INVITES_SET,
            origin=ORIGIN,
            actor_id=7,
            target_user_id=3,
            details={"invites_available": 3},
        ),
        call.commit(),
    ]


@pytest.mark.parametrize(
    ("target", "error"),
    [
        (None, UserNotFound),
        (User(id=3, username="SomeOne", is_admin=True, invites_available=0), NotAllowed),
    ],
)
async def test_set_invites_unknown_or_admin_target(
    service: InviteService,
    session: MagicMock,
    calls: Calls,
    target: User | None,
    error: type[Exception],
) -> None:
    calls.lock_user_by_username.return_value = target

    with pytest.raises(error):
        await service.set_invites_available(
            actor=_viewer(is_admin=True), username="SomeOne", value=3, origin=ORIGIN
        )

    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_invite_tree(service: InviteService, session: MagicMock, calls: Calls) -> None:
    tree = await service.invite_tree(_viewer(is_admin=True), "someone")

    target = calls.get_user_by_username.return_value
    assert tree == InviteTree(
        target, calls.get_inviter.return_value, calls.list_invitees.return_value
    )
    calls.get_user_by_username.assert_awaited_once_with(session, "someone")
    calls.get_inviter.assert_awaited_once_with(session, 3)
    calls.list_invitees.assert_awaited_once_with(session, 3)
    session.commit.assert_not_awaited()


async def test_invite_tree_admin_only(service: InviteService, calls: Calls) -> None:
    with pytest.raises(NotAllowed):
        await service.invite_tree(_viewer(), "someone")

    calls.get_user_by_username.assert_not_awaited()
    calls.get_inviter.assert_not_awaited()
    calls.list_invitees.assert_not_awaited()


async def test_invite_tree_unknown(service: InviteService, calls: Calls) -> None:
    # deleted accounts have no username, so the lookup misses them as well
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await service.invite_tree(_viewer(is_admin=True), "someone")

    calls.get_inviter.assert_not_awaited()


async def test_invite_tree_deleted_user(service: InviteService, calls: Calls) -> None:
    deleted_at = datetime(2026, 11, 1, tzinfo=UTC)
    inviter = User(id=2, username=None, deleted_at=deleted_at)
    invitee = (User(id=4, username=None, deleted_at=deleted_at), deleted_at)
    calls.get_inviter.return_value = inviter
    calls.list_invitees.return_value = [invitee]

    tree = await service.invite_tree(_viewer(is_admin=True), "someone")

    assert tree.inviter is inviter
    assert tree.invitees == [invitee]


async def test_invitee_count(service: InviteService, session: MagicMock, calls: Calls) -> None:
    target = User(id=3, username="SomeOne")

    assert await service.invitee_count(_viewer(is_admin=True), target) == 1

    calls.count_invitees.assert_awaited_once_with(session, 3)
    session.commit.assert_not_awaited()


async def test_invitee_count_admin_only(service: InviteService, calls: Calls) -> None:
    with pytest.raises(NotAllowed):
        await service.invitee_count(_viewer(), User(id=3, username="SomeOne"))

    calls.count_invitees.assert_not_awaited()
