"""
Creating admins, adding or removing the admin role and reserving usernames.

Only the admin CLI uses these. They don't check who the caller is and their audit events are
recorded as coming from the CLI.
"""

from datetime import UTC, datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.group_subscriptions import subscribe_to_all_groups
from endless_moe.data.users import (
    UsernameTaken,
    UserNotFound,
    create_user,
    get_user_by_username,
    lock_user_by_username,
    prepare_credentials,
)
from endless_moe.lib.hashing import hash_secret
from endless_moe.lib.usernames import username_hash
from endless_moe.models.audit_event import AuditAction
from endless_moe.models.reserved_username import RESERVED_REASON_RESERVED, ReservedUsername
from endless_moe.models.user import User, validate_username


class AdminInvalid(Exception):
    """The message is a one-line reason that the CLI prints."""


class ReservationInvalid(Exception):
    """The message is a one-line reason that the CLI prints."""


async def create_admin(session: AsyncSession, *, username: str, password: str) -> User:
    """Create an admin subscribed to every group. This doesn't need an invite code."""
    username, password, errors = prepare_credentials(username, password)
    if errors:
        raise AdminInvalid(" ".join(errors.values()))

    try:
        user = await create_user(
            session, username=username, password_hash=await hash_secret(password)
        )
    except UsernameTaken as error:
        raise AdminInvalid(str(error)) from error
    user.is_admin = True
    await subscribe_to_all_groups(session, user_id=user.id, at=datetime.now(UTC))
    record_audit_event(
        session, action=AuditAction.ADMIN_CREATED, origin=None, target_user_id=user.id
    )
    await session.commit()
    return user


async def set_admin(session: AsyncSession, *, username: str, is_admin: bool) -> User:
    """
    Add or remove a user's admin role.

    The last admin can be removed because the CLI can add another without one.
    """
    user = await lock_user_by_username(session, username)
    if user is None:
        raise UserNotFound(username)
    user.is_admin = is_admin
    record_audit_event(
        session,
        action=AuditAction.ADMIN_SET,
        origin=None,
        target_user_id=user.id,
        details={"is_admin": is_admin},
    )
    await session.commit()
    return user


async def reserve_username(session: AsyncSession, *, username: str) -> None:
    """Reserve a username so it can't be registered. Reserving it again is allowed."""
    username = username.strip()
    try:
        validate_username(username)
    except ValueError as error:
        raise ReservationInvalid(str(error)) from error
    if await get_user_by_username(session, username) is not None:
        raise ReservationInvalid(f"The username {username} belongs to an existing user.")
    inserted = await session.scalar(
        insert(ReservedUsername)
        .values(name_hash=username_hash(username), reason=RESERVED_REASON_RESERVED)
        .on_conflict_do_nothing()
        .returning(ReservedUsername.name_hash)
    )
    # None if it was already reserved
    if inserted is not None:
        # the event leaves out the name because reservations are only stored as hashes
        record_audit_event(session, action=AuditAction.USERNAME_RESERVED, origin=None)
    await session.commit()
