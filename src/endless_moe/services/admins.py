"""
Admin operations: creating admins, granting or removing the admin role, and reserving usernames.

Each operation commits its own work; the user primitives it calls don't. None of them check
that the caller is an admin. The admin CLI runs them, so their audit events are recorded as
from the CLI.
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
    """Admin creation refused; the message is the one-line reason."""


class ReservationInvalid(Exception):
    """Username reservation refused; the message is the one-line reason."""


async def create_admin(session: AsyncSession, *, username: str, password: str) -> User:
    """
    Create and commit an admin subscribed to every group, validated as registration validates,
    without an invite code.
    """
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
    Set whether `username` is an admin and commit, raising `UserNotFound` for an unknown name.

    Removing the last admin is allowed: `create-admin` and `make-admin` don't need one.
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
    """
    Reserve `username` so no one can register it, and commit; reserving it again is a no-op.

    Raises `ReservationInvalid` for an invalid name or one an existing user holds. Records a
    `username_reserved` audit event, without the name, only when the name was newly reserved.
    """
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
    if inserted is not None:
        record_audit_event(session, action=AuditAction.USERNAME_RESERVED, origin=None)
    await session.commit()
