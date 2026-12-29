from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, call

import pytest

from endless_moe.config import Settings
from endless_moe.data.users import UserNotFound
from endless_moe.errors import Banned, NotAllowed
from endless_moe.models import InviteCode, User
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.viewer import Viewer
from endless_moe.services import invites as invites_module
from endless_moe.services.invites import (
    InviteOverview,
    InviteService,
    InviteTree,
    NoInvitesLeft,
)
from tests.unit.builders import make_user, make_viewer
from tests.unit.mocks import patch_calls

EXPIRY = timedelta(days=10)
ORIGIN = Origin("203.0.113.5", "UA")


def _member(invites_available: int) -> User:
    return make_user(id=7, username="MyUser", invites_available=invites_available)


def _codes(count: int) -> list[InviteCode]:
    return [InviteCode(id=i, code=f"ABCDEFGHJKMNPQ{i}") for i in range(2, 2 + count)]


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        invites_module,
        "banned_user_ids",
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
    calls.banned_user_ids.return_value = set()
    calls.get_user_by_username.return_value = make_user(id=3)
    calls.get_user.return_value = _member(1)
    calls.lock_user.return_value = _member(1)
    calls.lock_user_by_username.return_value = make_user(id=3, invites_available=0)
    calls.count_live_invite_codes.return_value = 0
    calls.list_live_invite_codes.return_value = []
    calls.create_invite_code.return_value = InviteCode(id=1, code="ABCDEFGHJKMNPQR")
    calls.revoke_invite_code.return_value = True
    calls.record_audit_event.return_value = None
    calls.get_inviter.return_value = make_user(id=2, username="Inviter")
    calls.list_invitees.return_value = [
        (make_user(id=4, username="Invitee"), datetime(2026, 11, 5, tzinfo=UTC))
    ]
    calls.count_invitees.return_value = 1
    return calls


@pytest.fixture
def service(session: MagicMock) -> InviteService:
    return InviteService(session, Settings(database_url="", redis_url=""))


@pytest.mark.parametrize(("available", "remaining"), [(3, 1), (1, 0)], ids=["left", "over"])
async def test_overview_member(
    service: InviteService,
    session: MagicMock,
    calls: SimpleNamespace,
    available: int,
    remaining: int,
) -> None:
    # the allowance comes from the row because it isn't on the Viewer
    codes = _codes(2)
    calls.list_live_invite_codes.return_value = codes
    calls.get_user.return_value = _member(available)

    assert await service.overview(make_viewer(id=7)) == InviteOverview(codes, remaining)

    calls.list_live_invite_codes.assert_awaited_once_with(session, user_id=7, expiry=EXPIRY)
    calls.get_user.assert_awaited_once_with(session, 7)
    session.commit.assert_not_awaited()


async def test_overview_admin_unlimited(service: InviteService, calls: SimpleNamespace) -> None:
    calls.list_live_invite_codes.return_value = _codes(2)

    assert (await service.overview(make_viewer(id=7, is_admin=True))).remaining is None
    calls.get_user.assert_not_awaited()


async def test_generate(service: InviteService, session: MagicMock, calls: SimpleNamespace) -> None:
    locked = calls.lock_user.return_value
    order = MagicMock()
    order.attach_mock(calls.lock_user, "lock_user")
    order.attach_mock(calls.count_live_invite_codes, "count_live")
    order.attach_mock(calls.create_invite_code, "create")
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    invite = await service.generate(make_viewer(id=7), ORIGIN)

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


async def test_generate_banned(
    service: InviteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    with pytest.raises(Banned):
        await service.generate(make_viewer(id=7, banned=True), ORIGIN)

    calls.lock_user.assert_not_awaited()
    calls.create_invite_code.assert_not_awaited()


async def test_generate_banned_while_waiting_for_lock(
    service: InviteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.banned_user_ids.return_value = {7}
    order = MagicMock()
    order.attach_mock(calls.lock_user, "lock_user")
    order.attach_mock(calls.banned_user_ids, "banned")
    order.attach_mock(session.commit, "commit")

    with pytest.raises(Banned):
        await service.generate(make_viewer(id=7), ORIGIN)

    assert order.mock_calls == [
        call.lock_user(session, 7),
        call.banned(session, {7}, now=ANY),
        # releases the lock on the user row
        call.commit(),
    ]
    calls.create_invite_code.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.rollback.assert_not_awaited()


@pytest.mark.parametrize(("available", "live"), [(0, 0), (1, 1)])
async def test_generate_none_left(
    service: InviteService,
    session: MagicMock,
    calls: SimpleNamespace,
    available: int,
    live: int,
) -> None:
    # `get_user` returns an allowance of 1, but only the locked row's allowance counts
    calls.lock_user.return_value = _member(available)
    calls.count_live_invite_codes.return_value = live

    with pytest.raises(NoInvitesLeft):
        await service.generate(make_viewer(id=7), ORIGIN)

    calls.create_invite_code.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    # releases the lock on the user row
    session.commit.assert_awaited_once()
    # a rollback would expire the tag list that the page uses
    session.rollback.assert_not_awaited()


async def test_generate_admin_ignores_allowance(
    service: InviteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.lock_user.return_value = make_user(
        id=7, username="MyUser", is_admin=True, invites_available=0
    )

    await service.generate(make_viewer(id=7), ORIGIN)

    calls.count_live_invite_codes.assert_not_awaited()
    calls.create_invite_code.assert_awaited_once_with(session, user_id=7)
    session.commit.assert_awaited_once()


@pytest.mark.parametrize(
    "actor", [make_viewer(id=7), make_viewer(id=7, banned=True)], ids=["member", "banned"]
)
async def test_revoke(
    service: InviteService, session: MagicMock, calls: SimpleNamespace, actor: Viewer
) -> None:
    order = MagicMock()
    order.attach_mock(calls.revoke_invite_code, "revoke")
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    await service.revoke(actor, "ABCDEFGHJKMNPQR", ORIGIN)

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


async def test_revoke_unknown_code(
    service: InviteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.revoke_invite_code.return_value = False

    await service.revoke(make_viewer(id=7), "ABCDEFGHJKMNPQR", ORIGIN)

    calls.record_audit_event.assert_not_called()
    session.commit.assert_awaited_once()


async def test_invite_target(
    service: InviteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    target = await service.invite_target("someone")

    assert target is calls.get_user_by_username.return_value
    calls.get_user_by_username.assert_awaited_once_with(session, "someone")
    calls.lock_user_by_username.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_invite_target_unknown(service: InviteService, calls: SimpleNamespace) -> None:
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await service.invite_target("someone")


async def test_set_invites_available(
    service: InviteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    order = MagicMock()
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    target = await service.set_invites_available(
        actor=make_viewer(id=7, is_admin=True), username="someone", value=3, origin=ORIGIN
    )

    assert target is calls.lock_user_by_username.return_value
    assert target.invites_available == 3
    calls.lock_user_by_username.assert_awaited_once_with(session, "someone")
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


async def test_set_invites_available_unknown_user(
    service: InviteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.lock_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await service.set_invites_available(
            actor=make_viewer(id=7, is_admin=True), username="SomeOne", value=3, origin=ORIGIN
        )

    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_set_invites_available_admin_target(
    service: InviteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    target = make_user(id=3, is_admin=True, invites_available=0)
    calls.lock_user_by_username.return_value = target

    with pytest.raises(NotAllowed):
        await service.set_invites_available(
            actor=make_viewer(id=7, is_admin=True), username="SomeOne", value=3, origin=ORIGIN
        )

    assert target.invites_available == 0
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_invite_tree(
    service: InviteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    tree = await service.invite_tree(make_viewer(id=7, is_admin=True), "someone")

    target = calls.get_user_by_username.return_value
    assert tree == InviteTree(
        target, calls.get_inviter.return_value, calls.list_invitees.return_value
    )
    calls.get_user_by_username.assert_awaited_once_with(session, "someone")
    calls.get_inviter.assert_awaited_once_with(session, 3)
    calls.list_invitees.assert_awaited_once_with(session, 3)
    session.commit.assert_not_awaited()


async def test_invite_tree_admin_only(service: InviteService, calls: SimpleNamespace) -> None:
    with pytest.raises(NotAllowed):
        await service.invite_tree(make_viewer(id=7), "someone")

    calls.get_user_by_username.assert_not_awaited()
    calls.get_inviter.assert_not_awaited()
    calls.list_invitees.assert_not_awaited()


async def test_invite_tree_unknown(service: InviteService, calls: SimpleNamespace) -> None:
    # deleted accounts have no username, so the lookup misses them as well
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await service.invite_tree(make_viewer(id=7, is_admin=True), "someone")

    calls.get_inviter.assert_not_awaited()


async def test_invite_tree_deleted_user(service: InviteService, calls: SimpleNamespace) -> None:
    deleted_at = datetime(2026, 11, 1, tzinfo=UTC)
    inviter = make_user(id=2, username=None, deleted_at=deleted_at)
    invitee = (make_user(id=4, username=None, deleted_at=deleted_at), deleted_at)
    calls.get_inviter.return_value = inviter
    calls.list_invitees.return_value = [invitee]

    tree = await service.invite_tree(make_viewer(id=7, is_admin=True), "someone")

    assert tree.inviter is inviter
    assert tree.invitees == [invitee]


async def test_invitee_count(
    service: InviteService, session: MagicMock, calls: SimpleNamespace
) -> None:
    target = make_user(id=3)

    assert await service.invitee_count(make_viewer(id=7, is_admin=True), target) == 1

    calls.count_invitees.assert_awaited_once_with(session, 3)
    session.commit.assert_not_awaited()


async def test_invitee_count_admin_only(service: InviteService, calls: SimpleNamespace) -> None:
    with pytest.raises(NotAllowed):
        await service.invitee_count(make_viewer(id=7), make_user(id=3))

    calls.count_invitees.assert_not_awaited()
