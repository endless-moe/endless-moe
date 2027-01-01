from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import MagicMock, create_autospec

import pytest

# asyncpg doesn't include py.typed
from asyncpg.exceptions import (  # type: ignore[import-untyped]
    ForeignKeyViolationError,
    UniqueViolationError,
)
from sqlalchemy.engine import Result
from sqlalchemy.exc import IntegrityError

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
    lock_undeleted_user,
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
from tests.unit.builders import make_user
from tests.unit.data.statements import executed, params, sql
from tests.unit.mocks import patch_calls, unique_violation

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


class _ViewerUserRow(NamedTuple):
    id: int = 7
    username: str = "MyUser"
    is_admin: bool = False
    deleted_at: datetime | None = None
    # these are all None if the user doesn't have a preferences row
    theme: str | None = None
    page_width: str | None = None
    collapse_old_comments: bool | None = None
    home_sort: str | None = None
    home_period: str | None = None


class _ViewerBanRow(NamedTuple):
    id: int
    expires_at: datetime | None


class _EmailHashRow(NamedTuple):
    id: int
    email_hash: str | None


def _integrity_error(cause: Exception) -> IntegrityError:
    # SQLAlchemy's asyncpg dialect puts the driver's exception at .orig.__cause__
    wrapper = Exception("wrapped by the asyncpg dialect")
    wrapper.__cause__ = cause
    return IntegrityError("INSERT ...", {}, wrapper)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        users,
        "insert_with_slug",
        "hash_secret",
        "verify_secret",
        "needs_rehash",
        "list_user_grants",
    )
    calls.insert_with_slug.return_value = make_user(id=7, username="MyUser", password_hash="x")
    calls.hash_secret.return_value = "new-hash"
    calls.verify_secret.return_value = False
    calls.needs_rehash.return_value = False
    calls.list_user_grants.return_value = frozenset()
    return calls


@pytest.fixture
def session(session: MagicMock) -> MagicMock:
    # without this, every lookup would find a MagicMock
    session.scalar.return_value = None
    session.get.return_value = None
    return session


async def _create(session: MagicMock, username: str = "MyUser") -> User:
    return await create_user(session, username=username, password_hash="x")


def test_lookup_folds_case_on_both_sides() -> None:
    # has to match the expression of the index on lower(username) to use it
    assert sql(_by_username("MyUser"), literal_binds=True) == "lower(users.username) = 'myuser'"


def test_constraint_read_from_driver_exception() -> None:
    assert _violated_constraint(unique_violation("uq_somewhere")) == "uq_somewhere"


def test_no_constraint_name() -> None:
    assert _violated_constraint(_integrity_error(Exception("no constraint"))) is None


def test_no_wrapped_cause() -> None:
    assert _violated_constraint(IntegrityError("INSERT ...", {}, Exception("bare"))) is None


def test_non_string_constraint_name() -> None:
    cause = UniqueViolationError("dup")
    cause.constraint_name = object()

    assert _violated_constraint(_integrity_error(cause)) is None


@pytest.mark.parametrize(("found", "taken"), [(None, False), (1, True)])
async def test_username_is_taken(session: MagicMock, found: int | None, taken: bool) -> None:
    session.scalar.return_value = found

    assert await username_is_taken(session, "MyUser") is taken


async def test_username_is_taken_folds_case_in_sql(session: MagicMock) -> None:
    await username_is_taken(session, "MyUser")

    # checks the parameters because literal_binds can't render the hash's bytes
    assert "lower(users.username) = " in sql(session.scalar.await_args.args[0])
    assert "myuser" in params(session.scalar.await_args.args[0]).values()


@pytest.mark.parametrize("username", ["admin", "ADMIN"])
async def test_username_is_taken_reserved(session: MagicMock, username: str) -> None:
    session.scalar.return_value = True

    assert await username_is_taken(session, username)

    # one query checks both users and reserved names
    session.scalar.assert_awaited_once()
    compiled = sql(session.scalar.await_args.args[0])
    assert "SELECT (EXISTS (SELECT users.id" in compiled
    assert " OR (EXISTS (SELECT reserved_usernames.name_hash" in compiled
    assert "reserved_usernames.name_hash = " in compiled
    assert username_hash("admin") in params(session.scalar.await_args.args[0]).values()


async def test_create_returns_new_row(session: MagicMock, calls: SimpleNamespace) -> None:
    assert await _create(session) is calls.insert_with_slug.return_value
    calls.insert_with_slug.assert_awaited_once_with(
        session, User, username="MyUser", password_hash="x"
    )


async def test_create_taken_name_skips_insert(session: MagicMock, calls: SimpleNamespace) -> None:
    session.scalar.return_value = 1

    with pytest.raises(UsernameTaken) as raised:
        await _create(session)

    assert raised.value.username == "MyUser"
    assert str(raised.value) == "The username MyUser is already taken."
    calls.insert_with_slug.assert_not_awaited()


async def test_create_race_on_index_raises_taken(
    session: MagicMock, calls: SimpleNamespace
) -> None:
    violation = unique_violation(USERNAME_UNIQUE_INDEX)
    calls.insert_with_slug.side_effect = violation

    with pytest.raises(UsernameTaken) as raised:
        await _create(session)

    assert raised.value.username == "MyUser"
    assert raised.value.__cause__ is violation


@pytest.mark.parametrize(
    "violation",
    [
        unique_violation("uq_users_something_else"),
        _integrity_error(ForeignKeyViolationError("fk")),
    ],
)
async def test_create_other_integrity_errors_propagate(
    session: MagicMock, calls: SimpleNamespace, violation: IntegrityError
) -> None:
    calls.insert_with_slug.side_effect = violation

    with pytest.raises(IntegrityError) as raised:
        await _create(session)

    assert raised.value is violation


async def test_create_invalid_username_skips_db(session: MagicMock, calls: SimpleNamespace) -> None:
    with pytest.raises(ValueError):
        await _create(session, username="my user")

    session.scalar.assert_not_awaited()
    calls.insert_with_slug.assert_not_awaited()


def test_unique_index_name_matches_model() -> None:
    # if these differ, registering a taken username is a 500
    assert USERNAME_UNIQUE_INDEX in {i.name for i in Base.metadata.tables["users"].indexes}


async def test_get_user(session: MagicMock) -> None:
    user = make_user(username="someone", password_hash="x")
    session.get.return_value = user

    assert await get_user(session, 7) is user
    session.get.assert_awaited_once_with(User, 7)


async def test_get_user_by_username_folds_case(session: MagicMock) -> None:
    user = make_user(username="MyUser", password_hash="x")
    session.scalar.return_value = user

    assert await get_user_by_username(session, "MYUSER") is user
    statement = session.scalar.await_args.args[0]
    assert "lower(users.username) = 'myuser'" in sql(statement, literal_binds=True)
    assert "populate_existing" not in statement.get_execution_options()


@pytest.mark.parametrize("lookup", [get_user_by_username, lock_user_by_username, get_email_hash])
@pytest.mark.parametrize("username", ["", "x", "my\x00user", "-myuser", "a" * 26])
async def test_lookup_not_a_username(
    session: MagicMock, lookup: Callable[..., Awaitable[object]], username: str
) -> None:
    assert await lookup(session, username) is None
    session.scalar.assert_not_awaited()
    session.execute.assert_not_awaited()


async def test_get_users_by_usernames_folds_case(session: MagicMock) -> None:
    users = [make_user(username="MyUser"), make_user(username="Other")]
    session.scalars.return_value = users

    assert await get_users_by_usernames(session, ["MYUSER", "other"]) == users

    compiled = sql(session.scalars.await_args.args[0], literal_binds=True)
    assert "WHERE lower(users.username) IN ('myuser', 'other')" in compiled


async def test_get_users_by_usernames_drops_invalid_names(session: MagicMock) -> None:
    session.scalars.return_value = []

    await get_users_by_usernames(session, ["", "x", "my\x00user", "-myuser", "a" * 26, "MyUser"])

    assert "IN ('myuser')" in sql(session.scalars.await_args.args[0], literal_binds=True)


async def test_get_users_by_usernames_excludes_deleted(session: MagicMock) -> None:
    session.scalars.return_value = []

    await get_users_by_usernames(session, ["MyUser"])

    compiled = sql(session.scalars.await_args.args[0], literal_binds=True)
    # deleted users have a NULL username, so this never matches them
    assert compiled.endswith("FROM users WHERE lower(users.username) IN ('myuser')")


@pytest.mark.parametrize("usernames", [[], ["", "x", "my\x00user"]])
async def test_get_users_by_usernames_no_valid_names(
    session: MagicMock, usernames: list[str]
) -> None:
    assert await get_users_by_usernames(session, usernames) == []
    session.scalars.assert_not_awaited()


async def test_lock_user_for_update(session: MagicMock) -> None:
    user = make_user(id=7, username="MyUser")
    result: MagicMock = create_autospec(Result, instance=True)
    result.scalar_one.return_value = user
    session.execute.return_value = result

    assert await lock_user(session, 7) is user

    statement = executed(session)
    compiled = sql(statement, literal_binds=True)
    assert "users.id = 7" in compiled
    assert compiled.endswith("FOR UPDATE")
    assert statement.get_execution_options()["populate_existing"] is True
    assert "users.email_hash" not in compiled


async def test_lock_user_with_email_hash(session: MagicMock) -> None:
    user = make_user(id=7, username="MyUser")
    result: MagicMock = create_autospec(Result, instance=True)
    result.scalar_one.return_value = user
    session.execute.return_value = result

    assert await lock_user(session, 7, with_email_hash=True) is user

    statement = executed(session)
    compiled = sql(statement, literal_binds=True)
    assert "users.email_hash" in compiled
    assert compiled.endswith("FOR UPDATE")


@pytest.mark.parametrize(("found", "locked"), [(7, True), (None, False)], ids=["found", "deleted"])
async def test_lock_undeleted_user(session: MagicMock, found: int | None, locked: bool) -> None:
    session.scalar.return_value = found

    assert await lock_undeleted_user(session, 7) is locked

    compiled = sql(session.scalar.await_args.args[0], literal_binds=True)
    assert "WHERE users.id = 7 AND users.deleted_at IS NULL" in compiled
    assert compiled.endswith("FOR KEY SHARE")


async def test_lock_user_by_username_for_update(session: MagicMock) -> None:
    user = make_user(id=7, username="MyUser")
    session.scalar.return_value = user

    assert await lock_user_by_username(session, "MYUSER") is user

    statement = session.scalar.await_args.args[0]
    compiled = sql(statement, literal_binds=True)
    assert "lower(users.username) = 'myuser'" in compiled
    assert compiled.endswith("FOR UPDATE")
    assert statement.get_execution_options()["populate_existing"] is True


@pytest.mark.parametrize(
    "password",
    [
        "a" * PASSWORD_MIN_LENGTH,
        "pass word",
        "\u00e9" * 512,
        "\ufb01" * (PASSWORD_MIN_LENGTH // 2),  # ligature, half the length before normalizing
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
        "\ufdfa" * 40,  # under the byte limit before normalizing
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
    return await authenticate(session, username="MyUser", password=password)


@pytest.fixture
def account(session: MagicMock) -> User:
    user = make_user(username="MyUser", password_hash="stored-hash")
    session.scalar.return_value = user
    return user


def test_dummy_hash_uses_current_parameters() -> None:
    # with cheaper parameters, unknown usernames would answer faster and reveal which ones exist
    assert not needs_rehash(_DUMMY_HASH)


async def test_authenticate_correct_password(
    session: MagicMock, calls: SimpleNamespace, account: User
) -> None:
    calls.verify_secret.return_value = True

    assert await _authenticate(session) is account
    calls.verify_secret.assert_awaited_once_with(secret="mai waifu", hashed="stored-hash")
    # only outdated hashes are replaced
    calls.hash_secret.assert_not_awaited()
    assert account.password_hash == "stored-hash"


async def test_authenticate_wrong_password(
    session: MagicMock, calls: SimpleNamespace, account: User
) -> None:
    assert await _authenticate(session, "wrong password") is None
    calls.needs_rehash.assert_not_called()
    assert account.password_hash == "stored-hash"


async def test_authenticate_unknown_user_verifies_dummy(
    session: MagicMock, calls: SimpleNamespace
) -> None:
    # without this, a faster answer would reveal that the username doesn't exist
    assert await _authenticate(session) is None
    calls.verify_secret.assert_awaited_once_with(secret="mai waifu", hashed=_DUMMY_HASH)


async def test_authenticate_deleted_user_verifies_dummy(
    session: MagicMock, calls: SimpleNamespace, account: User
) -> None:
    account.password_hash = None

    assert await _authenticate(session) is None
    calls.verify_secret.assert_awaited_once_with(secret="mai waifu", hashed=_DUMMY_HASH)


async def test_authenticate_nul_username_verifies_dummy(
    session: MagicMock, calls: SimpleNamespace
) -> None:
    user = await authenticate(session, username="a\x00b", password="mai waifu")

    assert user is None
    session.scalar.assert_not_awaited()
    calls.verify_secret.assert_awaited_once_with(secret="mai waifu", hashed=_DUMMY_HASH)


async def test_authenticate_rehashes_outdated(
    session: MagicMock, calls: SimpleNamespace, account: User
) -> None:
    calls.verify_secret.return_value = True
    calls.needs_rehash.return_value = True

    await _authenticate(session)

    calls.needs_rehash.assert_called_once_with("stored-hash")
    calls.hash_secret.assert_awaited_once_with("mai waifu")
    assert account.password_hash == "new-hash"


async def test_authenticate_lookup_folds_case_and_loads_hash(session: MagicMock) -> None:
    await _authenticate(session)

    compiled = sql(session.scalar.await_args.args[0], literal_binds=True)
    assert "lower(users.username) = 'myuser'" in compiled
    assert "users.password_hash" in compiled


@pytest.mark.parametrize("stored", [True, False])
async def test_has_email(session: MagicMock, stored: bool) -> None:
    session.scalar.return_value = stored

    assert await has_email(session, 7) is stored
    compiled = sql(session.scalar.await_args.args[0], literal_binds=True)
    assert compiled.startswith("SELECT users.email_hash IS NOT NULL AS anon_1")
    assert compiled.endswith("WHERE users.id = 7")


@pytest.mark.parametrize("email_hash", ["hashed-email", None])
async def test_get_email_hash(session: MagicMock, email_hash: str | None) -> None:
    result: MagicMock = create_autospec(Result, instance=True)
    result.one_or_none.return_value = _EmailHashRow(id=7, email_hash=email_hash)
    session.execute.return_value = result

    assert await get_email_hash(session, "MYUSER") == (7, email_hash)
    compiled = sql(executed(session), literal_binds=True)
    assert compiled.startswith("SELECT users.id, users.email_hash")
    assert compiled.endswith("WHERE lower(users.username) = 'myuser'")


async def test_get_email_hash_unknown_user(session: MagicMock) -> None:
    result: MagicMock = create_autospec(Result, instance=True)
    result.one_or_none.return_value = None
    session.execute.return_value = result

    assert await get_email_hash(session, "MyUser") is None


async def _find_by_email(
    session: MagicMock, *, username: str = "MyUser", email: str = "  Me@Example.COM "
) -> User | None:
    return await find_user_by_email(session, username=username, email=email)


@pytest.fixture
def email_account(session: MagicMock) -> User:
    user = make_user(username="MyUser", password_hash="stored-hash", email_hash="stored-email-hash")
    session.scalar.return_value = user
    return user


async def test_find_user_by_email_match(
    session: MagicMock, calls: SimpleNamespace, email_account: User
) -> None:
    calls.verify_secret.return_value = True

    assert await _find_by_email(session) is email_account
    calls.verify_secret.assert_awaited_once_with(
        secret="me@example.com", hashed="stored-email-hash"
    )
    compiled = sql(session.scalar.await_args.args[0], literal_binds=True)
    assert "lower(users.username) = 'myuser'" in compiled
    assert "users.email_hash" in compiled


async def test_find_user_by_email_wrong_email(
    session: MagicMock, calls: SimpleNamespace, email_account: User
) -> None:
    assert await _find_by_email(session) is None
    calls.verify_secret.assert_awaited_once_with(
        secret="me@example.com", hashed="stored-email-hash"
    )


async def test_find_user_by_email_no_hash(
    session: MagicMock, calls: SimpleNamespace, email_account: User
) -> None:
    # deleted users don't have one either
    email_account.email_hash = None
    calls.verify_secret.return_value = True

    assert await _find_by_email(session) is None
    calls.verify_secret.assert_awaited_once_with(secret="me@example.com", hashed=_DUMMY_HASH)


async def test_find_user_by_email_unknown_user(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.verify_secret.return_value = True

    assert await _find_by_email(session) is None
    calls.verify_secret.assert_awaited_once_with(secret="me@example.com", hashed=_DUMMY_HASH)


async def test_find_user_by_email_nul_username(session: MagicMock, calls: SimpleNamespace) -> None:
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


async def test_load_viewer(session: MagicMock, calls: SimpleNamespace) -> None:
    _viewer_results(session, _ViewerUserRow(is_admin=True), _ViewerBanRow(3, None))
    calls.list_user_grants.return_value = frozenset({"post.lock"})

    viewer = await load_viewer(session, 7, NOW)

    assert viewer == Viewer(
        id=7,
        username="MyUser",
        is_admin=True,
        grants=frozenset({"post.lock"}),
        ban=ViewerBan(id=3, expires_at=None),
    )
    calls.list_user_grants.assert_awaited_once_with(session, 7)


@pytest.mark.parametrize("row", [None, _ViewerUserRow(deleted_at=NOW)])
async def test_load_viewer_missing_or_deleted_user(
    session: MagicMock, calls: SimpleNamespace, row: _ViewerUserRow | None
) -> None:
    _viewer_results(session, row)

    assert await load_viewer(session, 7, NOW) is None
    assert session.execute.await_count == 1
    calls.list_user_grants.assert_not_awaited()


async def test_load_viewer_no_ban(session: MagicMock, calls: SimpleNamespace) -> None:
    _viewer_results(session, _ViewerUserRow())

    viewer = await load_viewer(session, 7, NOW)

    assert viewer is not None
    assert viewer.ban is None
    assert viewer.grants == frozenset()


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        # doesn't have a preferences row
        (
            _ViewerUserRow(),
            Preferences(
                theme=Theme.SYSTEM, page_width=PageWidth.NARROW, collapse_old_comments=True
            ),
        ),
        (_ViewerUserRow(theme="dark"), Preferences(theme=Theme.DARK)),
        (_ViewerUserRow(page_width="full"), Preferences(page_width=PageWidth.FULL)),
        (_ViewerUserRow(collapse_old_comments=False), Preferences(collapse_old_comments=False)),
        # values that aren't offered anymore
        (_ViewerUserRow(theme="retired"), Preferences(theme=Theme.SYSTEM)),
        (_ViewerUserRow(page_width="huge"), Preferences(page_width=PageWidth.NARROW)),
    ],
)
async def test_load_viewer_preferences(
    session: MagicMock, calls: SimpleNamespace, row: _ViewerUserRow, expected: Preferences
) -> None:
    _viewer_results(session, row)

    viewer = await load_viewer(session, 7, NOW)

    assert viewer is not None
    assert viewer.preferences == expected


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (
            _ViewerUserRow(home_sort="new", home_period="7d"),
            ListingView(PostSort.NEW, ListingPeriod.WEEK),
        ),
        (
            _ViewerUserRow(home_sort="votes", home_period="7d"),
            ListingView(PostSort.VOTES, ListingPeriod.WEEK),
        ),
        # doesn't have a preferences row
        (_ViewerUserRow(), ListingView()),
        # only the value that isn't offered anymore falls back
        (
            _ViewerUserRow(home_sort="best", home_period="7d"),
            ListingView(PostSort.ACTIVITY, ListingPeriod.WEEK),
        ),
        (
            _ViewerUserRow(home_sort="new", home_period="1y"),
            ListingView(PostSort.NEW, ListingPeriod.ALL),
        ),
    ],
)
async def test_load_viewer_home_view(
    session: MagicMock, calls: SimpleNamespace, row: _ViewerUserRow, expected: ListingView
) -> None:
    _viewer_results(session, row)

    viewer = await load_viewer(session, 7, NOW)

    assert viewer is not None
    assert viewer.preferences.home_view == expected


async def test_load_viewer_outer_joins_preferences(
    session: MagicMock, calls: SimpleNamespace
) -> None:
    _viewer_results(session, _ViewerUserRow())

    await load_viewer(session, 7, NOW)

    assert "LEFT OUTER JOIN user_preferences ON users.id = user_preferences.user_id" in sql(
        executed(session, 0)
    )


async def test_load_viewer_selects_columns_not_entities(
    session: MagicMock, calls: SimpleNamespace
) -> None:
    _viewer_results(session, _ViewerUserRow())

    await load_viewer(session, 7, NOW)

    assert [
        [description["name"] for description in awaited.args[0].column_descriptions]
        for awaited in session.execute.await_args_list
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


async def test_load_viewer_selects_user_by_id(session: MagicMock, calls: SimpleNamespace) -> None:
    _viewer_results(session, _ViewerUserRow())

    await load_viewer(session, 7, NOW)

    assert sql(executed(session, 0), literal_binds=True).endswith("WHERE users.id = 7")


async def test_load_viewer_active_ban_filter(session: MagicMock, calls: SimpleNamespace) -> None:
    _viewer_results(session, _ViewerUserRow())

    await load_viewer(session, 7, NOW)

    statement = executed(session, 1)
    compiled = sql(statement)
    assert "bans.user_id = %(user_id_1)s::BIGINT" in compiled
    assert "bans.lifted_at IS NULL" in compiled
    assert (
        "bans.expires_at IS NULL OR bans.expires_at > %(expires_at_1)s::TIMESTAMP WITH TIME ZONE"
        in compiled
    )
    assert params(statement)["user_id_1"] == 7
    assert params(statement)["expires_at_1"] == NOW
