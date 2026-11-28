import pytest
from sqlalchemy import String, Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from endless_moe.lib.usernames import USERNAME_MAX_LENGTH, USERNAME_MIN_LENGTH, USERNAME_PATTERN
from endless_moe.models import Base, User
from endless_moe.models.user import (
    EMAIL_NOTE_MAX_LENGTH,
    USERNAME_UNIQUE_INDEX,
    validate_email_note,
    validate_username,
)


def _users() -> Table:
    return Base.metadata.tables["users"]


def _ddl() -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(CreateTable(_users()).compile(dialect=dialect))


@pytest.mark.parametrize(
    "username",
    [
        "MyUser",
        "aZ0-9_-x",
        "my__user",
        "a" * USERNAME_MIN_LENGTH,
        "a" * USERNAME_MAX_LENGTH,
    ],
)
def test_validate_username_accepts(username: str) -> None:
    validate_username(username)


@pytest.mark.parametrize(
    "username",
    [
        "",
        "ab",
        "a" * (USERNAME_MAX_LENGTH + 1),
        "my user",
        "my.user",
        "üser",
        "-myuser",
        "myuser_",
        "myuser\n",
        "my\nuser",
        "my\x00user",
        "my\u200buser",
        "\uff2d\uff59\uff35\uff53\uff45\uff52",
    ],
)
def test_validate_username_rejects(username: str) -> None:
    with pytest.raises(ValueError):
        validate_username(username)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("  work gmail ", "work gmail"), ("", None), ("   ", None), ("a" * 100, "a" * 100)],
)
def test_validate_email_note(value: str, expected: str | None) -> None:
    assert validate_email_note(value) == expected


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("a" * 101, "Notes may be at most 100 characters."),
        ("work\x00", "Notes may not contain control characters."),
        ("a\nb", "Notes may not contain control characters."),
        ("a\u200eb", "Notes may not contain control characters."),
    ],
)
def test_validate_email_note_rejects(value: str, message: str) -> None:
    with pytest.raises(ValueError) as raised:
        validate_email_note(value)

    assert str(raised.value) == message


def test_username_unique_case_insensitive() -> None:
    index = next(i for i in _users().indexes if i.name == USERNAME_UNIQUE_INDEX)
    assert index.unique
    assert str(index.expressions[0]) == "lower(users.username)"


def test_username_shape_checked_in_db() -> None:
    check = rf"CONSTRAINT ck_users_username_shape CHECK (username ~ '\A{USERNAME_PATTERN}\Z')"
    assert check in _ddl()


def test_column_caps() -> None:
    username_type = _users().c.username.type
    hash_type = _users().c.password_hash.type
    assert isinstance(username_type, String)
    assert isinstance(hash_type, String)
    assert username_type.length == USERNAME_MAX_LENGTH
    assert hash_type.length is None


def test_password_hash_deferred() -> None:
    assert User.__mapper__.attrs["password_hash"].deferred is True
    assert User.__mapper__.attrs["username"].deferred is False


def test_email_columns() -> None:
    columns = _users().c
    assert isinstance(columns.email_hash.type, String)
    assert columns.email_hash.type.length is None
    assert isinstance(columns.email_note.type, String)
    assert columns.email_note.type.length == EMAIL_NOTE_MAX_LENGTH == 100
    assert columns.email_hash.nullable
    assert columns.email_note.nullable
    assert User.__mapper__.attrs["email_hash"].deferred is True
    assert User.__mapper__.attrs["email_note"].deferred is False


def test_is_admin_defaults_false() -> None:
    assert "is_admin BOOLEAN DEFAULT false NOT NULL" in _ddl()


def test_invites_available_defaults_zero_and_not_negative() -> None:
    ddl = _ddl()
    check = "CONSTRAINT ck_users_invites_available_not_negative CHECK (invites_available >= 0)"
    assert "invites_available INTEGER DEFAULT '0' NOT NULL" in ddl
    assert check in ddl


def test_identity_nullable_once_deleted() -> None:
    columns = _users().c
    assert columns.username.nullable
    assert columns.password_hash.nullable
    assert columns.deleted_at.nullable
    check = (
        "CONSTRAINT ck_users_deleted_identity CHECK ((username IS NULL) = (deleted_at IS NOT NULL)"
        " AND (password_hash IS NULL) = (deleted_at IS NOT NULL)"
        " AND (deleted_at IS NULL OR (email_hash IS NULL AND email_note IS NULL)))"
    )
    assert check in _ddl()


def test_no_relationships() -> None:
    # auth state is read by column queries (data.users.load_viewer, data.user_grants)
    assert not User.__mapper__.relationships
