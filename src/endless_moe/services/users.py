from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from endless_moe.db import insert_with_slug
from endless_moe.errors import NotFound
from endless_moe.lib.hashing import (
    MAX_SECRET_BYTES,
    hash_secret,
    needs_rehash,
    normalize_secret,
    verify_secret,
)
from endless_moe.lib.usernames import username_hash
from endless_moe.models.reserved_username import ReservedUsername
from endless_moe.models.user import USERNAME_UNIQUE_INDEX, User, validate_username

# NIST SP 800-63B floor without a second factor; no composition rules
PASSWORD_MIN_LENGTH = 8

# verified against when no user matches, so an unknown username costs the same as a wrong
# password; test_users checks it uses the current hashing parameters
_DUMMY_HASH = (
    "$argon2id$v=19$m=65536,t=3,p=4$co0lr39drATgbcNzn59xbg"
    "$ckvyyCKnLF2xim0mNMcbdisO8dtb4EqpDLC2i2Prdqc"
)


class UsernameTaken(Exception):
    def __init__(self, username: str) -> None:
        super().__init__(f"The username {username} is already taken.")
        self.username = username


class UserNotFound(NotFound):
    def __init__(self, username: str) -> None:
        super().__init__(f"no user named {username}")
        self.username = username


def validate_password(value: str) -> None:
    """Raise `ValueError` if `value` is too short, too long, or can't be hashed, once normalized."""
    value = normalize_secret(value)
    if len(value) < PASSWORD_MIN_LENGTH:
        raise ValueError(f"Passwords must be at least {PASSWORD_MIN_LENGTH} characters.")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        raise ValueError("Passwords must be valid Unicode text.") from None
    if size > MAX_SECRET_BYTES:
        raise ValueError(f"Passwords may not exceed {MAX_SECRET_BYTES} bytes.")


def prepare_credentials(username: str, password: str) -> tuple[str, str, dict[str, str]]:
    """
    Return `username` stripped, `password` normalized, and an error message per invalid field.

    Errors are keyed `username` and `password`. Only the username is stripped: passwords may
    start or end with spaces.
    """
    username = username.strip()
    password = normalize_secret(password)
    errors = {}
    try:
        validate_username(username)
    except ValueError as error:
        errors["username"] = str(error)
    try:
        validate_password(password)
    except ValueError as error:
        errors["password"] = str(error)
    return username, password, errors


def _by_username(username: str) -> ColumnElement[bool]:
    # must match the unique index expression, or lookups miss case variants and skip the index
    return func.lower(User.username) == username.lower()


def _violated_constraint(error: IntegrityError) -> str | None:
    # asyncpg's exception is at .orig.__cause__; .orig is the dialect wrapper, no constraint_name
    cause = getattr(error.orig, "__cause__", None)
    name = getattr(cause, "constraint_name", None)
    return name if isinstance(name, str) else None


async def username_is_taken(session: AsyncSession, username: str) -> bool:
    """
    Return whether a user holds `username`, case-insensitively, or it is reserved.

    Reserved names are deleted users' and those an admin reserved (`reserved_usernames`).
    Advisory only; can race.
    """
    query = select(
        or_(
            select(User.id).where(_by_username(username)).exists(),
            select(ReservedUsername.name_hash)
            .where(ReservedUsername.name_hash == username_hash(username))
            .exists(),
        )
    )
    return bool(await session.scalar(query))


async def create_user(session: AsyncSession, *, username: str, password_hash: str) -> User:
    """
    Create a user, raising `UsernameTaken` if the name is in use.

    The pre-check handles the common case; the unique index is the authority and catches
    concurrent registrations that both pass it.
    """
    validate_username(username)

    if await username_is_taken(session, username):
        raise UsernameTaken(username)

    try:
        return await insert_with_slug(session, User, username=username, password_hash=password_hash)
    except IntegrityError as error:
        # only the username index; other constraint violations must surface as-is
        if _violated_constraint(error) == USERNAME_UNIQUE_INDEX:
            raise UsernameTaken(username) from error
        raise


async def get_user(session: AsyncSession, user_id: int) -> User | None:
    return await session.get(User, user_id)


async def get_user_by_username(session: AsyncSession, username: str) -> User | None:
    """Return the user named `username`, case-insensitively."""
    # skips the query for input no username matches, including NUL, which Postgres rejects
    # in text parameters
    try:
        validate_username(username)
    except ValueError:
        return None
    return await session.scalar(select(User).where(_by_username(username)))


async def lock_user(session: AsyncSession, user_id: int) -> User:
    """Return user `user_id`, locked `FOR UPDATE` until the transaction ends, reloaded."""
    query = (
        select(User)
        .where(User.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await session.execute(query)).scalar_one()


async def lock_user_by_username(session: AsyncSession, username: str) -> User | None:
    """As `get_user_by_username`, locked `FOR UPDATE` until the transaction ends, reloaded."""
    # as in get_user_by_username
    try:
        validate_username(username)
    except ValueError:
        return None
    query = (
        select(User)
        .where(_by_username(username))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return await session.scalar(query)


async def authenticate(session: AsyncSession, *, username: str, password: str) -> User | None:
    """
    Return the user `username` and `password` identify, or `None`.

    On success, rehashes the password if the hashing parameters changed; the caller commits.
    """
    user: User | None = None
    # Postgres rejects NUL in text parameters, and no stored username contains one
    if "\x00" not in username:
        user = await session.scalar(
            select(User).where(_by_username(username)).options(undefer(User.password_hash))
        )
    # a deleted user has no password hash (and no username, so the query can't find one)
    if user is None or user.password_hash is None:
        await verify_secret(secret=password, hashed=_DUMMY_HASH)
        return None
    if not await verify_secret(secret=password, hashed=user.password_hash):
        return None
    if needs_rehash(user.password_hash):
        user.password_hash = await hash_secret(password)
    return user
