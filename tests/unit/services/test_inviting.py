from dataclasses import dataclass
from datetime import timedelta
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.errors import NotAllowed
from endless_moe.models import InviteCode, User
from endless_moe.services import inviting as inviting_module
from endless_moe.services.inviting import (
    InviteOverview,
    InvitingService,
    NoInvitesLeft,
)
from endless_moe.services.users import UserNotFound

EXPIRY = timedelta(days=10)

_PATCHED = (
    "get_user_by_username",
    "lock_user",
    "lock_user_by_username",
    "count_live_invite_codes",
    "list_live_invite_codes",
    "create_invite_code",
    "revoke_invite_code",
)


@dataclass
class Calls:
    """The functions `InvitingService` calls, each replaced by an autospecced mock."""

    get_user_by_username: MagicMock
    lock_user: MagicMock
    lock_user_by_username: MagicMock
    count_live_invite_codes: MagicMock
    list_live_invite_codes: MagicMock
    create_invite_code: MagicMock
    revoke_invite_code: MagicMock


def _member(invites_available: int) -> User:
    return User(id=7, username="MyUser", is_admin=False, invites_available=invites_available)


def _admin() -> User:
    return User(id=7, username="MyUser", is_admin=True, invites_available=0)


def _codes(count: int) -> list[InviteCode]:
    return [InviteCode(id=i, code=f"ABCDEFGHJKMNPQ{i}") for i in range(2, 2 + count)]


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {name: create_autospec(getattr(inviting_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(inviting_module, name, mock)
    calls = Calls(**mocks)
    calls.get_user_by_username.return_value = User(
        id=3, username="SomeOne", is_admin=False, invites_available=2
    )
    calls.lock_user.return_value = _member(1)
    calls.lock_user_by_username.return_value = User(
        id=3, username="SomeOne", is_admin=False, invites_available=0
    )
    calls.count_live_invite_codes.return_value = 0
    calls.list_live_invite_codes.return_value = []
    calls.create_invite_code.return_value = InviteCode(id=1, code="ABCDEFGHJKMNPQR")
    return calls


@pytest.fixture
def service(session: MagicMock) -> InvitingService:
    return InvitingService(cast(AsyncSession, session), Settings(database_url="", redis_url=""))


async def test_overview_member(service: InvitingService, session: MagicMock, calls: Calls) -> None:
    user = _member(3)
    codes = _codes(2)
    calls.list_live_invite_codes.return_value = codes

    assert await service.overview(user) == InviteOverview(codes, 1)
    calls.list_live_invite_codes.assert_awaited_once_with(session, user=user, expiry=EXPIRY)
    session.commit.assert_not_awaited()


async def test_overview_never_negative(service: InvitingService, calls: Calls) -> None:
    calls.list_live_invite_codes.return_value = _codes(2)

    assert (await service.overview(_member(1))).remaining == 0


async def test_overview_admin_unlimited(service: InvitingService, calls: Calls) -> None:
    calls.list_live_invite_codes.return_value = _codes(2)

    assert (await service.overview(_admin())).remaining is None


async def test_generate_locks_then_creates(
    service: InvitingService, session: MagicMock, calls: Calls
) -> None:
    locked = calls.lock_user.return_value
    order = MagicMock()
    order.attach_mock(calls.lock_user, "lock_user")
    order.attach_mock(calls.count_live_invite_codes, "count_live")
    order.attach_mock(calls.create_invite_code, "create")
    order.attach_mock(session.commit, "commit")

    invite = await service.generate(_member(1))

    assert invite is calls.create_invite_code.return_value
    assert order.mock_calls == [
        call.lock_user(session, 7),
        call.count_live(session, user=locked, expiry=EXPIRY),
        call.create(session, user=locked),
        call.commit(),
    ]


async def test_generate_uses_locked_row(
    service: InvitingService, session: MagicMock, calls: Calls
) -> None:
    calls.lock_user.return_value = _member(0)

    with pytest.raises(NoInvitesLeft):
        await service.generate(_member(5))

    calls.create_invite_code.assert_not_awaited()


async def test_generate_at_allowance_refused(
    service: InvitingService, session: MagicMock, calls: Calls
) -> None:
    calls.count_live_invite_codes.return_value = 1

    with pytest.raises(NoInvitesLeft):
        await service.generate(_member(1))

    calls.create_invite_code.assert_not_awaited()
    # ends the transaction, releasing the user row lock, without writing anything
    session.commit.assert_awaited_once()
    session.rollback.assert_not_awaited()


async def test_generate_admin_ignores_allowance(
    service: InvitingService, session: MagicMock, calls: Calls
) -> None:
    calls.lock_user.return_value = _admin()

    await service.generate(_member(0))

    calls.count_live_invite_codes.assert_not_awaited()
    calls.create_invite_code.assert_awaited_once_with(session, user=calls.lock_user.return_value)
    session.commit.assert_awaited_once()


async def test_revoke(service: InvitingService, session: MagicMock, calls: Calls) -> None:
    user = _member(1)

    await service.revoke(user, "ABCDEFGHJKMNPQR")

    calls.revoke_invite_code.assert_awaited_once_with(session, user=user, code="ABCDEFGHJKMNPQR")
    session.commit.assert_awaited_once()


async def test_invite_target(service: InvitingService, session: MagicMock, calls: Calls) -> None:
    target = await service.invite_target("someone")

    assert target is calls.get_user_by_username.return_value
    calls.get_user_by_username.assert_awaited_once_with(session, "someone")
    calls.lock_user_by_username.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_invite_target_unknown(service: InvitingService, calls: Calls) -> None:
    calls.get_user_by_username.return_value = None

    with pytest.raises(UserNotFound):
        await service.invite_target("someone")


async def test_set_invites_available(
    service: InvitingService, session: MagicMock, calls: Calls
) -> None:
    target = await service.set_invites_available(username="someone", value=3)

    assert target is calls.lock_user_by_username.return_value
    assert target.invites_available == 3
    calls.lock_user_by_username.assert_awaited_once_with(session, "someone")
    session.commit.assert_awaited_once()


@pytest.mark.parametrize(
    ("target", "error"),
    [
        (None, UserNotFound),
        (User(id=3, username="SomeOne", is_admin=True, invites_available=0), NotAllowed),
    ],
)
async def test_set_invites_unknown_or_admin_target(
    service: InvitingService,
    session: MagicMock,
    calls: Calls,
    target: User | None,
    error: type[Exception],
) -> None:
    calls.lock_user_by_username.return_value = target

    with pytest.raises(error):
        await service.set_invites_available(username="SomeOne", value=3)

    session.commit.assert_not_awaited()
