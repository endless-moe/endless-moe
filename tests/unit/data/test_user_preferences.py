from unittest.mock import MagicMock

from endless_moe.data.user_preferences import delete_user_preferences, set_user_preferences
from tests.unit.data.statements import executed, params, sql


async def test_set_user_preferences_upserts(session: MagicMock) -> None:
    await set_user_preferences(session, user_id=7, theme="dark", collapse_old_comments=False)

    statement = executed(session)
    compiled = sql(statement)
    assert "INSERT INTO user_preferences" in compiled
    assert compiled.endswith(
        "ON CONFLICT (user_id) DO UPDATE SET"
        " theme = %(param_1)s::VARCHAR, collapse_old_comments = %(param_2)s"
    )
    bound = params(statement)
    assert bound["user_id"] == 7
    assert bound["theme"] == "dark"
    assert bound["collapse_old_comments"] is False
    assert bound["param_1"] == "dark"
    assert bound["param_2"] is False
    session.commit.assert_not_awaited()


async def test_delete_user_preferences(session: MagicMock) -> None:
    await delete_user_preferences(session, user_id=7)

    assert (
        sql(executed(session), literal_binds=True)
        == "DELETE FROM user_preferences WHERE user_preferences.user_id = 7"
    )
    session.commit.assert_not_awaited()
