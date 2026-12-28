from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.engine import CursorResult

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
from tests.unit.data.statements import executed, params, sql
from tests.unit.mocks import patch_calls


@pytest.fixture
def insert_with_slug(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = patch_calls(monkeypatch, post_log, "insert_with_slug").insert_with_slug
    mock.return_value = PostLogEntry(id=4, slug="abc123")
    return mock


def test_not_found_is_not_found() -> None:
    error = PostLogEntryNotFound("abc123")

    assert isinstance(error, NotFound)
    assert error.slug == "abc123"


async def test_record_inserts_with_slug(session: MagicMock, insert_with_slug: MagicMock) -> None:
    entry = await record_post_log_entry(
        session,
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
        session,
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
        session, action=PostLogAction.POST_TAGS_EDITED, actor_id=7, post_id=3
    )

    assert insert_with_slug.await_args is not None
    assert insert_with_slug.await_args.kwargs["details"] == {}
    assert insert_with_slug.await_args.kwargs["comment_id"] is None


async def test_list_post_log_orders(session: MagicMock) -> None:
    rows = [PostLogEntry(id=2), PostLogEntry(id=1)]
    session.scalars.return_value = rows

    assert await list_post_log(session, 3) == rows

    statement = session.scalars.await_args.args[0]
    compiled = sql(statement)
    assert "WHERE post_log_entries.post_id = " in compiled
    assert "JOIN users" in compiled
    # the comment, for comment entries; other entries have none
    assert "LEFT OUTER JOIN comments" in compiled
    assert "LEFT OUTER JOIN users" not in compiled
    assert compiled.endswith("ORDER BY post_log_entries.created_at DESC, post_log_entries.id DESC")
    assert 3 in params(statement).values()


async def test_lock_post_log_entry(session: MagicMock) -> None:
    found = PostLogEntry(id=4, slug="abc123")
    session.scalar.return_value = found

    assert await lock_post_log_entry(session, "ABC123") is found

    statement = session.scalar.await_args.args[0]
    compiled = sql(statement)
    assert "WHERE post_log_entries.slug = " in compiled
    assert "abc123" in params(statement).values()
    assert "JOIN posts" in compiled
    assert "JOIN groups" in compiled
    assert "JOIN users" in compiled
    assert "LEFT OUTER" not in compiled
    assert compiled.endswith("FOR UPDATE OF post_log_entries")
    assert statement.get_execution_options()["populate_existing"] is True


@pytest.mark.parametrize("slug", ["", "ab\x00c", "o0"])
async def test_lock_post_log_entry_not_slug(session: MagicMock, slug: str) -> None:
    assert await lock_post_log_entry(session, slug) is None
    session.scalar.assert_not_awaited()


async def test_blank_purged_post_log(session: MagicMock) -> None:
    session.execute.return_value = create_autospec(CursorResult, instance=True, rowcount=3)

    assert await blank_purged_post_log(session) == 3

    statement = executed(session)
    compiled = sql(statement)
    assert compiled.startswith("UPDATE post_log_entries SET ")
    assert (
        "WHERE post_log_entries.post_id IN (SELECT posts.id FROM posts WHERE posts.title IS NULL)"
        in compiled
    )
    # rows already blank aren't rewritten or counted
    assert "AND post_log_entries.details != %(details_1)s::JSONB" in compiled
    assert "reason" not in compiled
    bound = params(statement)
    assert bound["details_1"] == {}
    assert bound["details"] == {}
    session.commit.assert_not_awaited()
