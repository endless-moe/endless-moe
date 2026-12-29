from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import MetaData, String
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.schema import CreateTable

from endless_moe.models import Comment
from endless_moe.models.base import NAMING_CONVENTION, Base, IdMixin, SlugMixin, TimestampMixin


class Widget(IdMixin, SlugMixin, TimestampMixin, Base):
    __tablename__ = "widgets"

    slug_length = 6


def _widget_ddl() -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(CreateTable(Base.metadata.tables["widgets"]).compile(dialect=dialect))


def test_primary_key_is_bigint_identity() -> None:
    ddl = _widget_ddl()
    assert "BIGINT GENERATED ALWAYS AS IDENTITY" in ddl
    assert "pk_widgets" in ddl


def test_slug_unique_indexed_required() -> None:
    slug = Base.metadata.tables["widgets"].c.slug
    assert slug.unique is True
    assert slug.index is True
    assert slug.nullable is False
    assert slug.default is None


def test_slug_unbounded() -> None:
    # slugs get longer than slug_length after collisions, which VARCHAR(n) would reject
    slug_type = Base.metadata.tables["widgets"].c.slug.type
    assert isinstance(slug_type, String)
    assert slug_type.length is None


def test_missing_slug_length_fails_at_definition() -> None:
    # a separate base keeps the failed model out of Base.metadata
    class ThrowawayBase(DeclarativeBase):
        metadata = MetaData(naming_convention=NAMING_CONVENTION)

    with pytest.raises(TypeError, match="does not set slug_length"):

        class Forgetful(IdMixin, SlugMixin, ThrowawayBase):
            __tablename__ = "forgetful"


def test_timestamps_timezone_aware() -> None:
    ddl = _widget_ddl()
    assert "created_at TIMESTAMP WITH TIME ZONE" in ddl
    assert "updated_at TIMESTAMP WITH TIME ZONE" in ddl


FIVE_MINUTES = timedelta(minutes=5)


def test_in_edit_grace() -> None:
    comment = Comment(created_at=datetime(2026, 10, 1, 12, 0, tzinfo=UTC))

    assert comment.in_edit_grace(datetime(2026, 10, 1, 12, 4, 59, tzinfo=UTC), FIVE_MINUTES) is True


def test_in_edit_grace_boundary() -> None:
    comment = Comment(created_at=datetime(2026, 10, 1, 12, 0, tzinfo=UTC))

    assert comment.in_edit_grace(datetime(2026, 10, 1, 12, 5, tzinfo=UTC), FIVE_MINUTES) is False


def test_edited_at_nullable_timezone_aware() -> None:
    for table in ("posts", "comments"):
        edited_at = Base.metadata.tables[table].c.edited_at
        assert edited_at.nullable is True
        assert edited_at.type.timezone is True  # type: ignore[attr-defined]


def test_removable_mixin_on_posts_and_comments() -> None:
    for table in ("posts", "comments"):
        columns = Base.metadata.tables[table].c
        assert {"removed_at", "removed_by_id", "removal_reason"} <= set(columns.keys())
