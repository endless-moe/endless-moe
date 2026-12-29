from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.engine import CursorResult, Result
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
from endless_moe.models import InviteCode, User
from tests.unit.builders import make_user
from tests.unit.data.statements import executed, params, result_rows, sql
from tests.unit.mocks import patch_calls

EXPIRY = timedelta(days=10)
LIVE_SQL = "invite_codes.used_by_id IS NULL AND invite_codes.created_at > now() - %(now_1)s"


def _insert_results(*rows: InviteCode | None) -> list[MagicMock]:
    results = []
    for row in rows:
        result: MagicMock = create_autospec(Result, instance=True)
        result.scalar_one_or_none.return_value = row
        results.append(result)
    return results


@pytest.fixture
def user() -> User:
    return make_user(id=7, username="MyUser")


@pytest.fixture
def codes(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = patch_calls(monkeypatch, invites, "generate_invite_code").generate_invite_code
    mock.side_effect = ["ABCDEFGHJKMNPQR", "BCDEFGHJKMNPQRS", "CDEFGHJKMNPQRST"]
    return mock


async def test_create_invite_code_inserts_generated_code(
    session: MagicMock, codes: MagicMock
) -> None:
    invite = InviteCode(code="ABCDEFGHJKMNPQR")
    session.execute.side_effect = _insert_results(invite)

    assert await create_invite_code(session, user_id=7) is invite

    statement = executed(session)
    compiled = sql(statement)
    assert "ON CONFLICT (code) DO NOTHING" in compiled
    assert "RETURNING" in compiled
    bound = params(statement)
    assert bound["code"] == "ABCDEFGHJKMNPQR"
    assert bound["user_id"] == 7


async def test_create_invite_code_retries_on_collision(
    session: MagicMock, codes: MagicMock
) -> None:
    invite = InviteCode(code="BCDEFGHJKMNPQRS")
    session.execute.side_effect = _insert_results(None, invite)

    assert await create_invite_code(session, user_id=7) is invite

    assert codes.call_count == 2
    assert params(executed(session))["code"] == "BCDEFGHJKMNPQRS"


async def test_create_invite_code_gives_up(session: MagicMock, codes: MagicMock) -> None:
    session.execute.side_effect = _insert_results(*[None] * MAX_INVITE_CODE_ATTEMPTS)

    with pytest.raises(RuntimeError, match="no free invite code"):
        await create_invite_code(session, user_id=7)

    assert session.execute.await_count == MAX_INVITE_CODE_ATTEMPTS


@pytest.mark.parametrize(("found_id", "live"), [(1, True), (None, False)])
async def test_invite_code_is_live(session: MagicMock, found_id: int | None, live: bool) -> None:
    session.scalar.return_value = found_id

    assert await invite_code_is_live(session, code="ABCDEFGHJKMNPQR", expiry=EXPIRY) is live

    statement = session.scalar.await_args.args[0]
    compiled = sql(statement)
    assert "invite_codes.code = %(code_1)s::VARCHAR" in compiled
    assert LIVE_SQL in compiled
    assert "FOR UPDATE" not in compiled
    assert params(statement)["code_1"] == "ABCDEFGHJKMNPQR"


async def test_list_live(session: MagicMock) -> None:
    rows = [InviteCode(code="ABCDEFGHJKMNPQR")]
    session.scalars.return_value = rows

    found = await list_live_invite_codes(session, user_id=7, expiry=EXPIRY)

    assert found == rows
    statement = session.scalars.await_args.args[0]
    compiled = sql(statement)
    assert "invite_codes.user_id = %(user_id_1)s::BIGINT" in compiled
    assert LIVE_SQL in compiled
    assert compiled.endswith("ORDER BY invite_codes.created_at DESC, invite_codes.id DESC")
    bound = params(statement)
    assert bound["user_id_1"] == 7
    assert bound["now_1"] == EXPIRY


async def test_count_live(session: MagicMock) -> None:
    session.scalar.return_value = 3

    count = await count_live_invite_codes(session, user_id=7, expiry=EXPIRY)

    assert count == 3
    statement = session.scalar.await_args.args[0]
    compiled = sql(statement)
    assert compiled.startswith("SELECT count(*) AS count_1 FROM invite_codes WHERE ")
    assert "invite_codes.user_id = %(user_id_1)s::BIGINT" in compiled
    assert LIVE_SQL in compiled
    bound = params(statement)
    assert bound["user_id_1"] == 7
    assert bound["now_1"] == EXPIRY


@pytest.mark.parametrize(("rowcount", "revoked"), [(1, True), (0, False)])
async def test_revoke_scoped_to_owner_and_unused(
    session: MagicMock, rowcount: int, revoked: bool
) -> None:
    session.execute.return_value = create_autospec(CursorResult, instance=True, rowcount=rowcount)

    assert await revoke_invite_code(session, user_id=7, code="ABCDEFGHJKMNPQR") is revoked

    statement = executed(session)
    assert sql(statement) == (
        "DELETE FROM invite_codes WHERE invite_codes.code = %(code_1)s::VARCHAR "
        "AND invite_codes.user_id = %(user_id_1)s::BIGINT AND invite_codes.used_by_id IS NULL"
    )
    assert params(statement) == {"code_1": "ABCDEFGHJKMNPQR", "user_id_1": 7}


async def test_delete_unused_invite_codes(session: MagicMock, user: User) -> None:
    await delete_unused_invite_codes(session, user=user)

    statement = executed(session)
    assert sql(statement) == (
        "DELETE FROM invite_codes WHERE invite_codes.user_id = %(user_id_1)s::BIGINT "
        "AND invite_codes.used_by_id IS NULL"
    )
    assert params(statement) == {"user_id_1": 7}


async def test_lock_live_invite_code_for_update(session: MagicMock) -> None:
    invite = InviteCode(code="ABCDEFGHJKMNPQR")
    session.scalar.return_value = invite

    found = await lock_live_invite_code(session, code="ABCDEFGHJKMNPQR", expiry=EXPIRY)

    assert found is invite
    statement = session.scalar.await_args.args[0]
    compiled = sql(statement)
    assert "invite_codes.code = %(code_1)s::VARCHAR" in compiled
    assert LIVE_SQL in compiled
    assert compiled.endswith("FOR UPDATE")
    assert params(statement)["code_1"] == "ABCDEFGHJKMNPQR"


def test_mark_used(user: User) -> None:
    invite = InviteCode(code="ABCDEFGHJKMNPQR")

    mark_invite_code_used(invite, user=user)

    assert invite.used_by_id == 7
    assert isinstance(invite.used_at, functions.now)


async def test_get_inviter(session: MagicMock) -> None:
    inviter = make_user(id=3, username="Inviter")
    session.scalar.return_value = inviter

    assert await get_inviter(session, 7) is inviter

    statement = session.scalar.await_args.args[0]
    assert sql(statement).endswith(
        "FROM users JOIN invite_codes ON invite_codes.user_id = users.id "
        "WHERE invite_codes.used_by_id = %(used_by_id_1)s::BIGINT"
    )
    assert params(statement)["used_by_id_1"] == 7


async def test_get_inviter_none(session: MagicMock) -> None:
    session.scalar.return_value = None

    assert await get_inviter(session, 7) is None

    session.scalar.assert_awaited_once()


async def test_list_invitees(session: MagicMock) -> None:
    newer = (make_user(id=4, username="Newer"), datetime(2026, 11, 5, tzinfo=UTC))
    older = (make_user(id=5, username="Older"), datetime(2026, 10, 1, tzinfo=UTC))
    session.execute.return_value = result_rows(newer, older)

    assert await list_invitees(session, 7) == [newer, older]

    statement = executed(session)
    compiled = sql(statement)
    assert compiled.startswith("SELECT users.")
    # the join leaves out unused codes because their used_by_id is NULL
    assert compiled.endswith(
        ", invite_codes.used_at "
        "FROM users JOIN invite_codes ON invite_codes.used_by_id = users.id "
        "WHERE invite_codes.user_id = %(user_id_1)s::BIGINT "
        "ORDER BY invite_codes.used_at DESC, invite_codes.id DESC"
    )
    assert params(statement)["user_id_1"] == 7


async def test_count_invitees(session: MagicMock) -> None:
    session.scalar.return_value = 2

    assert await count_invitees(session, 7) == 2

    statement = session.scalar.await_args.args[0]
    assert sql(statement) == (
        "SELECT count(*) AS count_1 FROM invite_codes "
        "WHERE invite_codes.user_id = %(user_id_1)s::BIGINT "
        "AND invite_codes.used_by_id IS NOT NULL"
    )
    assert params(statement)["user_id_1"] == 7
