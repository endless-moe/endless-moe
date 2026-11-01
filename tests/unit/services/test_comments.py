from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe import db
from endless_moe.models import Comment, Post, User
from endless_moe.services import comments
from endless_moe.services.comments import (
    CommentNotFound,
    create_comment,
    delete_user_comments,
    get_comment,
    list_comments,
    purge_deleted_comments,
)


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(statement.compile(dialect=dialect))


def _params(statement: Any) -> dict[str, Any]:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    params: dict[str, Any] = statement.compile(dialect=dialect).params
    return params


def test_comment_not_found_keeps_slug() -> None:
    assert CommentNotFound("k3x9qa").slug == "k3x9qa"


@pytest.mark.parametrize(("parent", "parent_id"), [(Comment(id=11), 11), (None, None)])
async def test_create_comment(
    session: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    parent: Comment | None,
    parent_id: int | None,
) -> None:
    post = Post(id=3, slug="abc12")
    user = User(id=7, username="MyUser")
    inserted = Comment(id=12, slug="k3x9qa")
    insert_with_slug = create_autospec(db.insert_with_slug, return_value=inserted)
    monkeypatch.setattr(comments, "insert_with_slug", insert_with_slug)

    comment = await create_comment(
        cast(AsyncSession, session), post=post, user=user, parent=parent, text="Hi", tags=["a"]
    )

    insert_with_slug.assert_awaited_once_with(
        session, Comment, post_id=3, user_id=7, parent_id=parent_id, text="Hi", tags=["a"]
    )
    assert comment is inserted
    assert comment.post is post
    assert comment.user is user


async def test_get_comment_scopes_to_post(session: MagicMock) -> None:
    found = Comment(slug="k3x9qa")
    session.scalar.return_value = found

    assert await get_comment(cast(AsyncSession, session), Post(id=3), "K3X9QA") is found
    assert session.scalar.await_args is not None
    statement = session.scalar.await_args.args[0]
    sql = _sql(statement)
    assert "comments.post_id = " in sql
    assert "comments.slug = " in sql
    assert _params(statement) == {"post_id_1": 3, "slug_1": "k3x9qa"}


@pytest.mark.parametrize("slug", ["", "no!", "nul\x00"])
async def test_get_comment_not_a_slug(session: MagicMock, slug: str) -> None:
    assert await get_comment(cast(AsyncSession, session), Post(id=3), slug) is None
    session.scalar.assert_not_awaited()


async def test_list_comments_order_and_load(session: MagicMock) -> None:
    rows = [Comment(slug="k3x9qa"), Comment(slug="m4y8rb")]
    session.scalars.return_value = rows

    assert await list_comments(cast(AsyncSession, session), Post(id=3)) == rows
    assert session.scalars.await_args is not None
    statement = session.scalars.await_args.args[0]
    sql = _sql(statement)
    assert "WHERE comments.post_id = " in sql
    assert "ORDER BY comments.created_at, comments.id" in sql
    assert "LEFT OUTER" not in sql
    assert "JOIN users" in sql
    assert 3 in _params(statement).values()


async def test_delete_user_comments(session: MagicMock) -> None:
    at = datetime(2026, 10, 29, 12, 0, tzinfo=UTC)

    await delete_user_comments(
        cast(AsyncSession, session), user=User(id=7, username="MyUser"), at=at
    )

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    sql = _sql(statement)
    assert sql.startswith("UPDATE comments SET ")
    assert "deleted_at=%(deleted_at)s" in sql
    assert "WHERE comments.user_id = " in sql
    assert "AND comments.deleted_at IS NULL" in sql
    params = _params(statement)
    assert params["deleted_at"] == at
    assert 7 in params.values()


async def test_purge_deleted_comments(session: MagicMock) -> None:
    result = create_autospec(CursorResult, instance=True)
    result.rowcount = 2
    session.execute.return_value = result
    before = datetime(2026, 10, 31, tzinfo=UTC)

    assert await purge_deleted_comments(cast(AsyncSession, session), before=before) == 2

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    sql = _sql(statement)
    assert "WHERE comments.deleted_at < %(deleted_at_1)s" in sql
    assert "AND comments.text IS NOT NULL" in sql
    params = _params(statement)
    assert params["deleted_at_1"] == before
    assert params["text"] is None
    assert params["text_html"] is None
    assert params["tags"] == []
