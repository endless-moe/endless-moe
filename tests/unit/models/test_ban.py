from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from endless_moe.models import Ban, Base
from endless_moe.models.ban import BAN_MESSAGE_MAX_LENGTH, validate_ban_message

_NOW = datetime(2026, 11, 24, 12, tzinfo=UTC)


def _bans() -> Table:
    return Base.metadata.tables["bans"]


def test_table_name() -> None:
    assert Ban.__tablename__ == "bans"


def test_columns() -> None:
    columns = _bans().c
    assert set(columns.keys()) == {
        "id",
        "created_at",
        "user_id",
        "banned_by_id",
        "expires_at",
        "reason",
        "message",
        "post_id",
        "comment_id",
        "lifted_at",
        "lifted_by_id",
    }
    for name in ("created_at", "user_id", "banned_by_id"):
        assert not columns[name].nullable
    for name in (
        "expires_at",
        "reason",
        "message",
        "post_id",
        "comment_id",
        "lifted_at",
        "lifted_by_id",
    ):
        assert columns[name].nullable


def test_column_types() -> None:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    ddl = str(CreateTable(_bans()).compile(dialect=dialect))
    assert "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl
    assert "expires_at TIMESTAMP WITH TIME ZONE," in ddl
    assert "lifted_at TIMESTAMP WITH TIME ZONE," in ddl
    assert "reason VARCHAR(500)," in ddl
    assert "message VARCHAR(10000)," in ddl


def test_message_max_length() -> None:
    assert BAN_MESSAGE_MAX_LENGTH == 10_000


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("  x  ", "x"),
        ("", None),
        (" \n\t ", None),
        ("a\r\nb\rc\n\td", "a\nb\nc\n\td"),
        ("a" * 10_000, "a" * 10_000),
    ],
)
def test_validate_ban_message(value: str, expected: str | None) -> None:
    assert validate_ban_message(value) == expected


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("a" * 10_001, "Messages may be at most 10000 characters."),
        ("a\x00b", "Messages can't contain control characters other than tabs and line breaks."),
        ("a\x0bb", "Messages can't contain control characters other than tabs and line breaks."),
    ],
)
def test_validate_ban_message_rejects(value: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        validate_ban_message(value)


def test_foreign_keys_restrict() -> None:
    keys = {fk.parent.name: fk for fk in _bans().foreign_keys}
    assert {name: key.target_fullname for name, key in keys.items()} == {
        "user_id": "users.id",
        "banned_by_id": "users.id",
        "post_id": "posts.id",
        "comment_id": "comments.id",
        "lifted_by_id": "users.id",
    }
    for key in keys.values():
        assert key.ondelete == "RESTRICT"


def test_relationships_never_lazy_load() -> None:
    relationships = Ban.__mapper__.relationships
    assert set(relationships.keys()) == {"user", "banned_by", "lifted_by", "post", "comment"}
    for relationship in relationships:
        assert relationship.lazy == "raise"
    assert [c.name for c in relationships["user"].local_columns] == ["user_id"]
    assert [c.name for c in relationships["banned_by"].local_columns] == ["banned_by_id"]
    assert [c.name for c in relationships["lifted_by"].local_columns] == ["lifted_by_id"]
    assert [c.name for c in relationships["post"].local_columns] == ["post_id"]
    assert [c.name for c in relationships["comment"].local_columns] == ["comment_id"]


def test_indexes() -> None:
    indexes = {str(index.name): index for index in _bans().indexes}
    assert set(indexes) == {"ix_bans_user_id", "uq_bans_user_id_unlifted"}
    assert not indexes["ix_bans_user_id"].unique
    unlifted = indexes["uq_bans_user_id_unlifted"]
    assert unlifted.unique
    assert [column.name for column in unlifted.columns] == ["user_id"]
    assert str(unlifted.dialect_options["postgresql"]["where"]) == "lifted_at IS NULL"


def test_active_permanent() -> None:
    assert Ban(expires_at=None).active_at(_NOW)


def test_active_future_expiry() -> None:
    assert Ban(expires_at=_NOW + timedelta(seconds=1)).active_at(_NOW)


def test_active_expiry_equal_now() -> None:
    assert not Ban(expires_at=_NOW).active_at(_NOW)


def test_active_past_expiry() -> None:
    assert not Ban(expires_at=_NOW - timedelta(days=1)).active_at(_NOW)


def test_active_lifted() -> None:
    assert not Ban(expires_at=None, lifted_at=_NOW - timedelta(days=1)).active_at(_NOW)
