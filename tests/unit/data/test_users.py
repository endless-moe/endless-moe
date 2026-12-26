from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, NamedTuple, cast
from unittest.mock import MagicMock, create_autospec

import pytest

# asyncpg doesn't include py.typed
from asyncpg.exceptions import (  # type: ignore[import-untyped]
    ForeignKeyViolationError,
    UniqueViolationError,
)
from sqlalchemy.engine import Result
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data import users
from endless_moe.data.users import (
    _DUMMY_HASH,
    PASSWORD_MIN_LENGTH,
    UsernameTaken,
    _by_username,
    _violated_constraint,
    authenticate,
    create_user,
    find_user_by_email,
    get_email_hash,
    get_user,
    get_user_by_username,
    get_users_by_usernames,
    has_email,
    load_viewer,
    lock_user,
    lock_user_by_username,
    prepare_credentials,
    username_is_taken,
    validate_password,
)
from endless_moe.lib.hashing import MAX_SECRET_BYTES, needs_rehash
from endless_moe.lib.usernames import username_hash
from endless_moe.models import Base, Preferences, User, Viewer, ViewerBan
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from endless_moe.models.user import USERNAME_UNIQUE_INDEX
from endless_moe.models.user_preferences import PageWidth, Theme

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


class _ViewerUserRow(NamedTuple):
    """Stands in for the user row `load_viewer` reads."""

    id: int = 7
    username: str = "MyUser"
    is_admin: bool = False
    deleted_at: datetime | None = None
    # preference columns: all None when the user has no preferences row
    theme: str | None = None
    page_width: str | None = None
    collapse_old_comments: bool | None = None
    home_sort: str | None = None
    home_period: str | None = None


class _ViewerBanRow(NamedTuple):
    """Stands in for the ban row `load_viewer` reads."""

    id: int
    expires_at: datetime | None


class _EmailHashRow(NamedTuple):
    """Stands in for the result row `get_email_hash` reads."""

    id: int
    email_hash: str | None


def _integrity_error(cause: Exception) -> IntegrityError:
    # matches the asyncpg dialect: driver exception at .orig.__cause__, not .orig
    wrapper = Exception("wrapped by the asyncpg dialect")
    wrapper.__cause__ = cause
    return IntegrityError("INSERT ...", {}, wrapper)


def _unique_violation(constraint: str) -> IntegrityError:
    cause = UniqueViolationError("duplicate key value violates unique constraint")
    cause.constraint_name = constraint
    return _integrity_error(cause)


def _sql(statement: Any) -> str:
    return str(statement.compile(compile_kwargs={"literal_binds": True}))


def _params(statement: Any) -> dict[str, Any]:
    params: dict[str, Any] = statement.compile().params
    return params


@dataclass
class Calls:
    """The lower-layer functions `users` calls, each replaced by an autospecced mock."""

    insert_with_slug: MagicMock
    hash_secret: MagicMock
    verify_secret: MagicMock
    needs_rehash: MagicMock
    list_user_grants: MagicMock


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {
        name: create_autospec(getattr(users, name))
        for name in (
            "insert_with_slug",
            "hash_secret",
            "verify_secret",
            "needs_rehash",
            "list_user_grants",
        )
    }
    for name, mock in mocks.items():
        monkeypatch.setattr(users, name, mock)
    calls = Calls(**mocks)
    calls.insert_with_slug.return_value = User(id=7, username="MyUser", password_hash="x")
    calls.hash_secret.return_value = "new-hash"
    calls.verify_secret.return_value = False
    calls.needs_rehash.return_value = False
    calls.list_user_grants.return_value = frozenset()
    return calls


@pytest.fixture
def session(session: MagicMock) -> MagicMock:
    # autospec returns a truthy MagicMock by default; start with "no row found"
    session.scalar.return_value = None
    session.get.return_value = None
    return session


def _statement(session: MagicMock) -> Any:
    assert session.scalar.await_args is not None
    return session.scalar.await_args.args[0]


async def _create(session: MagicMock, username: str = "MyUser") -> User:
    return await create_user(cast(AsyncSession, session), username=username, password_hash="x")


def test_lookup_folds_case_on_both_sides() -> None:
    # exact match: anything else can't use the lower(username) index
    assert _sql(_by_username("MyUser")) == "lower(users.username) = 'myuser'"


def test_constraint_read_from_driver_exception() -> None:
    assert _violated_constraint(_unique_violation("uq_somewhere")) == "uq_somewhere"


def test_no_constraint_name() -> None:
    assert _violated_constraint(_integrity_error(Exception("no constraint"))) is None


def test_no_wrapped_cause() -> None:
    assert _violated_constraint(IntegrityError("INSERT ...", {}, Exception("bare"))) is None


def test_non_string_constraint_name() -> None:
    cause = UniqueViolationError("dup")
    cause.constraint_name = object()

    assert _violated_constraint(_integrity_error(cause)) is None


async def test_username_is_taken(session: MagicMock) -> None:
    assert not await username_is_taken(cast(AsyncSession, session), "MyUser")

    session.scalar.return_value = 1

    assert await username_is_taken(cast(AsyncSession, session), "MyUser")


async def test_username_is_taken_folds_case_in_sql(session: MagicMock) -> None:
    await username_is_taken(cast(AsyncSession, session), "MyUser")

    # bound, not literal: literal_binds can't render the hash's bytes
    assert "lower(users.username) = " in str(_statement(session).compile())
    assert "myuser" in _params(_statement(session)).values()


async def test_username_is_taken_reserved(session: MagicMock) -> None:
    session.scalar.return_value = True

    assert await username_is_taken(cast(AsyncSession, session), "admin")

    # one query: either a user holds the name, or its hash is reserved
    session.scalar.assert_awaited_once()
    sql = str(_statement(session).compile())
    assert "SELECT (EXISTS (SELECT users.id" in sql
    assert " OR (EXISTS (SELECT reserved_usernames.name_hash" in sql
    assert "reserved_usernames.name_hash = " in sql
    assert username_hash("admin") in _params(_statement(session)).values()


async def test_username_is_taken_reserved_case_insensitive(session: MagicMock) -> None:
    await username_is_taken(cast(AsyncSession, session), "ADMIN")

    assert username_hash("admin") in _params(_statement(session)).values()


async def test_create_returns_new_row(session: MagicMock, calls: Calls) -> None:
    assert await _create(session) is calls.insert_with_slug.return_value
    calls.insert_with_slug.assert_awaited_once_with(
        session, User, username="MyUser", password_hash="x"
    )


async def test_create_taken_name_skips_insert(session: MagicMock, calls: Calls) -> None:
    session.scalar.return_value = 1

    with pytest.raises(UsernameTaken) as raised:
        await _create(session)

    assert raised.value.username == "MyUser"
    assert str(raised.value) == "The username MyUser is already taken."
    calls.insert_with_slug.assert_not_awaited()


async def test_create_race_on_index_raises_taken(session: MagicMock, calls: Calls) -> None:
    violation = _unique_violation(USERNAME_UNIQUE_INDEX)
    calls.insert_with_slug.side_effect = violation

    with pytest.raises(UsernameTaken) as raised:
        await _create(session)

    assert raised.value.username == "MyUser"
    assert raised.value.__cause__ is violation


@pytest.mark.parametrize(
    "violation",
    [
        _unique_violation("uq_users_something_else"),
        _integrity_error(ForeignKeyViolationError("fk")),
    ],
)
async def test_create_other_integrity_errors_propagate(
    session: MagicMock, calls: Calls, violation: IntegrityError
) -> None:
    calls.insert_with_slug.side_effect = violation

    with pytest.raises(IntegrityError) as raised:
        await _create(session)

    assert raised.value is violation


async def test_create_invalid_username_skips_db(session: MagicMock, calls: Calls) -> None:
    with pytest.raises(ValueError):
        await _create(session, username="my user")

    session.scalar.assert_not_awaited()
    calls.insert_with_slug.assert_not_awaited()


def test_unique_index_name_matches_model() -> None:
    # a rename on one side alone turns duplicate registrations into 500s
    assert USERNAME_UNIQUE_INDEX in {i.name for i in Base.metadata.tables["users"].indexes}


async def test_get_user(session: MagicMock) -> None:
    user = User(username="someone", password_hash="x")
    session.get.return_value = user

    assert await get_user(cast(AsyncSession, session), 7) is user
    session.get.assert_awaited_once_with(User, 7)


async def test_get_user_by_username_folds_case(session: MagicMock) -> None:
    user = User(username="MyUser", password_hash="x")
    session.scalar.return_value = user

    assert await get_user_by_username(cast(AsyncSession, session), "MYUSER") is user
    statement = _statement(session)
    assert "lower(users.username) = 'myuser'" in _sql(statement)
    assert "populate_existing" not in statement.get_execution_options()


@pytest.mark.parametrize("username", ["", "x", "my\x00user", "-myuser", "a" * 26])
async def test_get_user_by_username_not_a_username(session: MagicMock, username: str) -> None:
    assert await get_user_by_username(cast(AsyncSession, session), username) is None
    session.scalar.assert_not_awaited()


async def test_get_users_by_usernames_folds_case(session: MagicMock) -> None:
    users = [User(username="MyUser"), User(username="Other")]
    session.scalars.return_value = users

    assert await get_users_by_usernames(cast(AsyncSession, session), ["MYUSER", "other"]) == users

    assert session.scalars.await_args is not None
    sql = _sql(session.scalars.await_args.args[0])
    assert "WHERE lower(users.username) IN ('myuser', 'other')" in sql


async def test_get_users_by_usernames_drops_invalid_names(session: MagicMock) -> None:
    session.scalars.return_value = []

    await get_users_by_usernames(
        cast(AsyncSession, session), ["", "x", "my\x00user", "-myuser", "a" * 26, "MyUser"]
    )

    assert session.scalars.await_args is not None
    assert "IN ('myuser')" in _sql(session.scalars.await_args.args[0])


async def test_get_users_by_usernames_excludes_deleted(session: MagicMock) -> None:
    session.scalars.return_value = []

    await get_users_by_usernames(cast(AsyncSession, session), ["MyUser"])

    assert session.scalars.await_args is not None
    sql = _sql(session.scalars.await_args.args[0])
    # a deleted account's username is NULL, so the one condition can't match it
    assert sql.endswith("FROM users \nWHERE lower(users.username) IN ('myuser')")


@pytest.mark.parametrize("usernames", [[], ["", "x", "my\x00user"]])
async def test_get_users_by_usernames_no_valid_names(
    session: MagicMock, usernames: list[str]
) -> None:
    assert await get_users_by_usernames(cast(AsyncSession, session), usernames) == []
    session.scalars.assert_not_awaited()


async def test_lock_user_for_update(session: MagicMock) -> None:
    user = User(id=7, username="MyUser")
    result: MagicMock = create_autospec(Result, instance=True)
    result.scalar_one.return_value = user
    session.execute.return_value = result

    assert await lock_user(cast(AsyncSession, session), 7) is user

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    sql = _sql(statement)
    assert "users.id = 7" in sql
    assert sql.endswith("FOR UPDATE")
    assert statement.get_execution_options()["populate_existing"] is True
    assert "users.email_hash" not in sql


async def test_lock_user_with_email_hash(session: MagicMock) -> None:
    user = User(id=7, username="MyUser")
    result: MagicMock = create_autospec(Result, instance=True)
    result.scalar_one.return_value = user
    session.execute.return_value = result

    assert await lock_user(cast(AsyncSession, session), 7, with_email_hash=True) is user

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    sql = _sql(statement)
    assert "users.email_hash" in sql
    assert sql.endswith("FOR UPDATE")


async def test_lock_user_by_username_for_update(session: MagicMock) -> None:
    user = User(id=7, username="MyUser")
    session.scalar.return_value = user

    assert await lock_user_by_username(cast(AsyncSession, session), "MYUSER") is user

    statement = _statement(session)
    sql = _sql(statement)
    assert "lower(users.username) = 'myuser'" in sql
    assert sql.endswith("FOR UPDATE")
    assert statement.get_execution_options()["populate_existing"] is True


async def test_lock_user_by_username_not_a_username(session: MagicMock) -> None:
    assert await lock_user_by_username(cast(AsyncSession, session), "x") is None
    session.scalar.assert_not_awaited()


@pytest.mark.parametrize(
    "password",
    [
        "a" * PASSWORD_MIN_LENGTH,
        "pass word",
        "\u00e9" * 512,
        "\ufb01" * (PASSWORD_MIN_LENGTH // 2),  # ligature: half the length until normalized
    ],
)
def test_validate_password_accepts(password: str) -> None:
    validate_password(password)


@pytest.mark.parametrize(
    "password",
    [
        "",
        "a" * (PASSWORD_MIN_LENGTH - 1),
        "a" * (MAX_SECRET_BYTES + 1),
        "\u00e9" * 513,
        "password\ud800",
        "\ufdfa" * 40,  # under the byte limit until normalized
    ],
)
def test_validate_password_rejects(password: str) -> None:
    with pytest.raises(ValueError):
        validate_password(password)


def test_prepare_credentials_strips_username_normalizes_password() -> None:
    assert prepare_credentials("\u3000 MyUser\u00a0", " cafe\u0301 \uff50\uff41\uff53\uff53 ") == (
        "MyUser",
        " caf\u00e9 pass ",
        {},
    )


def test_prepare_credentials_errors() -> None:
    username, password, errors = prepare_credentials(" a ", "short")

    assert (username, password) == ("a", "short")
    assert errors.keys() == {"username", "password"}
    assert errors["username"].startswith("Usernames must be")
    assert errors["password"] == f"Passwords must be at least {PASSWORD_MIN_LENGTH} characters."


async def _authenticate(session: MagicMock, password: str = "mai waifu") -> User | None:
    return await authenticate(cast(AsyncSession, session), username="MyUser", password=password)


@pytest.fixture
def account(session: MagicMock) -> User:
    user = User(username="MyUser", password_hash="stored-hash")
    session.scalar.return_value = user
    return user


def test_dummy_hash_uses_current_parameters() -> None:
    # otherwise an unknown username verifies faster than a known one
    assert not needs_rehash(_DUMMY_HASH)


async def test_authenticate_correct_password(
    session: MagicMock, calls: Calls, account: User
) -> None:
    calls.verify_secret.return_value = True

    assert await _authenticate(session) is account
    calls.verify_secret.assert_awaited_once_with(secret="mai waifu", hashed="stored-hash")


async def test_authenticate_wrong_password(session: MagicMock, calls: Calls, account: User) -> None:
    assert await _authenticate(session, "wrong password") is None
    calls.needs_rehash.assert_not_called()
    assert account.password_hash == "stored-hash"


async def test_authenticate_unknown_user_verifies_dummy(session: MagicMock, calls: Calls) -> None:
    # an unknown username costs the same as a wrong password
    assert await _authenticate(session) is None
    calls.verify_secret.assert_awaited_once_with(secret="mai waifu", hashed=_DUMMY_HASH)


async def test_authenticate_deleted_user_verifies_dummy(
    session: MagicMock, calls: Calls, account: User
) -> None:
    account.password_hash = None

    assert await _authenticate(session) is None
    calls.verify_secret.assert_awaited_once_with(secret="mai waifu", hashed=_DUMMY_HASH)


async def test_authenticate_nul_username_verifies_dummy(session: MagicMock, calls: Calls) -> None:
    user = await authenticate(cast(AsyncSession, session), username="a\x00b", password="mai waifu")

    assert user is None
    session.scalar.assert_not_awaited()
    calls.verify_secret.assert_awaited_once_with(secret="mai waifu", hashed=_DUMMY_HASH)


async def test_authenticate_rehashes_outdated(
    session: MagicMock, calls: Calls, account: User
) -> None:
    calls.verify_secret.return_value = True
    calls.needs_rehash.return_value = True

    await _authenticate(session)

    calls.needs_rehash.assert_called_once_with("stored-hash")
    calls.hash_secret.assert_awaited_once_with("mai waifu")
    assert account.password_hash == "new-hash"


async def test_authenticate_current_hash_kept(
    session: MagicMock, calls: Calls, account: User
) -> None:
    calls.verify_secret.return_value = True

    await _authenticate(session)

    calls.hash_secret.assert_not_awaited()
    assert account.password_hash == "stored-hash"


async def test_authenticate_lookup_folds_case_and_loads_hash(session: MagicMock) -> None:
    await _authenticate(session)

    sql = _sql(_statement(session))
    assert "lower(users.username) = 'myuser'" in sql
    assert "users.password_hash" in sql


@pytest.mark.parametrize("stored", [True, False])
async def test_has_email(session: MagicMock, stored: bool) -> None:
    session.scalar.return_value = stored

    assert await has_email(cast(AsyncSession, session), 7) is stored
    sql = _sql(_statement(session))
    assert sql.startswith("SELECT users.email_hash IS NOT NULL AS anon_1")
    assert sql.endswith("WHERE users.id = 7")


@pytest.mark.parametrize("email_hash", ["hashed-email", None])
async def test_get_email_hash(session: MagicMock, email_hash: str | None) -> None:
    result: MagicMock = create_autospec(Result, instance=True)
    result.one_or_none.return_value = _EmailHashRow(id=7, email_hash=email_hash)
    session.execute.return_value = result

    assert await get_email_hash(cast(AsyncSession, session), "MYUSER") == (7, email_hash)
    assert session.execute.await_args is not None
    sql = _sql(session.execute.await_args.args[0])
    assert sql.startswith("SELECT users.id, users.email_hash")
    assert sql.endswith("WHERE lower(users.username) = 'myuser'")


async def test_get_email_hash_unknown_user(session: MagicMock) -> None:
    result: MagicMock = create_autospec(Result, instance=True)
    result.one_or_none.return_value = None
    session.execute.return_value = result

    assert await get_email_hash(cast(AsyncSession, session), "MyUser") is None


@pytest.mark.parametrize("username", ["", "my\x00user", "-myuser"])
async def test_get_email_hash_not_a_username(session: MagicMock, username: str) -> None:
    assert await get_email_hash(cast(AsyncSession, session), username) is None
    session.execute.assert_not_awaited()


async def _find_by_email(
    session: MagicMock, *, username: str = "MyUser", email: str = "  Me@Example.COM "
) -> User | None:
    return await find_user_by_email(cast(AsyncSession, session), username=username, email=email)


@pytest.fixture
def email_account(session: MagicMock) -> User:
    user = User(username="MyUser", password_hash="stored-hash", email_hash="stored-email-hash")
    session.scalar.return_value = user
    return user


async def test_find_user_by_email_match(
    session: MagicMock, calls: Calls, email_account: User
) -> None:
    calls.verify_secret.return_value = True

    assert await _find_by_email(session) is email_account
    calls.verify_secret.assert_awaited_once_with(
        secret="me@example.com", hashed="stored-email-hash"
    )
    sql = _sql(_statement(session))
    assert "lower(users.username) = 'myuser'" in sql
    assert "users.email_hash" in sql


async def test_find_user_by_email_wrong_email(
    session: MagicMock, calls: Calls, email_account: User
) -> None:
    assert await _find_by_email(session) is None
    calls.verify_secret.assert_awaited_once_with(
        secret="me@example.com", hashed="stored-email-hash"
    )


async def test_find_user_by_email_no_hash(
    session: MagicMock, calls: Calls, email_account: User
) -> None:
    # also the deleted-user case: deletion clears the hash
    email_account.email_hash = None
    calls.verify_secret.return_value = True

    assert await _find_by_email(session) is None
    calls.verify_secret.assert_awaited_once_with(secret="me@example.com", hashed=_DUMMY_HASH)


async def test_find_user_by_email_unknown_user(session: MagicMock, calls: Calls) -> None:
    calls.verify_secret.return_value = True

    assert await _find_by_email(session) is None
    calls.verify_secret.assert_awaited_once_with(secret="me@example.com", hashed=_DUMMY_HASH)


async def test_find_user_by_email_nul_username(session: MagicMock, calls: Calls) -> None:
    assert await _find_by_email(session, username="a\x00b") is None
    session.scalar.assert_not_awaited()
    calls.verify_secret.assert_awaited_once_with(secret="me@example.com", hashed=_DUMMY_HASH)


def _viewer_results(
    session: MagicMock,
    user: _ViewerUserRow | None,
    ban: _ViewerBanRow | None = None,
) -> None:
    user_result: MagicMock = create_autospec(Result, instance=True)
    user_result.one_or_none.return_value = user
    ban_result: MagicMock = create_autospec(Result, instance=True)
    ban_result.one_or_none.return_value = ban
    session.execute.side_effect = [user_result, ban_result]


def _executed(session: MagicMock) -> list[Any]:
    return [call.args[0] for call in session.execute.await_args_list]


async def test_load_viewer(session: MagicMock, calls: Calls) -> None:
    _viewer_results(session, _ViewerUserRow(is_admin=True), _ViewerBanRow(3, None))
    calls.list_user_grants.return_value = frozenset({"post.lock"})

    viewer = await load_viewer(cast(AsyncSession, session), 7, NOW)

    assert viewer == Viewer(
        id=7,
        username="MyUser",
        is_admin=True,
        grants=frozenset({"post.lock"}),
        ban=ViewerBan(id=3, expires_at=None),
    )
    calls.list_user_grants.assert_awaited_once_with(session, 7)


async def test_load_viewer_missing_user(session: MagicMock, calls: Calls) -> None:
    _viewer_results(session, None)

    assert await load_viewer(cast(AsyncSession, session), 7, NOW) is None
    assert session.execute.await_count == 1
    calls.list_user_grants.assert_not_awaited()


async def test_load_viewer_deleted_user(session: MagicMock, calls: Calls) -> None:
    _viewer_results(session, _ViewerUserRow(deleted_at=NOW))

    assert await load_viewer(cast(AsyncSession, session), 7, NOW) is None
    assert session.execute.await_count == 1
    calls.list_user_grants.assert_not_awaited()


async def test_load_viewer_no_ban(session: MagicMock, calls: Calls) -> None:
    _viewer_results(session, _ViewerUserRow())

    viewer = await load_viewer(cast(AsyncSession, session), 7, NOW)

    assert viewer is not None
    assert viewer.ban is None
    assert viewer.grants == frozenset()


async def test_load_viewer_theme(session: MagicMock, calls: Calls) -> None:
    _viewer_results(session, _ViewerUserRow(theme="dark"))

    viewer = await load_viewer(cast(AsyncSession, session), 7, NOW)

    assert viewer is not None
    assert viewer.preferences.theme is Theme.DARK


async def test_load_viewer_no_preferences_row(session: MagicMock, calls: Calls) -> None:
    _viewer_results(session, _ViewerUserRow())

    viewer = await load_viewer(cast(AsyncSession, session), 7, NOW)

    assert viewer is not None
    assert viewer.preferences == Preferences(
        theme=Theme.SYSTEM, page_width=PageWidth.NARROW, collapse_old_comments=True
    )


async def test_load_viewer_unknown_theme(session: MagicMock, calls: Calls) -> None:
    _viewer_results(session, _ViewerUserRow(theme="retired"))

    viewer = await load_viewer(cast(AsyncSession, session), 7, NOW)

    assert viewer is not None
    assert viewer.preferences.theme is Theme.SYSTEM


async def test_load_viewer_page_width(session: MagicMock, calls: Calls) -> None:
    _viewer_results(session, _ViewerUserRow(page_width="full"))

    viewer = await load_viewer(cast(AsyncSession, session), 7, NOW)

    assert viewer is not None
    assert viewer.preferences.page_width is PageWidth.FULL


async def test_load_viewer_unknown_page_width(session: MagicMock, calls: Calls) -> None:
    _viewer_results(session, _ViewerUserRow(page_width="huge"))

    viewer = await load_viewer(cast(AsyncSession, session), 7, NOW)

    assert viewer is not None
    assert viewer.preferences.page_width is PageWidth.NARROW


async def test_load_viewer_collapse_old_comments(session: MagicMock, calls: Calls) -> None:
    _viewer_results(session, _ViewerUserRow(collapse_old_comments=False))

    viewer = await load_viewer(cast(AsyncSession, session), 7, NOW)

    assert viewer is not None
    assert viewer.preferences.collapse_old_comments is False


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (
            _ViewerUserRow(home_sort="new", home_period="7d"),
            ListingView(PostSort.NEW, ListingPeriod.WEEK),
        ),
        # no preferences row
        (_ViewerUserRow(), ListingView()),
        # a value no longer offered falls back alone
        (
            _ViewerUserRow(home_sort="votes", home_period="7d"),
            ListingView(PostSort.ACTIVITY, ListingPeriod.WEEK),
        ),
        (
            _ViewerUserRow(home_sort="new", home_period="1y"),
            ListingView(PostSort.NEW, ListingPeriod.ALL),
        ),
    ],
)
async def test_load_viewer_home_view(
    session: MagicMock, calls: Calls, row: _ViewerUserRow, expected: ListingView
) -> None:
    _viewer_results(session, row)

    viewer = await load_viewer(cast(AsyncSession, session), 7, NOW)

    assert viewer is not None
    assert viewer.preferences.home_view == expected


async def test_load_viewer_outer_joins_preferences(session: MagicMock, calls: Calls) -> None:
    _viewer_results(session, _ViewerUserRow())

    await load_viewer(cast(AsyncSession, session), 7, NOW)

    assert "LEFT OUTER JOIN user_preferences ON users.id = user_preferences.user_id" in _sql(
        _executed(session)[0]
    )


async def test_load_viewer_selects_columns_not_entities(session: MagicMock, calls: Calls) -> None:
    _viewer_results(session, _ViewerUserRow())

    await load_viewer(cast(AsyncSession, session), 7, NOW)

    assert [
        [description["name"] for description in statement.column_descriptions]
        for statement in _executed(session)
    ] == [
        [
            "id",
            "username",
            "is_admin",
            "deleted_at",
            "theme",
            "page_width",
            "collapse_old_comments",
            "home_sort",
            "home_period",
        ],
        ["id", "expires_at"],
    ]


async def test_load_viewer_selects_user_by_id(session: MagicMock, calls: Calls) -> None:
    _viewer_results(session, _ViewerUserRow())

    await load_viewer(cast(AsyncSession, session), 7, NOW)

    assert _sql(_executed(session)[0]).endswith("WHERE users.id = 7")


async def test_load_viewer_active_ban_filter(session: MagicMock, calls: Calls) -> None:
    _viewer_results(session, _ViewerUserRow())

    await load_viewer(cast(AsyncSession, session), 7, NOW)

    statement = _executed(session)[1]
    sql = str(statement.compile())
    assert "bans.user_id = :user_id_1" in sql
    assert "bans.lifted_at IS NULL" in sql
    assert "bans.expires_at IS NULL OR bans.expires_at > :expires_at_1" in sql
    assert _params(statement)["user_id_1"] == 7
    assert _params(statement)["expires_at_1"] == NOW
