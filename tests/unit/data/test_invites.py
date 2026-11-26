from datetime import UTC, datetime, timedelta
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import CursorResult, Result
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import functions

from endless_moe.data import invites
from endless_moe.data.invites import (
    MAX_INVITE_CODE_ATTEMPTS,
    count_invitees,
    count_live_invite_codes,
    create_invite_code,
    delete_unused_invite_codes,
    get_inviter,
    invite_code_is_live,
    list_invitees,
    list_live_invite_codes,
    lock_live_invite_code,
    mark_invite_code_used,
    revoke_invite_code,
)
from endless_moe.lib.invite_codes import generate_invite_code
from endless_moe.models import InviteCode, User

EXPIRY = timedelta(days=10)
LIVE_SQL = "invite_codes.used_by_id IS NULL AND invite_codes.created_at > now() - %(now_1)s"


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(statement.compile(dialect=dialect))


def _params(statement: Any) -> dict[str, Any]:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    params: dict[str, Any] = statement.compile(dialect=dialect).params
    return params


def _statement(method: MagicMock) -> Any:
    assert method.await_args is not None
    return method.await_args.args[0]


def _insert_results(*rows: InviteCode | None) -> list[MagicMock]:
    results = []
    for row in rows:
        result: MagicMock = create_autospec(Result, instance=True)
        result.scalar_one_or_none.return_value = row
        results.append(result)
    return results


@pytest.fixture
def user() -> User:
    return User(id=7, username="MyUser")


@pytest.fixture
def codes(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = create_autospec(generate_invite_code)
    mock.side_effect = ["ABCDEFGHJKMNPQR", "BCDEFGHJKMNPQRS", "CDEFGHJKMNPQRST"]
    monkeypatch.setattr(invites, "generate_invite_code", mock)
    return mock


async def test_create_invite_code_inserts_generated_code(
    session: MagicMock, user: User, codes: MagicMock
) -> None:
    invite = InviteCode(code="ABCDEFGHJKMNPQR")
    session.execute.side_effect = _insert_results(invite)

    assert await create_invite_code(cast(AsyncSession, session), user=user) is invite

    statement = _statement(session.execute)
    sql = _sql(statement)
    assert "ON CONFLICT (code) DO NOTHING" in sql
    assert "RETURNING" in sql
    params = _params(statement)
    assert params["code"] == "ABCDEFGHJKMNPQR"
    assert params["user_id"] == 7


async def test_create_invite_code_retries_on_collision(
    session: MagicMock, user: User, codes: MagicMock
) -> None:
    invite = InviteCode(code="BCDEFGHJKMNPQRS")
    session.execute.side_effect = _insert_results(None, invite)

    assert await create_invite_code(cast(AsyncSession, session), user=user) is invite

    assert codes.call_count == 2
    assert _params(_statement(session.execute))["code"] == "BCDEFGHJKMNPQRS"


async def test_create_invite_code_gives_up(
    session: MagicMock, user: User, codes: MagicMock
) -> None:
    session.execute.side_effect = _insert_results(*[None] * MAX_INVITE_CODE_ATTEMPTS)

    with pytest.raises(RuntimeError, match="no free invite code"):
        await create_invite_code(cast(AsyncSession, session), user=user)

    assert session.execute.await_count == MAX_INVITE_CODE_ATTEMPTS


async def test_invite_code_is_live(session: MagicMock) -> None:
    session.scalar.return_value = None

    assert not await invite_code_is_live(
        cast(AsyncSession, session), code="ABCDEFGHJKMNPQR", expiry=EXPIRY
    )

    session.scalar.return_value = 1

    assert await invite_code_is_live(
        cast(AsyncSession, session), code="ABCDEFGHJKMNPQR", expiry=EXPIRY
    )


async def test_invite_code_is_live_doesnt_lock(session: MagicMock) -> None:
    await invite_code_is_live(cast(AsyncSession, session), code="ABCDEFGHJKMNPQR", expiry=EXPIRY)

    statement = _statement(session.scalar)
    sql = _sql(statement)
    assert "invite_codes.code = %(code_1)s::VARCHAR" in sql
    assert LIVE_SQL in sql
    assert "FOR UPDATE" not in sql
    assert _params(statement)["code_1"] == "ABCDEFGHJKMNPQR"


async def test_list_live(session: MagicMock, user: User) -> None:
    rows = [InviteCode(code="ABCDEFGHJKMNPQR")]
    session.scalars.return_value = rows

    found = await list_live_invite_codes(cast(AsyncSession, session), user=user, expiry=EXPIRY)

    assert found == rows
    statement = _statement(session.scalars)
    sql = _sql(statement)
    assert "invite_codes.user_id = %(user_id_1)s::BIGINT" in sql
    assert LIVE_SQL in sql
    assert sql.endswith("ORDER BY invite_codes.created_at DESC, invite_codes.id DESC")
    params = _params(statement)
    assert params["user_id_1"] == 7
    assert params["now_1"] == EXPIRY


async def test_count_live(session: MagicMock, user: User) -> None:
    session.scalar.return_value = 3

    count = await count_live_invite_codes(cast(AsyncSession, session), user=user, expiry=EXPIRY)

    assert count == 3
    statement = _statement(session.scalar)
    sql = _sql(statement)
    assert sql.startswith("SELECT count(*) AS count_1 \nFROM invite_codes \nWHERE ")
    assert "invite_codes.user_id = %(user_id_1)s::BIGINT" in sql
    assert LIVE_SQL in sql
    params = _params(statement)
    assert params["user_id_1"] == 7
    assert params["now_1"] == EXPIRY


@pytest.mark.parametrize(("rowcount", "revoked"), [(1, True), (0, False)])
async def test_revoke_scoped_to_owner_and_unused(
    session: MagicMock, user: User, rowcount: int, revoked: bool
) -> None:
    result = create_autospec(CursorResult, instance=True)
    result.rowcount = rowcount
    session.execute.return_value = result

    assert (
        await revoke_invite_code(cast(AsyncSession, session), user=user, code="ABCDEFGHJKMNPQR")
        is revoked
    )

    statement = _statement(session.execute)
    assert _sql(statement) == (
        "DELETE FROM invite_codes WHERE invite_codes.code = %(code_1)s::VARCHAR "
        "AND invite_codes.user_id = %(user_id_1)s::BIGINT AND invite_codes.used_by_id IS NULL"
    )
    assert _params(statement) == {"code_1": "ABCDEFGHJKMNPQR", "user_id_1": 7}


async def test_delete_unused_invite_codes(session: MagicMock, user: User) -> None:
    await delete_unused_invite_codes(cast(AsyncSession, session), user=user)

    statement = _statement(session.execute)
    assert _sql(statement) == (
        "DELETE FROM invite_codes WHERE invite_codes.user_id = %(user_id_1)s::BIGINT "
        "AND invite_codes.used_by_id IS NULL"
    )
    assert _params(statement) == {"user_id_1": 7}


async def test_lock_live_invite_code_for_update(session: MagicMock) -> None:
    invite = InviteCode(code="ABCDEFGHJKMNPQR")
    session.scalar.return_value = invite

    found = await lock_live_invite_code(
        cast(AsyncSession, session), code="ABCDEFGHJKMNPQR", expiry=EXPIRY
    )

    assert found is invite
    statement = _statement(session.scalar)
    sql = _sql(statement)
    assert "invite_codes.code = %(code_1)s::VARCHAR" in sql
    assert LIVE_SQL in sql
    assert sql.endswith("FOR UPDATE")
    assert _params(statement)["code_1"] == "ABCDEFGHJKMNPQR"


def test_mark_used(user: User) -> None:
    invite = InviteCode(code="ABCDEFGHJKMNPQR")

    mark_invite_code_used(invite, user=user)

    assert invite.used_by_id == 7
    assert isinstance(invite.used_at, functions.now)


@pytest.mark.parametrize("inviter", [User(id=3, username="Inviter"), None])
async def test_get_inviter(session: MagicMock, inviter: User | None) -> None:
    session.scalar.return_value = inviter

    assert await get_inviter(cast(AsyncSession, session), 7) is inviter

    statement = _statement(session.scalar)
    assert " ".join(_sql(statement).split()).endswith(
        "FROM users JOIN invite_codes ON invite_codes.user_id = users.id "
        "WHERE invite_codes.used_by_id = %(used_by_id_1)s::BIGINT"
    )
    assert _params(statement)["used_by_id_1"] == 7


async def test_list_invitees(session: MagicMock) -> None:
    newer = (User(id=4, username="Newer"), datetime(2026, 11, 5, tzinfo=UTC))
    older = (User(id=5, username="Older"), datetime(2026, 10, 1, tzinfo=UTC))
    result = create_autospec(Result, instance=True)
    result.all.return_value = [newer, older]
    session.execute.return_value = result

    assert await list_invitees(cast(AsyncSession, session), 7) == [newer, older]

    statement = _statement(session.execute)
    sql = " ".join(_sql(statement).split())
    assert sql.startswith("SELECT users.")
    # the join on used_by_id leaves unused codes out
    assert sql.endswith(
        ", invite_codes.used_at "
        "FROM users JOIN invite_codes ON invite_codes.used_by_id = users.id "
        "WHERE invite_codes.user_id = %(user_id_1)s::BIGINT "
        "ORDER BY invite_codes.used_at DESC, invite_codes.id DESC"
    )
    assert _params(statement)["user_id_1"] == 7


async def test_count_invitees(session: MagicMock) -> None:
    session.scalar.return_value = 2

    assert await count_invitees(cast(AsyncSession, session), 7) == 2

    statement = _statement(session.scalar)
    assert " ".join(_sql(statement).split()) == (
        "SELECT count(*) AS count_1 FROM invite_codes "
        "WHERE invite_codes.user_id = %(user_id_1)s::BIGINT "
        "AND invite_codes.used_by_id IS NOT NULL"
    )
    assert _params(statement)["user_id_1"] == 7
