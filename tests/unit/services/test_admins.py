import re
from dataclasses import dataclass
from typing import cast
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.models import User
from endless_moe.services import admins as admins_module
from endless_moe.services.admins import AdminInvalid, create_admin, set_admin
from endless_moe.services.users import UsernameTaken, UserNotFound

PASSWORD = "mai waifu"

_PATCHED = ("hash_secret", "create_user", "lock_user_by_username")


@dataclass
class Calls:
    """The functions `services.admins` calls, each replaced by an autospecced mock."""

    hash_secret: MagicMock
    create_user: MagicMock
    lock_user_by_username: MagicMock


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {name: create_autospec(getattr(admins_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(admins_module, name, mock)
    calls = Calls(**mocks)
    calls.hash_secret.return_value = "hashed"
    calls.create_user.return_value = User(id=7, username="MyUser", is_admin=False)
    calls.lock_user_by_username.return_value = User(id=7, username="MyUser", is_admin=False)
    return calls


async def test_create_admin(session: MagicMock, calls: Calls) -> None:
    user = await create_admin(cast(AsyncSession, session), username="MyUser", password=PASSWORD)

    assert user is calls.create_user.return_value
    assert user.is_admin is True
    calls.hash_secret.assert_awaited_once_with(PASSWORD)
    calls.create_user.assert_awaited_once_with(session, username="MyUser", password_hash="hashed")
    session.commit.assert_awaited_once()


async def test_create_admin_strips_username_normalizes_password(
    session: MagicMock, calls: Calls
) -> None:
    await create_admin(
        cast(AsyncSession, session),
        username="\u3000 MyUser\u00a0",
        password=" cafe\u0301 \uff50\uff41\uff53\uff53 ",
    )

    assert calls.create_user.await_args is not None
    assert calls.create_user.await_args.kwargs["username"] == "MyUser"
    calls.hash_secret.assert_awaited_once_with(" caf\u00e9 pass ")


@pytest.mark.parametrize(
    ("username", "password", "message"),
    [
        ("a", PASSWORD, "Usernames must be 3-"),
        ("MyUser", "short", "Passwords must be at least 8 characters."),
    ],
)
async def test_create_admin_invalid(
    session: MagicMock, calls: Calls, username: str, password: str, message: str
) -> None:
    with pytest.raises(AdminInvalid, match=f"^{re.escape(message)}"):
        await create_admin(cast(AsyncSession, session), username=username, password=password)

    calls.hash_secret.assert_not_awaited()
    calls.create_user.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_create_admin_reports_every_error(session: MagicMock, calls: Calls) -> None:
    with pytest.raises(AdminInvalid) as raised:
        await create_admin(cast(AsyncSession, session), username="a", password="short")

    message = str(raised.value)
    assert message.startswith("Usernames must be 3-")
    assert message.endswith(" Passwords must be at least 8 characters.")


async def test_create_admin_taken(session: MagicMock, calls: Calls) -> None:
    calls.create_user.side_effect = UsernameTaken("MyUser")

    with pytest.raises(AdminInvalid, match=r"^The username MyUser is already taken\.$"):
        await create_admin(cast(AsyncSession, session), username="MyUser", password=PASSWORD)

    session.commit.assert_not_awaited()


@pytest.mark.parametrize("is_admin", [True, False])
async def test_set_admin(session: MagicMock, calls: Calls, is_admin: bool) -> None:
    locked = User(id=7, username="MyUser", is_admin=not is_admin)
    calls.lock_user_by_username.return_value = locked

    user = await set_admin(cast(AsyncSession, session), username="MyUser", is_admin=is_admin)

    assert user is locked
    assert user.is_admin is is_admin
    calls.lock_user_by_username.assert_awaited_once_with(session, "MyUser")
    session.commit.assert_awaited_once()


async def test_set_admin_unknown(session: MagicMock, calls: Calls) -> None:
    calls.lock_user_by_username.return_value = None

    with pytest.raises(UserNotFound) as raised:
        await set_admin(cast(AsyncSession, session), username="nobody", is_admin=True)

    assert raised.value.username == "nobody"
    session.commit.assert_not_awaited()
