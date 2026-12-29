from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, call

import pytest
from sqlalchemy.dialects import postgresql

from endless_moe.data.users import UsernameTaken, UserNotFound
from endless_moe.lib.usernames import username_hash
from endless_moe.models.audit_event import AuditAction
from endless_moe.services import admins as admins_module
from endless_moe.services.admins import (
    AdminInvalid,
    ReservationInvalid,
    create_admin,
    reserve_username,
    set_admin,
)
from tests.unit.builders import make_user
from tests.unit.mocks import patch_calls

PASSWORD = "mai waifu"
USERNAME_INVALID = (
    "Usernames must be 3-25 characters of letters, digits, hyphens, and underscores, "
    "starting and ending with a letter or digit."
)
PASSWORD_INVALID = "Passwords must be at least 8 characters."


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        admins_module,
        "hash_secret",
        "create_user",
        "subscribe_to_all_groups",
        "get_user_by_username",
        "lock_user_by_username",
        "record_audit_event",
    )
    calls.hash_secret.return_value = "hashed"
    calls.create_user.return_value = make_user(id=7, username="MyUser")
    calls.subscribe_to_all_groups.return_value = None
    calls.get_user_by_username.return_value = None
    calls.lock_user_by_username.return_value = make_user(id=7, username="MyUser")
    calls.record_audit_event.return_value = None
    return calls


async def test_create_admin(session: MagicMock, calls: SimpleNamespace) -> None:
    order = MagicMock()
    order.attach_mock(calls.subscribe_to_all_groups, "subscribe")
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    user = await create_admin(session, username="MyUser", password=PASSWORD)

    assert user is calls.create_user.return_value
    assert user.is_admin is True
    calls.hash_secret.assert_awaited_once_with(PASSWORD)
    calls.create_user.assert_awaited_once_with(session, username="MyUser", password_hash="hashed")
    assert order.mock_calls == [
        call.subscribe(session, user_id=7, at=ANY),
        call.record(session, action=AuditAction.ADMIN_CREATED, origin=None, target_user_id=7),
        call.commit(),
    ]
    assert calls.subscribe_to_all_groups.await_args is not None
    assert calls.subscribe_to_all_groups.await_args.kwargs["at"].tzinfo is not None


async def test_create_admin_strips_username_normalizes_password(
    session: MagicMock, calls: SimpleNamespace
) -> None:
    await create_admin(
        session,
        username="\u3000 MyUser\u00a0",
        password=" cafe\u0301 \uff50\uff41\uff53\uff53 ",
    )

    assert calls.create_user.await_args is not None
    assert calls.create_user.await_args.kwargs["username"] == "MyUser"
    calls.hash_secret.assert_awaited_once_with(" caf\u00e9 pass ")


@pytest.mark.parametrize(
    ("username", "password", "message"),
    [
        ("a", PASSWORD, USERNAME_INVALID),
        ("MyUser", "short", PASSWORD_INVALID),
        ("a", "short", f"{USERNAME_INVALID} {PASSWORD_INVALID}"),
    ],
    ids=["username", "password", "both"],
)
async def test_create_admin_invalid(
    session: MagicMock, calls: SimpleNamespace, username: str, password: str, message: str
) -> None:
    with pytest.raises(AdminInvalid) as raised:
        await create_admin(session, username=username, password=password)

    assert str(raised.value) == message
    calls.hash_secret.assert_not_awaited()
    calls.create_user.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_create_admin_taken(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.create_user.side_effect = UsernameTaken("MyUser")

    with pytest.raises(AdminInvalid, match=r"^The username MyUser is already taken\.$"):
        await create_admin(session, username="MyUser", password=PASSWORD)

    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("is_admin", [True, False])
async def test_set_admin(session: MagicMock, calls: SimpleNamespace, is_admin: bool) -> None:
    locked = make_user(id=7, username="MyUser", is_admin=not is_admin)
    calls.lock_user_by_username.return_value = locked
    order = MagicMock()
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    user = await set_admin(session, username="MyUser", is_admin=is_admin)

    assert user is locked
    assert user.is_admin is is_admin
    calls.lock_user_by_username.assert_awaited_once_with(session, "MyUser")
    assert order.mock_calls == [
        call.record(
            session,
            action=AuditAction.ADMIN_SET,
            origin=None,
            target_user_id=7,
            details={"is_admin": is_admin},
        ),
        call.commit(),
    ]


async def test_set_admin_unknown(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.lock_user_by_username.return_value = None

    with pytest.raises(UserNotFound) as raised:
        await set_admin(session, username="nobody", is_admin=True)

    assert raised.value.username == "nobody"
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_reserve_username(session: MagicMock, calls: SimpleNamespace) -> None:
    session.scalar.return_value = username_hash("endless_moe")
    order = MagicMock()
    order.attach_mock(calls.record_audit_event, "record")
    order.attach_mock(session.commit, "commit")

    await reserve_username(session, username=" Endless_Moe ")

    calls.get_user_by_username.assert_awaited_once_with(session, "Endless_Moe")
    assert session.scalar.await_args is not None
    statement = session.scalar.await_args.args[0]
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    compiled = statement.compile(dialect=dialect)
    assert "INSERT INTO reserved_usernames" in str(compiled)
    assert "ON CONFLICT DO NOTHING RETURNING reserved_usernames.name_hash" in str(compiled)
    assert compiled.params == {"name_hash": username_hash("endless_moe"), "reason": "reserved"}
    # the event leaves out the name and its hash
    assert order.mock_calls == [
        call.record(session, action=AuditAction.USERNAME_RESERVED, origin=None),
        call.commit(),
    ]


async def test_reserve_username_again(session: MagicMock, calls: SimpleNamespace) -> None:
    # `scalar` returns None when ON CONFLICT DO NOTHING skips the insert
    session.scalar.return_value = None

    await reserve_username(session, username="Endless_Moe")

    calls.record_audit_event.assert_not_called()
    session.commit.assert_awaited_once()


async def test_reserve_username_invalid(session: MagicMock, calls: SimpleNamespace) -> None:
    with pytest.raises(ReservationInvalid, match="Usernames must be"):
        await reserve_username(session, username="a")

    session.scalar.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()


async def test_reserve_username_held_by_user(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.get_user_by_username.return_value = make_user(id=7, username="MyUser")

    with pytest.raises(ReservationInvalid) as raised:
        await reserve_username(session, username="myuser")

    assert str(raised.value) == "The username myuser belongs to an existing user."
    session.scalar.assert_not_awaited()
    calls.record_audit_event.assert_not_called()
    session.commit.assert_not_awaited()
