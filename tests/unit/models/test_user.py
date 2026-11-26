from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import String, Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.schema import CreateTable

from endless_moe.lib.usernames import USERNAME_MAX_LENGTH, USERNAME_MIN_LENGTH, USERNAME_PATTERN
from endless_moe.models import Ban, Base, User, UserGrant
from endless_moe.models.user import (
    EMAIL_NOTE_MAX_LENGTH,
    USERNAME_UNIQUE_INDEX,
    validate_email_note,
    validate_username,
)
from endless_moe.models.user_grant import Grant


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


def _user_with(*rows: UserGrant, is_admin: bool = False, open_ban: Ban | None = None) -> User:
    user = User(is_admin=is_admin)
    # the relationships are view-only
    set_committed_value(user, "grant_rows", list(rows))
    set_committed_value(user, "open_ban", open_ban)
    return user


def test_grant_rows_never_lazy_load() -> None:
    relationship = User.__mapper__.relationships["grant_rows"]
    assert relationship.lazy == "raise"
    assert relationship.viewonly


def test_may_admin() -> None:
    user = _user_with(is_admin=True)

    assert all(user.may(grant) for grant in Grant)


def test_may_all() -> None:
    user = _user_with(UserGrant(grant="all"))

    assert user.grants == frozenset({"all"})
    assert user.may(Grant.EDIT_TAGS)
    assert user.may(Grant.EDIT_TITLE)


def test_may_specific() -> None:
    user = _user_with(UserGrant(grant="post.edit_tags"))

    assert user.may(Grant.EDIT_TAGS)
    assert not user.may(Grant.EDIT_TITLE)
    assert not user.may(Grant.ALL)


def test_may_none() -> None:
    user = _user_with()

    assert user.grants == frozenset()
    assert not any(user.may(grant) for grant in Grant)


def test_grants_ignores_group_rows() -> None:
    user = _user_with(UserGrant(grant="post.edit_tags", group_id=3))

    assert user.grants == frozenset()
    assert not user.may(Grant.EDIT_TAGS)


def test_grants_empty_on_new_user() -> None:
    assert User().grants == frozenset()


def test_open_ban_never_lazy_loads() -> None:
    relationship = User.__mapper__.relationships["open_ban"]
    assert relationship.lazy == "raise"
    assert relationship.viewonly
    assert not relationship.uselist
    assert str(relationship.primaryjoin) == "bans.user_id = users.id AND bans.lifted_at IS NULL"


def test_active_ban_none() -> None:
    user = _user_with()

    assert user.active_ban is None
    assert not user.banned


def test_active_ban_skips_expired() -> None:
    user = _user_with(open_ban=Ban(expires_at=datetime.now(UTC) - timedelta(seconds=1)))

    assert user.active_ban is None
    assert not user.banned


def test_banned() -> None:
    ban = Ban(expires_at=datetime.now(UTC) + timedelta(days=1))
    user = _user_with(open_ban=ban)

    assert user.active_ban is ban
    assert user.banned


@pytest.mark.parametrize(
    "user",
    [
        _user_with(UserGrant(grant="all"), open_ban=Ban(expires_at=None)),
        _user_with(is_admin=True, open_ban=Ban(expires_at=None)),
    ],
)
def test_may_false_when_banned(user: User) -> None:
    assert not any(user.may(grant) for grant in Grant)


def test_may_again_after_expiry() -> None:
    user = _user_with(
        UserGrant(grant="all"),
        open_ban=Ban(expires_at=datetime.now(UTC) - timedelta(seconds=1)),
    )

    assert all(user.may(grant) for grant in Grant)
