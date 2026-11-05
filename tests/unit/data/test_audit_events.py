from datetime import UTC, datetime
from ipaddress import IPv4Address, IPv6Address
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec

from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.audit_events import (
    delete_routine_audit_events,
    record_audit_event,
    scrub_audit_events,
)
from endless_moe.models import AuditEvent
from endless_moe.models.audit_event import AuditAction, Origin


def _record(
    session: MagicMock,
    *,
    origin: Origin | None,
    actor_id: int | None = None,
    target_user_id: int | None = None,
    details: dict[str, object] | None = None,
    attempted_username: str | None = None,
) -> AuditEvent:
    session.add.reset_mock()
    record_audit_event(
        cast(AsyncSession, session),
        action=AuditAction.LOGIN,
        origin=origin,
        actor_id=actor_id,
        target_user_id=target_user_id,
        details=details,
        attempted_username=attempted_username,
    )
    (event,) = session.add.call_args.args
    assert isinstance(event, AuditEvent)
    session.commit.assert_not_awaited()
    return event


def test_record_audit_event_web(session: MagicMock) -> None:
    event = _record(
        session,
        origin=Origin("203.0.113.5", "Firefox"),
        actor_id=7,
        target_user_id=9,
        details={"code": "abc"},
    )

    assert event.action == AuditAction.LOGIN
    assert event.via == "web"
    assert event.ip == IPv4Address("203.0.113.5")
    assert event.user_agent == "Firefox"
    assert (event.actor_id, event.target_user_id) == (7, 9)
    assert event.details == {"code": "abc"}
    assert event.attempted_username is None


def test_record_audit_event_cli(session: MagicMock) -> None:
    event = _record(session, origin=None)

    assert event.via == "cli"
    assert event.ip is None
    assert event.user_agent is None
    assert (event.actor_id, event.target_user_id) == (None, None)
    assert event.details == {}


def test_record_audit_event_non_ip_host(session: MagicMock) -> None:
    assert _record(session, origin=Origin("testclient", None)).ip is None

    event = _record(session, origin=Origin(None, ""))
    assert event.ip is None
    assert event.user_agent is None


def test_record_audit_event_ipv6(session: MagicMock) -> None:
    assert _record(session, origin=Origin("2001:DB8::1", None)).ip == IPv6Address("2001:db8::1")


def test_record_audit_event_truncates_user_agent(session: MagicMock) -> None:
    event = _record(session, origin=Origin(None, "a" * 600))
    assert event.user_agent == "a" * 512


def test_record_audit_event_attempted_username(session: MagicMock) -> None:
    event = _record(session, origin=Origin(None, None), attempted_username="MyUser")
    assert event.attempted_username == "MyUser"


def test_record_audit_event_cleans_attempted_username(session: MagicMock) -> None:
    origin = Origin(None, None)
    assert _record(session, origin=origin, attempted_username="a\x00b").attempted_username == "ab"
    long_name = _record(session, origin=origin, attempted_username="x" * 100).attempted_username
    assert long_name == "x" * 64
    assert _record(session, origin=origin, attempted_username="\x00").attempted_username is None
    assert _record(session, origin=Origin(None, "Fire\x00fox")).user_agent == "Firefox"


BEFORE = datetime(2026, 9, 1, tzinfo=UTC)


def _sql(statement: Any) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(statement.compile(dialect=dialect))


def _params(statement: Any) -> dict[str, Any]:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    params: dict[str, Any] = statement.compile(dialect=dialect).params
    return params


def _rowcount(session: MagicMock, count: int) -> None:
    result = create_autospec(CursorResult, instance=True)
    result.rowcount = count
    session.execute.return_value = result


async def test_scrub_audit_events(session: MagicMock) -> None:
    _rowcount(session, 4)

    assert await scrub_audit_events(cast(AsyncSession, session), before=BEFORE) == 4

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    assert _sql(statement) == (
        "UPDATE audit_events SET ip=%(ip)s, user_agent=%(user_agent)s::VARCHAR, "
        "attempted_username=%(attempted_username)s::VARCHAR "
        "WHERE audit_events.created_at < %(created_at_1)s::TIMESTAMP WITH TIME ZONE "
        "AND (audit_events.ip IS NOT NULL OR audit_events.user_agent IS NOT NULL "
        "OR audit_events.attempted_username IS NOT NULL)"
    )
    assert _params(statement) == {
        "ip": None,
        "user_agent": None,
        "attempted_username": None,
        "created_at_1": BEFORE,
    }
    session.commit.assert_not_awaited()


async def test_delete_routine_audit_events(session: MagicMock) -> None:
    _rowcount(session, 2)

    assert await delete_routine_audit_events(cast(AsyncSession, session), before=BEFORE) == 2

    assert session.execute.await_args is not None
    statement = session.execute.await_args.args[0]
    assert _sql(statement) == (
        "DELETE FROM audit_events "
        "WHERE audit_events.created_at < %(created_at_1)s::TIMESTAMP WITH TIME ZONE "
        "AND audit_events.action IN (__[POSTCOMPILE_action_1])"
    )
    assert _params(statement) == {
        "created_at_1": BEFORE,
        "action_1": ["login", "login_failed", "logout"],
    }
    session.commit.assert_not_awaited()
