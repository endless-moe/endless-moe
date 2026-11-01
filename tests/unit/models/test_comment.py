import pytest
from sqlalchemy import ForeignKeyConstraint, Table, Text, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from endless_moe.models import Base, Comment
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.models.tags import TAGS_MAX_COUNT


def _comments() -> Table:
    return Base.metadata.tables["comments"]


def _ddl(element: object) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(element.compile(dialect=dialect))  # type: ignore[attr-defined]


def test_slug_length() -> None:
    assert Comment.slug_length == 6


def test_markdown_id_prefix() -> None:
    assert Comment(slug="k3x9qa").markdown_id_prefix == "comment-k3x9qa"


def test_relationships_never_lazy_load() -> None:
    # async sessions can't lazy-load; a missing eager load must fail loudly
    relationships = Comment.__mapper__.relationships
    assert relationships["post"].lazy == "raise"
    assert relationships["user"].lazy == "raise"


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
    # parent_id has only the composite foreign key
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
