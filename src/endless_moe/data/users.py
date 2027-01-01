from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Row, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from endless_moe.data.user_grants import list_user_grants
from endless_moe.db import insert_with_slug
from endless_moe.errors import NotFound
from endless_moe.lib.emails import normalize_email
from endless_moe.lib.hashing import (
    MAX_SECRET_BYTES,
    hash_secret,
    needs_rehash,
    normalize_secret,
    verify_secret,
)
from endless_moe.lib.usernames import username_hash
from endless_moe.models.ban import Ban
from endless_moe.models.listing import ListingPeriod, PostSort
from endless_moe.models.reserved_username import ReservedUsername
from endless_moe.models.user import USERNAME_UNIQUE_INDEX, User, validate_username
from endless_moe.models.user_preferences import PageWidth, Theme, UserPreferences
from endless_moe.models.viewer import Preferences, Viewer, ViewerBan

# the minimum in NIST SP 800-63B revision 3. revision 4 raised it to 15 without a second factor.
# both advise against rules like requiring digits or symbols
PASSWORD_MIN_LENGTH = 8

# verified when there's no real hash to check. otherwise an unknown username would fail faster than
# a wrong password and the timing would reveal which usernames exist. it has to use the current
# hashing parameters to take the same time, which test_users checks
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
    """Raise `ValueError` if a password is too short, too long or can't be encoded for hashing."""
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
    Strip the username, normalize the password and validate both.

    The returned dict maps form fields to error messages. The password isn't stripped because
    passwords may start or end with spaces.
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
    # has to match the unique index's expression. any other one can't use the index and might miss
    # names written in a different case
    return func.lower(User.username) == username.lower()


def _violated_constraint(error: IntegrityError) -> str | None:
    # asyncpg's exception is at .orig.__cause__. .orig is SQLAlchemy's wrapper around it, which
    # doesn't have constraint_name
    cause = getattr(error.orig, "__cause__", None)
    name = getattr(cause, "constraint_name", None)
    return name if isinstance(name, str) else None


async def username_is_taken(session: AsyncSession, username: str) -> bool:
    """
    Check whether a username is in use or reserved, ignoring case.

    The names of deleted users are reserved and admins can reserve others. Someone else can still
    take the name between this check and creating the user.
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
    Create a user. Raises `UsernameTaken` if the name is in use or reserved.

    Two registrations at once can both pass the check for a taken name. The unique index stops the
    second one.
    """
    validate_username(username)

    if await username_is_taken(session, username):
        raise UsernameTaken(username)

    try:
        return await insert_with_slug(session, User, username=username, password_hash=password_hash)
    except IntegrityError as error:
        if _violated_constraint(error) == USERNAME_UNIQUE_INDEX:
            raise UsernameTaken(username) from error
        raise


async def get_user(session: AsyncSession, user_id: int) -> User | None:
    return await session.get(User, user_id)


async def get_user_by_username(session: AsyncSession, username: str) -> User | None:
    """Get a user by name, ignoring case. Deleted users aren't found because they have no name."""
    # skip the query when the input can't be a username. Postgres rejects text containing NUL
    try:
        validate_username(username)
    except ValueError:
        return None
    return await session.scalar(select(User).where(_by_username(username)))


async def get_users_by_usernames(session: AsyncSession, usernames: list[str]) -> list[User]:
    """
    Get users by name, ignoring case. They come in any order.

    Unknown names are skipped. Deleted users aren't found because they have no name.
    """
    # leave out input that can't be a username. Postgres rejects text containing NUL
    names = []
    for username in usernames:
        try:
            validate_username(username)
        except ValueError:
            continue
        names.append(username.lower())
    if not names:
        return []
    return list(await session.scalars(select(User).where(func.lower(User.username).in_(names))))


# each of these columns has the same name as a `Preferences` field
_PREFERENCE_COLUMNS = [
    column for column in UserPreferences.__table__.columns if column.name != "user_id"
]


def _preferences(row: Row[Any]) -> Preferences:
    """
    Build `Preferences` from a row with the preference columns.

    A column gets its default if it's None or its value isn't offered anymore. Every column is None
    if the user has no preferences row.
    """
    default = Preferences()
    return Preferences(
        theme=Theme(row.theme) if row.theme in Theme else default.theme,
        page_width=(
            PageWidth(row.page_width) if row.page_width in PageWidth else default.page_width
        ),
        collapse_old_comments=(
            default.collapse_old_comments
            if row.collapse_old_comments is None
            else row.collapse_old_comments
        ),
        home_sort=PostSort(row.home_sort) if row.home_sort in PostSort else default.home_sort,
        home_period=(
            ListingPeriod(row.home_period)
            if row.home_period in ListingPeriod
            else default.home_period
        ),
    )


async def load_viewer(session: AsyncSession, user_id: int, now: datetime) -> Viewer | None:
    """
    Build the `Viewer` for a user. None if they don't exist or are deleted.

    `ban` is only set if the ban is active at `now`. This selects columns instead of models so that
    the session doesn't hold a `User` for the viewer.
    """
    user = (
        await session.execute(
            select(
                User.id,
                User.username,
                User.is_admin,
                User.deleted_at,
                *_PREFERENCE_COLUMNS,
            )
            .outerjoin(UserPreferences, User.id == UserPreferences.user_id)
            .where(User.id == user_id)
        )
    ).one_or_none()
    if user is None or user.deleted_at is not None:
        return None
    # has to match the same bans as `Ban.active_at`
    ban = (
        await session.execute(
            select(Ban.id, Ban.expires_at).where(
                Ban.user_id == user_id,
                Ban.lifted_at.is_(None),
                or_(Ban.expires_at.is_(None), Ban.expires_at > now),
            )
        )
    ).one_or_none()
    return Viewer(
        id=user.id,
        username=user.username,
        is_admin=user.is_admin,
        grants=await list_user_grants(session, user_id),
        ban=None if ban is None else ViewerBan(id=ban.id, expires_at=ban.expires_at),
        preferences=_preferences(user),
    )


async def lock_user(session: AsyncSession, user_id: int, *, with_email_hash: bool = False) -> User:
    """
    Get a user and lock the row until the transaction ends.

    The values are read again even if the session already had the user. `email_hash` is only loaded
    with `with_email_hash`.
    """
    query = (
        select(User)
        .where(User.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if with_email_hash:
        query = query.options(undefer(User.email_hash))
    return (await session.execute(query)).scalar_one()


async def lock_undeleted_user(session: AsyncSession, user_id: int) -> bool:
    """
    Keep a user from being deleted until the transaction ends. False if they already were.

    This waits for a deletion that's in progress. Several transactions can hold this lock at once,
    but `lock_user` has to wait for all of them.
    """
    query = (
        select(User.id)
        .where(User.id == user_id, User.deleted_at.is_(None))
        .with_for_update(read=True, key_share=True)
    )
    return await session.scalar(query) is not None


async def lock_user_by_username(session: AsyncSession, username: str) -> User | None:
    """
    Get a user by name, ignoring case, and lock the row until the transaction ends.

    The values are read again even if the session already had the user. Deleted users aren't found
    because they have no name.
    """
    # skip the query when the input can't be a username. Postgres rejects text containing NUL
    try:
        validate_username(username)
    except ValueError:
        return None
    return await session.scalar(
        select(User)
        .where(_by_username(username))
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def authenticate(session: AsyncSession, *, username: str, password: str) -> User | None:
    """
    Get a user if the password is right. None if it's wrong or the username is unknown.

    A right password is hashed again if the hashing parameters changed since it was saved. The
    caller has to commit that.
    """
    user: User | None = None
    # Postgres rejects text containing NUL. the dummy hash is still verified for these
    if "\x00" not in username:
        user = await session.scalar(
            select(User).where(_by_username(username)).options(undefer(User.password_hash))
        )
    # deleted users have no password hash. the query doesn't find them because they have no username
    if user is None or user.password_hash is None:
        await verify_secret(secret=password, hashed=_DUMMY_HASH)
        return None
    if not await verify_secret(secret=password, hashed=user.password_hash):
        return None
    if needs_rehash(user.password_hash):
        user.password_hash = await hash_secret(password)
    return user


async def has_email(session: AsyncSession, user_id: int) -> bool:
    return bool(
        await session.scalar(select(User.email_hash.is_not(None)).where(User.id == user_id))
    )


async def get_email_hash(session: AsyncSession, username: str) -> tuple[int, str | None] | None:
    """
    Get a user's id and the hash of their recovery email, which is None if they haven't set one.

    The whole result is None if the user doesn't exist or is deleted.
    """
    # skip the query when the input can't be a username. Postgres rejects text containing NUL
    try:
        validate_username(username)
    except ValueError:
        return None
    row = (
        await session.execute(select(User.id, User.email_hash).where(_by_username(username)))
    ).one_or_none()
    if row is None:
        return None
    return row.id, row.email_hash


async def find_user_by_email(session: AsyncSession, *, username: str, email: str) -> User | None:
    """
    Get a user if `email` is their recovery email. None otherwise.

    One hash is verified in every case. Otherwise the timing would reveal whether the user exists
    and has a recovery email.
    """
    user: User | None = None
    # Postgres rejects text containing NUL. the dummy hash is still verified for these
    if "\x00" not in username:
        user = await session.scalar(
            select(User).where(_by_username(username)).options(undefer(User.email_hash))
        )
    email = normalize_email(email)
    # deleted users have no email hash. the query doesn't find them because they have no username
    if user is None or user.email_hash is None:
        await verify_secret(secret=email, hashed=_DUMMY_HASH)
        return None
    if not await verify_secret(secret=email, hashed=user.email_hash):
        return None
    return user
