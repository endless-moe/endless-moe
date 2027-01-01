from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, call

import pytest

from endless_moe.data.votes import ClosedVoting
from endless_moe.services import purging as purging_module
from endless_moe.services.purging import (
    AuditPurgeCounts,
    PurgeCounts,
    close_voting,
    purge_audit_log,
    purge_deleted_content,
    purge_post_visits,
)
from tests.unit.mocks import patch_calls


async def test_purge_deleted_content(session: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = patch_calls(
        monkeypatch,
        purging_module,
        "purge_deleted_posts",
        "blank_purged_post_log",
        "purge_deleted_comments",
        "blank_purged_report_text",
        "purge_post_edits",
        "purge_comment_edits",
        "purge_deleted_mod_notes",
        "purge_deleted_messages",
        "purge_deleted_subjects",
    )
    calls.purge_deleted_posts.return_value = 2
    calls.blank_purged_post_log.return_value = 6
    calls.purge_deleted_comments.return_value = 5
    calls.blank_purged_report_text.return_value = 8
    calls.purge_post_edits.return_value = 3
    calls.purge_comment_edits.return_value = 4
    calls.purge_deleted_mod_notes.return_value = 7
    calls.purge_deleted_messages.return_value = 9
    calls.purge_deleted_subjects.return_value = 1
    order = MagicMock()
    order.attach_mock(calls.purge_deleted_posts, "purge_deleted_posts")
    order.attach_mock(calls.blank_purged_post_log, "blank_purged_post_log")
    order.attach_mock(calls.purge_deleted_comments, "purge_deleted_comments")
    order.attach_mock(calls.blank_purged_report_text, "blank_purged_report_text")
    order.attach_mock(calls.purge_post_edits, "purge_post_edits")
    order.attach_mock(calls.purge_comment_edits, "purge_comment_edits")
    order.attach_mock(calls.purge_deleted_mod_notes, "purge_deleted_mod_notes")
    order.attach_mock(calls.purge_deleted_messages, "purge_deleted_messages")
    order.attach_mock(calls.purge_deleted_subjects, "purge_deleted_subjects")
    order.attach_mock(session.commit, "commit")

    counts = await purge_deleted_content(
        session,
        now=datetime(2026, 11, 30, tzinfo=UTC),
        retention=timedelta(days=30),
    )

    assert counts == PurgeCounts(
        posts=2,
        comments=5,
        post_edits=3,
        comment_edits=4,
        post_log_entries=6,
        mod_notes=7,
        messages=9,
        conversation_subjects=1,
        report_texts=8,
    )
    # the post log and report texts have to come after the items they're about
    before = datetime(2026, 10, 31, tzinfo=UTC)
    assert order.mock_calls == [
        call.purge_deleted_posts(session, before=before),
        call.blank_purged_post_log(session),
        call.purge_deleted_comments(session, before=before),
        call.blank_purged_report_text(session),
        call.purge_post_edits(session, before=before),
        call.purge_comment_edits(session, before=before),
        call.purge_deleted_mod_notes(session, before=before),
        call.purge_deleted_messages(session, before=before),
        call.purge_deleted_subjects(session, before=before),
        call.commit(),
    ]


async def test_purge_audit_log(session: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = patch_calls(
        monkeypatch,
        purging_module,
        "delete_routine_audit_events",
        "scrub_audit_events",
        "scrub_email_hashes",
    )
    calls.delete_routine_audit_events.return_value = 3
    calls.scrub_audit_events.return_value = 8
    calls.scrub_email_hashes.return_value = 2
    order = MagicMock()
    order.attach_mock(calls.delete_routine_audit_events, "delete_routine_audit_events")
    order.attach_mock(calls.scrub_audit_events, "scrub_audit_events")
    order.attach_mock(calls.scrub_email_hashes, "scrub_email_hashes")
    order.attach_mock(session.commit, "commit")

    counts = await purge_audit_log(
        session,
        now=datetime(2026, 11, 30, tzinfo=UTC),
        scrub_after=timedelta(days=90),
        delete_after=timedelta(days=365),
    )

    assert counts == AuditPurgeCounts(scrubbed=8, deleted=3, email_hashes=2)
    assert order.mock_calls == [
        call.delete_routine_audit_events(session, before=datetime(2025, 11, 30, tzinfo=UTC)),
        call.scrub_audit_events(session, before=datetime(2026, 9, 1, tzinfo=UTC)),
        call.scrub_email_hashes(session, before=datetime(2026, 9, 1, tzinfo=UTC)),
        call.commit(),
    ]


async def test_purge_post_visits(session: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = patch_calls(
        monkeypatch,
        purging_module,
        "delete_old_post_visits",
    )
    calls.delete_old_post_visits.return_value = 4
    order = MagicMock()
    order.attach_mock(calls.delete_old_post_visits, "delete_old_post_visits")
    order.attach_mock(session.commit, "commit")

    deleted = await purge_post_visits(
        session,
        now=datetime(2026, 12, 14, tzinfo=UTC),
        retention=timedelta(days=90),
    )

    assert deleted == 4
    assert order.mock_calls == [
        call.delete_old_post_visits(session, before=datetime(2026, 9, 15, tzinfo=UTC)),
        call.commit(),
    ]


async def test_close_voting(session: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = patch_calls(monkeypatch, purging_module, "close_old_items")
    calls.close_old_items.return_value = ClosedVoting(posts=2, comments=3, votes=40)
    order = MagicMock()
    order.attach_mock(calls.close_old_items, "close_old_items")
    order.attach_mock(session.commit, "commit")

    closed = await close_voting(
        session, now=datetime(2026, 12, 30, tzinfo=UTC), period=timedelta(days=30)
    )

    assert closed == ClosedVoting(posts=2, comments=3, votes=40)
    assert order.mock_calls == [
        call.close_old_items(session, before=datetime(2026, 11, 30, tzinfo=UTC)),
        call.commit(),
    ]
