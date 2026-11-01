from datetime import UTC, datetime

import pytest
from sqlalchemy import MetaData, String
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.schema import CreateTable

from endless_moe.models import Post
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
    # a VARCHAR(n) cap would reject slugs grown past slug_length on collision
    slug_type = Base.metadata.tables["widgets"].c.slug.type
    assert isinstance(slug_type, String)
    assert slug_type.length is None


def test_missing_slug_length_fails_at_definition() -> None:
    # separate registry so the failed model never lands in Base.metadata
    class ThrowawayBase(DeclarativeBase):
        metadata = MetaData(naming_convention=NAMING_CONVENTION)

    with pytest.raises(TypeError, match="does not set slug_length"):

        class Forgetful(IdMixin, SlugMixin, ThrowawayBase):
            __tablename__ = "forgetful"


def test_timestamps_timezone_aware() -> None:
    ddl = _widget_ddl()
    assert "created_at TIMESTAMP WITH TIME ZONE" in ddl
    assert "updated_at TIMESTAMP WITH TIME ZONE" in ddl


def test_purge_at() -> None:
    post = Post(deleted_at=datetime(2026, 10, 1, 12, 0, tzinfo=UTC))

    assert post.purge_at == datetime(2026, 10, 31, 12, 0, tzinfo=UTC)


def test_purge_at_not_deleted() -> None:
    assert Post().purge_at is None
