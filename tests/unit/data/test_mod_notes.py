from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import CursorResult, Result
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe import db
from endless_moe.data import mod_notes
from endless_moe.data.mod_notes import (
    ModNoteNotFound,
    ModNoteSummaryRow,
    create_mod_note,
    delete_mod_note,
    list_mod_notes,
    lock_mod_note,
    purge_deleted_mod_notes,
    summarize_mod_notes,
)
from endless_moe.errors import NotFound
from endless_moe.models import ModNote
from endless_moe.models.mod_note import ModNoteType


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return " ".join(str(statement.compile(dialect=dialect)).split())


def _params(statement: Any) -> dict[str, Any]:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    params: dict[str, Any] = statement.compile(dialect=dialect).params
    return params


@pytest.fixture
def insert_with_slug(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = create_autospec(
        db.insert_with_slug, return_value=ModNote(id=4, slug="abc123")
    )
    monkeypatch.setattr(mod_notes, "insert_with_slug", mock)
    return mock


def test_not_found_is_not_found() -> None:
    error = ModNoteNotFound("abc123")

    assert isinstance(error, NotFound)
    assert error.slug == "abc123"


async def test_create_inserts_with_slug(session: MagicMock, insert_with_slug: MagicMock) -> None:
    note = await create_mod_note(
        cast(AsyncSession, session),
        user_id=7,
        author_id=3,
        note_type=ModNoteType.SPAM_WARNING,
        text="links everywhere",
        post_id=11,
        comment_id=12,
    )

    assert note is insert_with_slug.return_value
    insert_with_slug.assert_awaited_once_with(
        session,
        ModNote,
        user_id=7,
        author_id=3,
        type=ModNoteType.SPAM_WARNING,
        text="links everywhere",
        post_id=11,
        comment_id=12,
    )
    session.commit.assert_not_awaited()


async def test_list_mod_notes(session: MagicMock) -> None:
    rows = [ModNote(id=2), ModNote(id=1)]
    session.scalars.return_value = rows

    assert await list_mod_notes(cast(AsyncSession, session), 7) == rows

    assert session.scalars.await_args is not None
    statement = session.scalars.await_args.args[0]
    sql = _sql(statement)
    assert "WHERE mod_notes.user_id = " in sql
    # the author always exists; the item may not
    assert "JOIN users AS users_1 ON users_1.id = mod_notes.author_id" in sql
    assert "LEFT OUTER JOIN users" not in sql
    assert "LEFT OUTER JOIN (posts AS posts_1 JOIN groups AS groups_1" in sql
    assert "LEFT OUTER JOIN comments AS comments_1 ON comments_1.id = mod_notes.comment_id" in sql
    assert sql.endswith("ORDER BY mod_notes.created_at DESC, mod_notes.id DESC")
    assert 7 in _params(statement).values()


async def test_lock_mod_note(session: MagicMock) -> None:
    found = ModNote(id=4, slug="abc123")
    session.scalar.return_value = found

    assert await lock_mod_note(cast(AsyncSession, session), user_id=7, slug="ABC123") is found

    assert session.scalar.await_args is not None
    statement = session.scalar.await_args.args[0]
    sql = _sql(statement)
    assert (
        "WHERE mod_notes.user_id = %(user_id_1)s::BIGINT AND mod_notes.slug = %(slug_1)s::VARCHAR"
        in sql
    )
    assert _params(statement)["user_id_1"] == 7
    assert _params(statement)["slug_1"] == "abc123"
    assert "JOIN" not in sql
    assert sql.endswith("FOR UPDATE")
    # loads no users, so a reload can't replace the current user without its grants
    assert "populate_existing" not in statement.get_execution_options()


@pytest.mark.parametrize("slug", ["", "ab\x00c", "o0"])
async def test_lock_mod_note_not_slug(session: MagicMock, slug: str) -> None:
    assert await lock_mod_note(cast(AsyncSession, session), user_id=7, slug=slug) is None
    session.scalar.assert_not_awaited()


async def test_delete_mod_note(session: MagicMock) -> None:
    note = ModNote(id=4)

    await delete_mod_note(cast(AsyncSession, session), note)

    session.delete.assert_awaited_once_with(note)
    session.commit.assert_not_awaited()


async def test_summarize_mod_notes(session: MagicMock) -> None:
    at = datetime(2026, 11, 20, tzinfo=UTC)
    result = create_autospec(Result, instance=True)
    result.all.return_value = [(7, 3, "spam_warning", "links", at), (9, 1, "general", None, at)]
    session.execute.return_value = result

    summaries = await summarize_mod_notes(cast(AsyncSession, session), {9, 7})

    assert summaries == {
        7: ModNoteSummaryRow(3, "spam_warning", "links", at),
        9: ModNoteSummaryRow(1, "general", None, at),
    }
    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    sql = _sql(statement)
    assert sql.startswith(
        "SELECT DISTINCT ON (mod_notes.user_id) mod_notes.user_id, "
        "count(*) OVER (PARTITION BY mod_notes.user_id) AS anon_1, "
        "mod_notes.type, mod_notes.text, mod_notes.created_at FROM mod_notes"
    )
    assert "WHERE mod_notes.user_id IN (__[POSTCOMPILE_user_id_1])" in sql
    assert sql.endswith("ORDER BY mod_notes.user_id, mod_notes.created_at DESC, mod_notes.id DESC")
    assert _params(statement)["user_id_1"] == [7, 9]


async def test_summarize_mod_notes_empty(session: MagicMock) -> None:
    assert await summarize_mod_notes(cast(AsyncSession, session), set()) == {}
    session.execute.assert_not_awaited()


async def test_purge_notes_of_deleted_users(session: MagicMock) -> None:
    result = create_autospec(CursorResult, instance=True)
    result.rowcount = 3
    session.execute.return_value = result
    before = datetime(2026, 10, 21, tzinfo=UTC)

    assert await purge_deleted_mod_notes(cast(AsyncSession, session), before=before) == 3

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    sql = _sql(statement)
    # the subject's deletion, not the writer's
    assert sql == (
        "DELETE FROM mod_notes WHERE mod_notes.user_id IN "
        "(SELECT users.id FROM users "
        "WHERE users.deleted_at < %(deleted_at_1)s::TIMESTAMP WITH TIME ZONE)"
    )
    assert _params(statement)["deleted_at_1"] == before
    session.commit.assert_not_awaited()
