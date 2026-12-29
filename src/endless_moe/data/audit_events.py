from datetime import datetime
from ipaddress import IPv4Address, IPv6Address, ip_address
from typing import Any, cast

from sqlalchemy import delete, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.models.audit_event import (
    ATTEMPTED_USERNAME_MAX_LENGTH,
    ROUTINE_ACTIONS,
    USER_AGENT_MAX_LENGTH,
    AuditAction,
    AuditEvent,
    Origin,
)


def _clean(value: str | None, max_length: int) -> str | None:
    # Postgres rejects NUL in text columns
    cleaned = (value or "").replace("\x00", "")[:max_length]
    return cleaned or None


def record_audit_event(
    session: AsyncSession,
    *,
    action: AuditAction,
    origin: Origin | None,
    actor_id: int | None = None,
    target_user_id: int | None = None,
    details: dict[str, object] | None = None,
    attempted_username: str | None = None,
) -> None:
    """
    Add an event to the session. The caller commits it together with the action it records.

    `origin` is None for CLI actions. They're saved without an IP or user agent.
    """
    ip: IPv4Address | IPv6Address | None = None
    if origin is not None and origin.ip is not None:
        try:
            ip = ip_address(origin.ip)
        except ValueError:
            # not an IP address. Starlette's TestClient sends "testclient"
            ip = None
    session.add(
        AuditEvent(
            action=action,
            actor_id=actor_id,
            target_user_id=target_user_id,
            details={} if details is None else details,
            via="cli" if origin is None else "web",
            ip=ip,
            user_agent=_clean(origin.user_agent if origin else None, USER_AGENT_MAX_LENGTH),
            attempted_username=_clean(attempted_username, ATTEMPTED_USERNAME_MAX_LENGTH),
        )
    )


async def scrub_audit_events(session: AsyncSession, *, before: datetime) -> int:
    """
    Erase the IP, user agent and attempted username of events created before `before`.

    Returns how many events had any of them.
    """
    result = await session.execute(
        update(AuditEvent)
        .where(
            AuditEvent.created_at < before,
            or_(
                AuditEvent.ip.is_not(None),
                AuditEvent.user_agent.is_not(None),
                AuditEvent.attempted_username.is_not(None),
            ),
        )
        .values(ip=None, user_agent=None, attempted_username=None)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount


async def delete_routine_audit_events(session: AsyncSession, *, before: datetime) -> int:
    """Delete `ROUTINE_ACTIONS` events created before `before` and return how many."""
    result = await session.execute(
        delete(AuditEvent)
        .where(AuditEvent.created_at < before, AuditEvent.action.in_(sorted(ROUTINE_ACTIONS)))
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount


async def scrub_email_hashes(session: AsyncSession, *, before: datetime) -> int:
    """
    Remove the hash of the replaced email from `email_set` events created before `before`.

    Returns how many events had one.
    """
    result = await session.execute(
        update(AuditEvent)
        .where(
            AuditEvent.action == AuditAction.EMAIL_SET,
            AuditEvent.created_at < before,
            # NULL if the key is missing or if its value is a JSON null, which means the user had
            # no email before
            AuditEvent.details["old_hash"].astext.is_not(None),
        )
        .values(details=AuditEvent.details.op("-")("old_hash"))
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount


async def email_set_old_hashes(session: AsyncSession, user_id: int) -> list[tuple[datetime, str]]:
    """
    List when each of a user's earlier recovery emails was replaced or removed and its hash.

    Newest first. Hashes that `scrub_email_hashes` removed are missing.
    """
    old_hash = AuditEvent.details["old_hash"].astext
    result = await session.execute(
        select(AuditEvent.created_at, old_hash)
        .where(
            AuditEvent.action == AuditAction.EMAIL_SET,
            AuditEvent.actor_id == user_id,
            # also leaves out events that set an email when there was none before. their old_hash
            # is a JSON null
            old_hash.is_not(None),
        )
        .order_by(AuditEvent.created_at.desc())
    )
    return [(created_at, hashed) for created_at, hashed in result.all()]
