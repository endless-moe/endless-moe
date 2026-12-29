from datetime import UTC, datetime
from ipaddress import IPv4Address, IPv6Address
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.engine import CursorResult

from endless_moe.data.audit_events import (
    delete_routine_audit_events,
    email_set_old_hashes,
    record_audit_event,
    scrub_audit_events,
    scrub_email_hashes,
)
from endless_moe.models import AuditEvent
from endless_moe.models.audit_event import AuditAction, Origin
from tests.unit.data.statements import executed, params, result_rows, sql

BEFORE = datetime(2026, 9, 1, tzinfo=UTC)


def test_record_audit_event_web(session: MagicMock) -> None:
    record_audit_event(
        session,
        action=AuditAction.LOGIN,
        origin=Origin("203.0.113.5", "Firefox"),
        actor_id=7,
        target_user_id=9,
        details={"code": "abc"},
    )

    (event,) = session.add.call_args.args
    assert isinstance(event, AuditEvent)
    assert event.action == AuditAction.LOGIN
    assert event.via == "web"
    assert event.ip == IPv4Address("203.0.113.5")
    assert event.user_agent == "Firefox"
    assert (event.actor_id, event.target_user_id) == (7, 9)
    assert event.details == {"code": "abc"}
    assert event.attempted_username is None
    session.commit.assert_not_awaited()


def test_record_audit_event_cli(session: MagicMock) -> None:
    record_audit_event(session, action=AuditAction.LOGIN, origin=None)

    (event,) = session.add.call_args.args
    assert isinstance(event, AuditEvent)
    assert event.via == "cli"
    assert event.ip is None
    assert event.user_agent is None
    assert (event.actor_id, event.target_user_id) == (None, None)
    assert event.details == {}
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("origin", "ip", "user_agent"),
    [
        (Origin("testclient", None), None, None),
        (Origin(None, ""), None, None),
        (Origin("2001:DB8::1", None), IPv6Address("2001:db8::1"), None),
        (Origin(None, "a" * 600), None, "a" * 512),
        (Origin(None, "Fire\x00fox"), None, "Firefox"),
    ],
    ids=["non_ip_host", "empty", "ipv6", "long_user_agent", "nul_in_user_agent"],
)
def test_record_audit_event_origin(
    session: MagicMock, origin: Origin, ip: IPv6Address | None, user_agent: str | None
) -> None:
    record_audit_event(session, action=AuditAction.LOGIN, origin=origin)

    (event,) = session.add.call_args.args
    assert isinstance(event, AuditEvent)
    assert event.ip == ip
    assert event.user_agent == user_agent
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("typed", "stored"),
    [("MyUser", "MyUser"), ("a\x00b", "ab"), ("x" * 100, "x" * 64), ("\x00", None)],
    ids=["plain", "nul", "long", "only_nul"],
)
def test_record_audit_event_attempted_username(
    session: MagicMock, typed: str, stored: str | None
) -> None:
    record_audit_event(
        session, action=AuditAction.LOGIN, origin=Origin(None, None), attempted_username=typed
    )

    (event,) = session.add.call_args.args
    assert isinstance(event, AuditEvent)
    assert event.attempted_username == stored
    session.commit.assert_not_awaited()


async def test_scrub_audit_events(session: MagicMock) -> None:
    session.execute.return_value = create_autospec(CursorResult, instance=True, rowcount=4)

    assert await scrub_audit_events(session, before=BEFORE) == 4

    statement = executed(session)
    assert sql(statement) == (
        "UPDATE audit_events SET ip=%(ip)s, user_agent=%(user_agent)s::VARCHAR, "
        "attempted_username=%(attempted_username)s::VARCHAR "
        "WHERE audit_events.created_at < %(created_at_1)s::TIMESTAMP WITH TIME ZONE "
        "AND (audit_events.ip IS NOT NULL OR audit_events.user_agent IS NOT NULL "
        "OR audit_events.attempted_username IS NOT NULL)"
    )
    assert params(statement) == {
        "ip": None,
        "user_agent": None,
        "attempted_username": None,
        "created_at_1": BEFORE,
    }
    session.commit.assert_not_awaited()


async def test_scrub_email_hashes(session: MagicMock) -> None:
    session.execute.return_value = create_autospec(CursorResult, instance=True, rowcount=2)

    assert await scrub_email_hashes(session, before=BEFORE) == 2

    statement = executed(session)
    assert sql(statement) == (
        "UPDATE audit_events SET details=(audit_events.details - %(details_1)s::VARCHAR) "
        "WHERE audit_events.action = %(action_1)s::VARCHAR "
        "AND audit_events.created_at < %(created_at_1)s::TIMESTAMP WITH TIME ZONE "
        "AND (audit_events.details ->> %(details_2)s::TEXT) IS NOT NULL"
    )
    assert params(statement) == {
        "details_1": "old_hash",
        "action_1": "email_set",
        "created_at_1": BEFORE,
        "details_2": "old_hash",
    }
    session.commit.assert_not_awaited()


async def test_delete_routine_audit_events(session: MagicMock) -> None:
    session.execute.return_value = create_autospec(CursorResult, instance=True, rowcount=2)

    assert await delete_routine_audit_events(session, before=BEFORE) == 2

    statement = executed(session)
    assert sql(statement) == (
        "DELETE FROM audit_events "
        "WHERE audit_events.created_at < %(created_at_1)s::TIMESTAMP WITH TIME ZONE "
        "AND audit_events.action IN (__[POSTCOMPILE_action_1])"
    )
    assert params(statement) == {
        "created_at_1": BEFORE,
        "action_1": [
            "conversation_started",
            "login",
            "login_failed",
            "logout",
            "password_reset_requested",
        ],
    }
    session.commit.assert_not_awaited()


async def test_email_set_old_hashes(session: MagicMock) -> None:
    newer = datetime(2026, 11, 5, tzinfo=UTC)
    older = datetime(2026, 10, 1, tzinfo=UTC)
    session.execute.return_value = result_rows((newer, "hash-b"), (older, "hash-a"))

    hashes = await email_set_old_hashes(session, 7)

    assert hashes == [(newer, "hash-b"), (older, "hash-a")]
    statement = executed(session)
    assert sql(statement) == (
        "SELECT audit_events.created_at, audit_events.details ->> %(details_1)s::TEXT AS anon_1 "
        "FROM audit_events "
        "WHERE audit_events.action = %(action_1)s::VARCHAR "
        "AND audit_events.actor_id = %(actor_id_1)s::BIGINT "
        "AND (audit_events.details ->> %(details_1)s::TEXT) IS NOT NULL "
        "ORDER BY audit_events.created_at DESC"
    )
    assert params(statement) == {"details_1": "old_hash", "action_1": "email_set", "actor_id_1": 7}
