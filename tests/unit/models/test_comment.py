from datetime import UTC, datetime

import pytest
from sqlalchemy import DateTime, ForeignKeyConstraint, Table, Text, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from endless_moe.models import Base, Comment
from endless_moe.models.base import REASON_MAX_LENGTH
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.models.tags import TAGS_MAX_COUNT
from endless_moe.models.user_grant import Grant
from tests.unit.builders import make_comment, make_user, make_viewer

AT = datetime(2026, 11, 18, tzinfo=UTC)


def _comments() -> Table:
    return Base.metadata.tables["comments"]


def _ddl(element: object) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(element.compile(dialect=dialect))  # type: ignore[attr-defined]


def test_slug_length() -> None:
    assert Comment.slug_length == 6


def test_markdown_id_prefix() -> None:
    assert make_comment(slug="k3x9qa").markdown_id_prefix == "comment-k3x9qa"


def test_relationships_never_lazy_load() -> None:
    # async sessions can't lazy-load. with "raise", a query that forgot to load one fails clearly
    relationships = Comment.__mapper__.relationships
    assert relationships["post"].lazy == "raise"
    assert relationships["user"].lazy == "raise"
    assert relationships["removed_by"].lazy == "raise"
    assert [c.name for c in relationships["user"].local_columns] == ["user_id"]
    assert [c.name for c in relationships["removed_by"].local_columns] == ["removed_by_id"]


def test_checks_in_db() -> None:
    ddl = _ddl(CreateTable(_comments()))
    assert "ck_comments_text_not_blank" in ddl
    assert "length(trim(text)) > 0" in ddl
    assert (
        "CONSTRAINT ck_comments_content_until_deleted"
        " CHECK (text IS NOT NULL OR deleted_at IS NOT NULL)" in ddl
    )
    assert f"length(text) <= {TEXT_MAX_LENGTH}" in ddl
    assert f"cardinality(tags) <= {TAGS_MAX_COUNT}" in ddl
    assert "ON DELETE RESTRICT" in ddl


def test_column_types() -> None:
    columns = _comments().c
    assert isinstance(columns.text.type, Text)
    assert columns.text.nullable
    assert columns.deleted_at.nullable
    assert isinstance(columns.text_html.type, Text)
    assert columns.text_html.nullable
    assert columns.parent_id.nullable
    assert not columns.post_id.nullable
    assert not columns.user_id.nullable
    assert not columns.tags.nullable
    assert columns.tags.server_default is not None


def test_same_post_parent_fk() -> None:
    constraints = _comments().constraints
    assert any(
        isinstance(c, UniqueConstraint) and [col.name for col in c.columns] == ["post_id", "id"]
        for c in constraints
    )
    fk = next(
        c
        for c in constraints
        if isinstance(c, ForeignKeyConstraint) and c.column_keys == ["post_id", "parent_id"]
    )
    assert [e.target_fullname for e in fk.elements] == ["comments.post_id", "comments.id"]
    assert fk.ondelete == "RESTRICT"
    # only the composite foreign key
    assert len(_comments().c.parent_id.foreign_keys) == 1


def test_tree_index() -> None:
    index = next(i for i in _comments().indexes if i.name == "ix_comments_post_id_created_at_id")

    assert "(post_id, created_at, id)" in _ddl(CreateIndex(index))


@pytest.mark.parametrize(
    ("name", "columns"),
    [
        ("ix_comments_user_id", "(user_id)"),
        ("ix_comments_parent_id", "(parent_id)"),
        ("ix_comments_tags", "USING gin (tags)"),
    ],
)
def test_other_indexes(name: str, columns: str) -> None:
    index = next(i for i in _comments().indexes if i.name == name)

    assert columns in _ddl(CreateIndex(index))


def test_slug_index_unique() -> None:
    index = next(i for i in _comments().indexes if i.name == "ix_comments_slug")

    assert index.unique


def test_removal_columns() -> None:
    columns = _comments().c
    assert isinstance(columns.removed_at.type, DateTime)
    assert columns.removed_at.type.timezone
    assert columns.removed_at.nullable
    assert columns.removed_by_id.nullable
    assert columns.removal_reason.nullable
    assert columns.removal_reason.type.length == REASON_MAX_LENGTH  # type: ignore[attr-defined]
    assert isinstance(columns.locked_at.type, DateTime)
    assert columns.locked_at.type.timezone
    assert columns.locked_at.nullable
    (key,) = columns.removed_by_id.foreign_keys
    assert key.target_fullname == "users.id"
    assert key.ondelete == "RESTRICT"


def test_removal_checks_in_db() -> None:
    ddl = _ddl(CreateTable(_comments()))
    assert (
        "CONSTRAINT ck_comments_removed_by_with_removed_at"
        " CHECK ((removed_at IS NULL) = (removed_by_id IS NULL))" in ddl
    )
    assert (
        "CONSTRAINT ck_comments_removal_reason_needs_removal"
        " CHECK (removal_reason IS NULL OR removed_at IS NOT NULL)" in ddl
    )


def test_lock_reason_column() -> None:
    columns = _comments().c
    assert columns.lock_reason.nullable
    assert columns.lock_reason.type.length == REASON_MAX_LENGTH  # type: ignore[attr-defined]
    assert (
        "CONSTRAINT ck_comments_lock_reason_needs_lock"
        " CHECK (lock_reason IS NULL OR locked_at IS NOT NULL)" in _ddl(CreateTable(_comments()))
    )


def test_admin_deleted_column() -> None:
    ddl = _ddl(CreateTable(_comments()))
    assert "admin_deleted BOOLEAN DEFAULT false NOT NULL" in ddl
    assert (
        "CONSTRAINT ck_comments_admin_deleted_needs_deleted"
        " CHECK (NOT admin_deleted OR deleted_at IS NOT NULL)" in ddl
    )


def test_distinguished_as_column() -> None:
    ddl = _ddl(CreateTable(_comments()))
    assert "distinguished_as VARCHAR," in ddl
    assert "distinguished_as IN" not in ddl


AUTHOR_ID = 7
VIEWERS = {
    "logged_out": None,
    "member": make_viewer(id=8),
    "author": make_viewer(id=AUTHOR_ID),
    "matching_remove_grant": make_viewer(Grant.COMMENT_REMOVE, id=8),
    "other_remove_grant": make_viewer(Grant.POST_REMOVE, id=8),
    "lock_grants": make_viewer(Grant.POST_LOCK, Grant.COMMENT_LOCK, id=8),
    "all_grant": make_viewer(Grant.ALL, id=8),
    "admin": make_viewer(id=8, is_admin=True),
}


@pytest.mark.parametrize("viewer", VIEWERS)
@pytest.mark.parametrize(
    ("text", "removed_at", "deleted_at", "seen_by"),
    [
        ("x", None, None, set(VIEWERS)),
        ("x", AT, None, {"author", "matching_remove_grant", "all_grant", "admin"}),
        ("x", None, AT, {"admin"}),
        ("x", AT, AT, {"admin"}),
        (None, None, AT, set()),
    ],
    ids=["live", "removed", "deleted", "removed and deleted", "purged"],
)
def test_visible_to(
    text: str | None,
    removed_at: datetime | None,
    deleted_at: datetime | None,
    seen_by: set[str],
    viewer: str,
) -> None:
    comment = make_comment(
        user=make_user(id=AUTHOR_ID), text=text, removed_at=removed_at, deleted_at=deleted_at
    )

    assert comment.visible_to(VIEWERS[viewer]) is (viewer in seen_by)


def test_depth_required() -> None:
    depth = _comments().c.depth
    assert depth.nullable is False
    assert depth.server_default is None
