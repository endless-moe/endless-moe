from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import MagicMock

from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.bans import banned_user_ids, create_ban, list_bans, lock_open_ban
from endless_moe.models import Ban

_NOW = datetime(2026, 11, 24, 12, tzinfo=UTC)


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return " ".join(str(statement.compile(dialect=dialect)).split())


def _params(statement: Any) -> dict[str, Any]:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    params: dict[str, Any] = statement.compile(dialect=dialect).params
    return params


async def test_create_ban(session: MagicMock) -> None:
    ban = await create_ban(
        cast(AsyncSession, session),
        user_id=7,
        banned_by_id=3,
        expires_at=_NOW,
        reason="spam",
        message="no spam",
        post_id=11,
        comment_id=12,
    )

    session.add.assert_called_once_with(ban)
    session.flush.assert_awaited_once_with()
    session.commit.assert_not_awaited()
    assert isinstance(ban, Ban)
    assert (
        ban.user_id,
        ban.banned_by_id,
        ban.expires_at,
        ban.reason,
        ban.message,
        ban.post_id,
        ban.comment_id,
        ban.lifted_at,
        ban.lifted_by_id,
    ) == (7, 3, _NOW, "spam", "no spam", 11, 12, None, None)


async def test_lock_open_ban(session: MagicMock) -> None:
    found = Ban(id=4)
    session.scalar.return_value = found

    assert await lock_open_ban(cast(AsyncSession, session), 7) is found

    assert session.scalar.await_args is not None
    statement = session.scalar.await_args.args[0]
    sql = _sql(statement)
    # expired rows too: the next ban lifts them
    assert sql.endswith(
        "WHERE bans.user_id = %(user_id_1)s::BIGINT AND bans.lifted_at IS NULL FOR UPDATE"
    )
    assert "expires_at >" not in sql
    assert "JOIN" not in sql
    assert _params(statement)["user_id_1"] == 7
    # loads no users, so a reload can't replace the current user without its grants
    assert "populate_existing" not in statement.get_execution_options()


async def test_list_bans(session: MagicMock) -> None:
    rows = [Ban(id=2), Ban(id=1)]
    session.scalars.return_value = rows

    assert await list_bans(cast(AsyncSession, session), 7) == rows

    assert session.scalars.await_args is not None
    statement = session.scalars.await_args.args[0]
    sql = _sql(statement)
    assert "WHERE bans.user_id = " in sql
    # the banner always exists; the lifter and the item may not
    assert "JOIN users AS users_1 ON users_1.id = bans.banned_by_id" in sql
    assert "LEFT OUTER JOIN users AS users_2 ON users_2.id = bans.lifted_by_id" in sql
    assert "LEFT OUTER JOIN (posts AS posts_1 JOIN groups AS groups_1" in sql
    assert "LEFT OUTER JOIN comments AS comments_1 ON comments_1.id = bans.comment_id" in sql
    assert sql.endswith("ORDER BY bans.created_at DESC, bans.id DESC")
    assert 7 in _params(statement).values()


async def test_banned_user_ids(session: MagicMock) -> None:
    session.scalars.return_value = [7]

    assert await banned_user_ids(cast(AsyncSession, session), {9, 7}, now=_NOW) == {7}

    assert session.scalars.await_args is not None
    statement = session.scalars.await_args.args[0]
    sql = _sql(statement)
    assert sql == (
        "SELECT bans.user_id FROM bans WHERE bans.user_id IN (__[POSTCOMPILE_user_id_1]) "
        "AND bans.lifted_at IS NULL AND (bans.expires_at IS NULL "
        "OR bans.expires_at > %(expires_at_1)s::TIMESTAMP WITH TIME ZONE)"
    )
    assert _params(statement)["user_id_1"] == [7, 9]
    assert _params(statement)["expires_at_1"] == _NOW


async def test_banned_user_ids_empty(session: MagicMock) -> None:
    assert await banned_user_ids(cast(AsyncSession, session), set(), now=_NOW) == set()
    session.scalars.assert_not_awaited()
