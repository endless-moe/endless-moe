from typing import Any, cast
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe import db
from endless_moe.data import post_log
from endless_moe.data.post_log import (
    PostLogEntryNotFound,
    blank_purged_post_log,
    list_post_log,
    lock_post_log_entry,
    record_post_log_entry,
)
from endless_moe.errors import NotFound
from endless_moe.models import PostLogEntry
from endless_moe.models.post_log import PostLogAction


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(statement.compile(dialect=dialect))


def _params(statement: Any) -> dict[str, Any]:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    params: dict[str, Any] = statement.compile(dialect=dialect).params
    return params


def _loads_author_grants(statement: Any) -> bool:
    # selectinload runs its own query after the main one, so it shows only in the loader options;
    # the open ban loads beside the grants
    return all(
        any(
            f"User.{attribute}" in str(context.path) and context.strategy == (("lazy", "selectin"),)
            for option in statement._with_options
            for context in option.context
        )
        for attribute in ("grant_rows", "open_ban")
    )


@pytest.fixture
def insert_with_slug(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = create_autospec(
        db.insert_with_slug, return_value=PostLogEntry(id=4, slug="abc123")
    )
    monkeypatch.setattr(post_log, "insert_with_slug", mock)
    return mock


def test_not_found_is_not_found() -> None:
    error = PostLogEntryNotFound("abc123")

    assert isinstance(error, NotFound)
    assert error.slug == "abc123"


async def test_record_inserts_with_slug(session: MagicMock, insert_with_slug: MagicMock) -> None:
    entry = await record_post_log_entry(
        cast(AsyncSession, session),
        action=PostLogAction.POST_TITLE_EDITED,
        actor_id=7,
        post_id=3,
        details={"old": "a", "new": "b"},
    )

    assert entry is insert_with_slug.return_value
    insert_with_slug.assert_awaited_once_with(
        session,
        PostLogEntry,
        action=PostLogAction.POST_TITLE_EDITED,
        actor_id=7,
        post_id=3,
        comment_id=None,
        details={"old": "a", "new": "b"},
    )
    session.commit.assert_not_awaited()


async def test_record_comment_entry(session: MagicMock, insert_with_slug: MagicMock) -> None:
    await record_post_log_entry(
        cast(AsyncSession, session),
        action=PostLogAction.COMMENT_DISTINGUISHED,
        actor_id=7,
        post_id=3,
        comment_id=11,
        details={"as": "moderator"},
    )

    assert insert_with_slug.await_args is not None
    assert insert_with_slug.await_args.kwargs["comment_id"] == 11


async def test_record_defaults(session: MagicMock, insert_with_slug: MagicMock) -> None:
    await record_post_log_entry(
        cast(AsyncSession, session), action=PostLogAction.POST_TAGS_EDITED, actor_id=7, post_id=3
    )

    assert insert_with_slug.await_args is not None
    assert insert_with_slug.await_args.kwargs["details"] == {}
    assert insert_with_slug.await_args.kwargs["comment_id"] is None


async def test_list_post_log_orders(session: MagicMock) -> None:
    rows = [PostLogEntry(id=2), PostLogEntry(id=1)]
    session.scalars.return_value = rows

    assert await list_post_log(cast(AsyncSession, session), 3) == rows

    assert session.scalars.await_args is not None
    statement = session.scalars.await_args.args[0]
    sql = _sql(statement)
    assert "WHERE post_log_entries.post_id = " in sql
    assert "JOIN users" in sql
    # the comment, for comment entries; other entries have none
    assert "LEFT OUTER JOIN comments" in sql
    assert "LEFT OUTER JOIN users" not in sql
    assert sql.endswith("ORDER BY post_log_entries.created_at DESC, post_log_entries.id DESC")
    assert 3 in _params(statement).values()


async def test_lock_post_log_entry(session: MagicMock) -> None:
    found = PostLogEntry(id=4, slug="abc123")
    session.scalar.return_value = found

    assert await lock_post_log_entry(cast(AsyncSession, session), "ABC123") is found

    assert session.scalar.await_args is not None
    statement = session.scalar.await_args.args[0]
    sql = _sql(statement)
    assert "WHERE post_log_entries.slug = " in sql
    assert "abc123" in _params(statement).values()
    assert "JOIN posts" in sql
    assert "JOIN groups" in sql
    assert "JOIN users" in sql
    assert "LEFT OUTER" not in sql
    assert sql.endswith("FOR UPDATE OF post_log_entries")
    assert statement.get_execution_options()["populate_existing"] is True
    assert not _loads_author_grants(statement)


@pytest.mark.parametrize("slug", ["", "ab\x00c", "o0"])
async def test_lock_post_log_entry_not_slug(session: MagicMock, slug: str) -> None:
    assert await lock_post_log_entry(cast(AsyncSession, session), slug) is None
    session.scalar.assert_not_awaited()


async def test_blank_purged_post_log(session: MagicMock) -> None:
    result = create_autospec(CursorResult, instance=True)
    result.rowcount = 3
    session.execute.return_value = result

    assert await blank_purged_post_log(cast(AsyncSession, session)) == 3

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    sql = " ".join(_sql(statement).split())
    assert sql.startswith("UPDATE post_log_entries SET ")
    assert (
        "WHERE post_log_entries.post_id IN (SELECT posts.id FROM posts WHERE posts.title IS NULL)"
        in sql
    )
    # rows already blank aren't rewritten or counted
    assert "AND post_log_entries.details != %(details_1)s::JSONB" in sql
    assert "reason" not in sql
    params = _params(statement)
    assert params["details_1"] == {}
    assert params["details"] == {}
    session.commit.assert_not_awaited()
