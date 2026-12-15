from typing import Any, cast
from unittest.mock import MagicMock

from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.user_preferences import delete_user_preferences, set_user_preferences


def _executed(session: MagicMock) -> Any:
    assert session.execute.await_args is not None
    return session.execute.await_args.args[0]


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(statement.compile(dialect=dialect))


async def test_set_user_preferences_upserts(session: MagicMock) -> None:
    await set_user_preferences(
        cast(AsyncSession, session), user_id=7, theme="dark", collapse_old_comments=False
    )

    statement = _executed(session)
    sql = _sql(statement)
    assert "INSERT INTO user_preferences" in sql
    assert sql.endswith(
        "ON CONFLICT (user_id) DO UPDATE SET"
        " theme = %(param_1)s::VARCHAR, collapse_old_comments = %(param_2)s"
    )
    params = statement.compile(dialect=postgresql.dialect()).params  # type: ignore[no-untyped-call]
    assert params["user_id"] == 7
    assert params["theme"] == "dark"
    assert params["collapse_old_comments"] is False
    assert params["param_1"] == "dark"
    assert params["param_2"] is False
    session.commit.assert_not_awaited()


async def test_delete_user_preferences(session: MagicMock) -> None:
    await delete_user_preferences(cast(AsyncSession, session), user_id=7)

    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    sql = str(_executed(session).compile(dialect=dialect, compile_kwargs={"literal_binds": True}))
    assert sql == "DELETE FROM user_preferences WHERE user_preferences.user_id = 7"
    session.commit.assert_not_awaited()
