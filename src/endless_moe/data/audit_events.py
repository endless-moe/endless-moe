from datetime import datetime
from ipaddress import IPv4Address, IPv6Address, ip_address
from typing import Any, cast

from sqlalchemy import delete, or_, update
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
    Add an audit row to the session; the caller commits it with the action it records.

    `origin=None` marks a CLI action, stored without IP or user agent.
    """
    ip: IPv4Address | IPv6Address | None = None
    if origin is not None and origin.ip is not None:
        try:
            ip = ip_address(origin.ip)
        except ValueError:
            # Starlette's TestClient reports "testclient"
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
    """Blank IP, user agent and typed username on rows created before `before`; return how many."""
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
    """Delete `ROUTINE_ACTIONS` rows created before `before`; return how many."""
    result = await session.execute(
        delete(AuditEvent)
        .where(AuditEvent.created_at < before, AuditEvent.action.in_(sorted(ROUTINE_ACTIONS)))
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount
