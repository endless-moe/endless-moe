import pytest
from sqlalchemy import Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from endless_moe.models import Base, ModNote
from endless_moe.models.mod_note import (
    MOD_NOTE_LABELS,
    MOD_NOTE_TEXT_MAX_LENGTH,
    ModNoteType,
    validate_mod_note_text,
)


def _mod_notes() -> Table:
    return Base.metadata.tables["mod_notes"]


def test_type_values() -> None:
    assert [note_type.value for note_type in ModNoteType] == [
        "general",
        "helpful_user",
        "solid_contributor",
        "spam_watch",
        "spam_warning",
        "abuse_warning",
        "ban",
        "permaban",
    ]


def test_labels_in_display_order() -> None:
    assert list(MOD_NOTE_LABELS.items()) == [
        (ModNoteType.GENERAL, "General"),
        (ModNoteType.HELPFUL_USER, "Helpful user"),
        (ModNoteType.SOLID_CONTRIBUTOR, "Solid contributor"),
        (ModNoteType.SPAM_WATCH, "Spam watch"),
        (ModNoteType.SPAM_WARNING, "Spam warning"),
        (ModNoteType.ABUSE_WARNING, "Abuse warning"),
        (ModNoteType.BAN, "Ban"),
        (ModNoteType.PERMABAN, "Permaban"),
    ]


def test_text_max_length() -> None:
    assert MOD_NOTE_TEXT_MAX_LENGTH == 1000


@pytest.mark.parametrize(
    ("value", "expected"),
    [("  x  ", "x"), ("", None), ("  ", None), ("a" * 1000, "a" * 1000)],
)
def test_validate_note_text(value: str, expected: str | None) -> None:
    assert validate_mod_note_text(value) == expected


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("a" * 1001, "Notes may be at most 1000 characters."),
        ("a\nb", "Notes can't contain line breaks or control characters."),
        ("a\x00b", "Notes can't contain line breaks or control characters."),
    ],
)
def test_validate_note_text_rejects(value: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        validate_mod_note_text(value)


def test_table_name_and_slug_length() -> None:
    assert ModNote.__tablename__ == "mod_notes"
    assert ModNote.slug_length == 6


def test_columns() -> None:
    columns = _mod_notes().c
    assert set(columns.keys()) == {
        "id",
        "slug",
        "created_at",
        "user_id",
        "author_id",
        "type",
        "text",
        "post_id",
        "comment_id",
    }
    for name in ("slug", "created_at", "user_id", "author_id", "type"):
        assert not columns[name].nullable
    for name in ("text", "post_id", "comment_id"):
        assert columns[name].nullable
    assert columns.slug.unique


def test_column_types() -> None:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    ddl = str(CreateTable(_mod_notes()).compile(dialect=dialect))
    assert "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl
    assert "type VARCHAR NOT NULL" in ddl
    assert "text VARCHAR(1000)," in ddl
    # a new type can be added without a migration
    assert "CHECK" not in ddl


def test_foreign_keys_restrict() -> None:
    keys = {fk.parent.name: fk for fk in _mod_notes().foreign_keys}
    assert {name: key.target_fullname for name, key in keys.items()} == {
        "user_id": "users.id",
        "author_id": "users.id",
        "post_id": "posts.id",
        "comment_id": "comments.id",
    }
    for key in keys.values():
        assert key.ondelete == "RESTRICT"


def test_relationships_never_lazy_load() -> None:
    relationships = ModNote.__mapper__.relationships
    assert set(relationships.keys()) == {"subject", "author", "post", "comment"}
    for relationship in relationships:
        assert relationship.lazy == "raise"
    assert [c.name for c in relationships["subject"].local_columns] == ["user_id"]
    assert [c.name for c in relationships["author"].local_columns] == ["author_id"]
    assert [c.name for c in relationships["post"].local_columns] == ["post_id"]
    assert [c.name for c in relationships["comment"].local_columns] == ["comment_id"]


def test_indexes() -> None:
    indexes = {i.name: [c.name for c in i.columns] for i in _mod_notes().indexes}
    assert indexes == {
        "ix_mod_notes_slug": ["slug"],
        "ix_mod_notes_user_id_created_at": ["user_id", "created_at"],
    }
