import re
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Result
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe import db
from endless_moe.data import mod_actions
from endless_moe.data.mod_actions import ModActionNotFound, list_mod_actions, record_mod_action
from endless_moe.errors import NotFound
from endless_moe.models import ModActionEntry
from endless_moe.models.mod_action import ModAction

CREATED = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return " ".join(str(statement.compile(dialect=dialect)).split())


def _params(statement: Any) -> dict[str, Any]:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    params: dict[str, Any] = statement.compile(dialect=dialect).params
    return params


def _cursor_result(row: object | None) -> MagicMock:
    result: MagicMock = create_autospec(Result, instance=True)
    result.one_or_none.return_value = row
    return result


async def _list(
    session: MagicMock,
    *,
    limit: int = 50,
    actions: frozenset[ModAction] | None = None,
    after: str | None = None,
    before: str | None = None,
) -> tuple[list[ModActionEntry], str | None, str | None]:
    return await list_mod_actions(
        cast(AsyncSession, session), limit=limit, actions=actions, after=after, before=before
    )


def _listed(session: MagicMock) -> Any:
    assert session.scalars.await_args is not None
    return session.scalars.await_args.args[0]


@pytest.fixture
def insert_with_slug(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = create_autospec(
        db.insert_with_slug, return_value=ModActionEntry(id=5, slug="def456")
    )
    monkeypatch.setattr(mod_actions, "insert_with_slug", mock)
    return mock


def test_not_found_is_not_found() -> None:
    error = ModActionNotFound("def456")

    assert isinstance(error, NotFound)
    assert error.slug == "def456"


async def test_record_inserts_with_slug(session: MagicMock, insert_with_slug: MagicMock) -> None:
    entry = await record_mod_action(
        cast(AsyncSession, session),
        action=ModAction.POST_TAGS_EDITED,
        actor_id=7,
        post_id=3,
        post_log_entry_id=4,
    )

    assert entry is insert_with_slug.return_value
    insert_with_slug.assert_awaited_once_with(
        session,
        ModActionEntry,
        action=ModAction.POST_TAGS_EDITED,
        actor_id=7,
        post_id=3,
        target_user_id=None,
        comment_id=None,
        post_log_entry_id=4,
        reason=None,
        details={},
    )
    session.commit.assert_not_awaited()


async def test_record_with_details(session: MagicMock, insert_with_slug: MagicMock) -> None:
    await record_mod_action(
        cast(AsyncSession, session),
        action=ModAction.GRANT_ADDED,
        actor_id=1,
        target_user_id=7,
        reason="helps out",
        details={"grant": "all"},
    )

    assert insert_with_slug.await_args is not None
    kwargs = insert_with_slug.await_args.kwargs
    assert (kwargs["target_user_id"], kwargs["reason"], kwargs["details"]) == (
        7,
        "helps out",
        {"grant": "all"},
    )


async def test_list_mod_actions_all(session: MagicMock) -> None:
    rows = [ModActionEntry(slug="a1"), ModActionEntry(slug="a2")]
    session.scalars.return_value = rows

    assert await _list(session, limit=2) == (rows, None, None)

    statement = _listed(session)
    sql = _sql(statement)
    assert sql.endswith(
        "ORDER BY mod_actions.created_at DESC, mod_actions.id DESC LIMIT %(param_1)s::INTEGER"
    )
    assert _params(statement)["param_1"] == 3  # limit + 1
    assert "mod_actions.action IN" not in sql
    session.execute.assert_not_awaited()


async def test_list_mod_actions_loads_relations(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session)

    sql = _sql(_listed(session))
    # the actor is never NULL; the others may be. A post's group and author are inner joins
    # inside the post's outer join.
    assert re.search(r"FROM mod_actions JOIN users AS (\w+) ON \1\.id = mod_actions\.actor_id", sql)
    assert re.search(r"LEFT OUTER JOIN users AS (\w+) ON \1\.id = mod_actions\.target_user_id", sql)
    post_join = re.search(
        r"LEFT OUTER JOIN \(posts AS (\w+) (JOIN [^()]*)\) ON \1\.id = mod_actions\.post_id", sql
    )
    assert post_join is not None
    posts, inner = post_join.groups()
    assert re.search(rf"JOIN users AS (\w+) ON \1\.id = {posts}\.user_id", inner)
    assert re.search(rf"JOIN groups AS (\w+) ON \1\.id = {posts}\.group_id", inner)


async def test_list_mod_actions_loads_post_log_entry(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session)

    assert (
        "LEFT OUTER JOIN post_log_entries AS post_log_entries_1"
        " ON post_log_entries_1.id = mod_actions.post_log_entry_id" in _sql(_listed(session))
    )


async def test_record_with_comment(session: MagicMock, insert_with_slug: MagicMock) -> None:
    await record_mod_action(
        cast(AsyncSession, session),
        action=ModAction.COMMENT_REMOVED,
        actor_id=1,
        post_id=3,
        comment_id=11,
    )

    assert insert_with_slug.await_args is not None
    assert insert_with_slug.await_args.kwargs["comment_id"] == 11


async def test_list_mod_actions_loads_comment(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session)

    assert (
        "LEFT OUTER JOIN comments AS comments_1 ON comments_1.id = mod_actions.comment_id"
        in _sql(_listed(session))
    )


async def test_list_mod_actions_filters_actions(session: MagicMock) -> None:
    session.scalars.return_value = []

    await _list(session, actions=frozenset({ModAction.POST_TITLE_EDITED, ModAction.GRANT_ADDED}))

    statement = _listed(session)
    assert "WHERE mod_actions.action IN (__[POSTCOMPILE_" in _sql(statement)
    assert ["grant_added", "post_title_edited"] in _params(statement).values()


async def test_list_mod_actions_after(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(created_at=CREATED, id=9))
    session.scalars.return_value = []

    await _list(session, actions=frozenset({ModAction.GRANT_ADDED}), after="A2")

    assert session.execute.await_args is not None
    cursor_query = session.execute.await_args.args[0]
    # the cursor row is found whatever the filter
    assert _sql(cursor_query) == (
        "SELECT mod_actions.created_at, mod_actions.id FROM mod_actions"
        " WHERE mod_actions.slug = %(slug_1)s::VARCHAR"
    )
    assert _params(cursor_query) == {"slug_1": "a2"}
    statement = _listed(session)
    assert "AND (mod_actions.created_at, mod_actions.id) < (" in _sql(statement)
    values = _params(statement).values()
    assert CREATED in values
    assert 9 in values


async def test_list_mod_actions_unknown_after(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(None)

    with pytest.raises(ModActionNotFound) as raised:
        await _list(session, after="zzzzzz")

    assert raised.value.slug == "zzzzzz"
    session.scalars.assert_not_awaited()


@pytest.mark.parametrize("after", ["", "a\x002", "gone"])
async def test_list_mod_actions_after_not_a_slug(session: MagicMock, after: str) -> None:
    with pytest.raises(ModActionNotFound):
        await _list(session, after=after)

    session.execute.assert_not_awaited()
    session.scalars.assert_not_awaited()


async def test_list_mod_actions_next_cursor(session: MagicMock) -> None:
    session.scalars.return_value = [
        ModActionEntry(slug="a1"),
        ModActionEntry(slug="a2"),
        ModActionEntry(slug="a3"),
    ]

    rows, next_after, prev_before = await _list(session, limit=2)

    assert [row.slug for row in rows] == ["a1", "a2"]
    assert next_after == "a2"
    assert prev_before is None


async def test_list_mod_actions_after_sets_prev(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(created_at=CREATED, id=9))
    session.scalars.return_value = [ModActionEntry(slug="a1"), ModActionEntry(slug="a2")]

    _, next_after, prev_before = await _list(session, limit=2, after="a0")

    assert next_after is None
    assert prev_before == "a1"


async def test_list_mod_actions_before(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(created_at=CREATED, id=4))
    # oldest first, as the reversed query returns them
    session.scalars.return_value = [
        ModActionEntry(slug="a3"),
        ModActionEntry(slug="a2"),
        ModActionEntry(slug="a1"),
    ]

    rows, next_after, prev_before = await _list(
        session, limit=2, actions=frozenset({ModAction.GRANT_ADDED}), before="A4"
    )

    assert [row.slug for row in rows] == ["a2", "a3"]
    assert next_after == "a3"
    assert prev_before == "a2"
    assert session.execute.await_args is not None
    assert _params(session.execute.await_args.args[0]) == {"slug_1": "a4"}
    statement = _listed(session)
    sql = _sql(statement)
    assert "AND (mod_actions.created_at, mod_actions.id) > (" in sql
    assert sql.endswith(
        "ORDER BY mod_actions.created_at ASC, mod_actions.id ASC LIMIT %(param_3)s::INTEGER"
    )
    params = _params(statement)
    assert (params["param_1"], params["param_2"], params["param_3"]) == (CREATED, 4, 3)


async def test_list_mod_actions_before_reaches_start(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(created_at=CREATED, id=4))
    first_page = [ModActionEntry(slug="a1"), ModActionEntry(slug="a2")]
    session.scalars.side_effect = [[ModActionEntry(slug="a2")], first_page]
    actions = frozenset({ModAction.GRANT_ADDED})

    assert await _list(session, limit=2, actions=actions, before="a4") == (
        first_page,
        None,
        None,
    )

    assert session.scalars.await_count == 2
    statement = _listed(session)
    sql = _sql(statement)
    assert "(mod_actions.created_at, mod_actions.id)" not in sql
    assert "WHERE mod_actions.action IN (__[POSTCOMPILE_" in sql
    assert sql.endswith(
        "ORDER BY mod_actions.created_at DESC, mod_actions.id DESC LIMIT %(param_1)s::INTEGER"
    )
    assert ["grant_added"] in _params(statement).values()


async def test_list_mod_actions_unknown_before(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(None)

    with pytest.raises(ModActionNotFound) as raised:
        await _list(session, before="zzzzzz")

    assert raised.value.slug == "zzzzzz"
    session.scalars.assert_not_awaited()
