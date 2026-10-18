from typing import Any, cast

import pytest

# asyncpg doesn't include py.typed
from asyncpg.exceptions import (  # type: ignore[import-untyped]
    ForeignKeyViolationError,
    UniqueViolationError,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Insert

from endless_moe.lib.hashing import MAX_SECRET_BYTES, hash_secret, needs_rehash
from endless_moe.models import Base, User
from endless_moe.models.user import USERNAME_UNIQUE_INDEX
from endless_moe.services.users import (
    _DUMMY_HASH,
    PASSWORD_MIN_LENGTH,
    UsernameTaken,
    _by_username,
    _violated_constraint,
    authenticate,
    create_user,
    get_user,
    username_is_taken,
    validate_password,
)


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


class _Result:
    def __init__(self, row: object | None) -> None:
        self.row = row

    def scalar_one_or_none(self) -> object | None:
        return self.row


class FakeSession:
    """Answers lookups with `found`; inserts raise `on_insert` or return `created`."""

    def __init__(
        self,
        *,
        found: object = None,
        on_insert: Exception | None = None,
        created: User | None = None,
        rows: dict[int, User] | None = None,
    ) -> None:
        self.found = found
        self.on_insert = on_insert
        self.created = created
        self.rows = rows or {}
        self.statements: list[Any] = []

    async def scalar(self, statement: Any) -> object:
        self.statements.append(statement)
        return self.found

    async def execute(self, statement: Insert) -> _Result:
        self.statements.append(statement)
        if self.on_insert is not None:
            raise self.on_insert
        return _Result(self.created)

    async def get(self, model: type[User], ident: int) -> User | None:
        return self.rows.get(ident)

    @property
    def inserts(self) -> int:
        return sum(isinstance(s, Insert) for s in self.statements)


async def _create(session: FakeSession, username: str = "MyUser") -> User:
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


async def test_username_is_taken() -> None:
    assert await username_is_taken(cast(AsyncSession, FakeSession(found=1)), "MyUser")
    assert not await username_is_taken(cast(AsyncSession, FakeSession()), "MyUser")


async def test_username_is_taken_folds_case_in_sql() -> None:
    session = FakeSession()

    await username_is_taken(cast(AsyncSession, session), "MyUser")

    sql = _sql(session.statements[0])
    assert "lower(users.username) = 'myuser'" in sql


async def test_create_returns_new_row() -> None:
    created = User(username="MyUser", password_hash="x")
    session = FakeSession(created=created)

    assert await _create(session) is created
    assert session.inserts == 1


async def test_create_taken_name_skips_insert() -> None:
    session = FakeSession(found=1)

    with pytest.raises(UsernameTaken) as raised:
        await _create(session)

    assert raised.value.username == "MyUser"
    assert str(raised.value) == "The username MyUser is already taken."
    assert session.inserts == 0


async def test_create_race_on_index_raises_taken() -> None:
    violation = _unique_violation(USERNAME_UNIQUE_INDEX)
    session = FakeSession(on_insert=violation)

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
async def test_create_other_integrity_errors_propagate(violation: IntegrityError) -> None:
    session = FakeSession(on_insert=violation)

    with pytest.raises(IntegrityError) as raised:
        await _create(session)

    assert raised.value is violation


async def test_create_invalid_username_skips_db() -> None:
    session = FakeSession()

    with pytest.raises(ValueError):
        await _create(session, username="my user")

    assert session.statements == []


def test_unique_index_name_matches_model() -> None:
    # a rename on one side alone turns duplicate registrations into 500s
    assert USERNAME_UNIQUE_INDEX in {i.name for i in Base.metadata.tables["users"].indexes}


async def test_get_user() -> None:
    user = User(username="someone", password_hash="x")
    session = cast(AsyncSession, FakeSession(rows={7: user}))

    assert await get_user(session, 7) is user
    assert await get_user(session, 8) is None


@pytest.mark.parametrize(
    "password",
    [
        "a" * PASSWORD_MIN_LENGTH,
        "pass word",
        "é" * 512,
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
        "é" * 513,
        "password\ud800",
        "\ufdfa" * 40,  # under the byte limit until normalized
    ],
)
def test_validate_password_rejects(password: str) -> None:
    with pytest.raises(ValueError):
        validate_password(password)


async def _authenticate(user: User | None, password: str, username: str = "myuser") -> User | None:
    session = cast(AsyncSession, FakeSession(found=user))
    return await authenticate(session, username=username, password=password)


def test_dummy_hash_uses_current_parameters() -> None:
    # otherwise an unknown username verifies faster than a known one
    assert not needs_rehash(_DUMMY_HASH)


async def test_authenticate_correct_password() -> None:
    user = User(username="MyUser", password_hash=await hash_secret("mai waifu"))

    assert await _authenticate(user, "mai waifu") is user


async def test_authenticate_wrong_password() -> None:
    user = User(username="MyUser", password_hash=await hash_secret("mai waifu"))

    assert await _authenticate(user, "wrong password") is None


async def test_authenticate_unknown_user() -> None:
    assert await _authenticate(None, "mai waifu") is None


async def test_authenticate_normalizes_password() -> None:
    # fullwidth input verifies against the NFKC hash, as registration stored it
    user = User(username="MyUser", password_hash=await hash_secret("mai waifu"))

    assert await _authenticate(user, "\uff4dai waifu") is user


async def test_authenticate_rehashes_outdated(monkeypatch: pytest.MonkeyPatch) -> None:
    old_hash = await hash_secret("mai waifu")
    user = User(username="MyUser", password_hash=old_hash)
    monkeypatch.setattr("endless_moe.services.users.needs_rehash", lambda hashed: True)

    await _authenticate(user, "mai waifu")

    assert user.password_hash != old_hash


async def test_authenticate_lookup_folds_case_and_loads_hash() -> None:
    session = FakeSession()

    await authenticate(cast(AsyncSession, session), username="MyUser", password="x")

    sql = _sql(session.statements[0])
    assert "lower(users.username) = 'myuser'" in sql
    assert "users.password_hash" in sql
