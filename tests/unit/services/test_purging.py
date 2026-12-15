from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data import audit_events as audit_events_module
from endless_moe.data import comments as comments_module
from endless_moe.data import conversations as conversations_module
from endless_moe.data import mod_notes as mod_notes_module
from endless_moe.data import post_log as post_log_module
from endless_moe.data import post_visits as post_visits_module
from endless_moe.data import posts as posts_module
from endless_moe.data import reports as reports_module
from endless_moe.services import purging as purging_module
from endless_moe.services.purging import (
    AuditPurgeCounts,
    PurgeCounts,
    purge_audit_log,
    purge_deleted_content,
    purge_post_visits,
)


async def test_purge_deleted_content(session: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    posts = create_autospec(posts_module.purge_deleted_posts, return_value=2)
    comments = create_autospec(comments_module.purge_deleted_comments, return_value=5)
    monkeypatch.setattr(purging_module, "purge_deleted_posts", posts)
    monkeypatch.setattr(purging_module, "purge_deleted_comments", comments)
    post_log = create_autospec(post_log_module.blank_purged_post_log, return_value=6)
    monkeypatch.setattr(purging_module, "blank_purged_post_log", post_log)
    post_edits = create_autospec(posts_module.purge_post_edits, return_value=3)
    comment_edits = create_autospec(comments_module.purge_comment_edits, return_value=4)
    monkeypatch.setattr(purging_module, "purge_post_edits", post_edits)
    monkeypatch.setattr(purging_module, "purge_comment_edits", comment_edits)
    mod_notes = create_autospec(mod_notes_module.purge_deleted_mod_notes, return_value=7)
    monkeypatch.setattr(purging_module, "purge_deleted_mod_notes", mod_notes)
    messages = create_autospec(conversations_module.purge_deleted_messages, return_value=9)
    subjects = create_autospec(conversations_module.purge_deleted_subjects, return_value=1)
    monkeypatch.setattr(purging_module, "purge_deleted_messages", messages)
    monkeypatch.setattr(purging_module, "purge_deleted_subjects", subjects)
    report_texts = create_autospec(reports_module.blank_purged_report_text, return_value=8)
    monkeypatch.setattr(purging_module, "blank_purged_report_text", report_texts)
    order = MagicMock()
    order.attach_mock(posts, "purge_deleted_posts")
    order.attach_mock(post_log, "blank_purged_post_log")
    order.attach_mock(comments, "purge_deleted_comments")
    order.attach_mock(report_texts, "blank_purged_report_text")
    order.attach_mock(post_edits, "purge_post_edits")
    order.attach_mock(comment_edits, "purge_comment_edits")
    order.attach_mock(mod_notes, "purge_deleted_mod_notes")
    order.attach_mock(messages, "purge_deleted_messages")
    order.attach_mock(subjects, "purge_deleted_subjects")
    order.attach_mock(session.commit, "commit")

    counts = await purge_deleted_content(
        cast(AsyncSession, session),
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
    # 30 days back for every purge; the post log and report texts after the items they read; one
    # commit after them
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
    delete = create_autospec(audit_events_module.delete_routine_audit_events, return_value=3)
    scrub = create_autospec(audit_events_module.scrub_audit_events, return_value=8)
    email_hashes = create_autospec(audit_events_module.scrub_email_hashes, return_value=2)
    monkeypatch.setattr(purging_module, "delete_routine_audit_events", delete)
    monkeypatch.setattr(purging_module, "scrub_audit_events", scrub)
    monkeypatch.setattr(purging_module, "scrub_email_hashes", email_hashes)
    order = MagicMock()
    order.attach_mock(delete, "delete_routine_audit_events")
    order.attach_mock(scrub, "scrub_audit_events")
    order.attach_mock(email_hashes, "scrub_email_hashes")
    order.attach_mock(session.commit, "commit")

    counts = await purge_audit_log(
        cast(AsyncSession, session),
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
    delete = create_autospec(post_visits_module.delete_old_post_visits, return_value=4)
    monkeypatch.setattr(purging_module, "delete_old_post_visits", delete)
    order = MagicMock()
    order.attach_mock(delete, "delete_old_post_visits")
    order.attach_mock(session.commit, "commit")

    deleted = await purge_post_visits(
        cast(AsyncSession, session),
        now=datetime(2026, 12, 14, tzinfo=UTC),
        retention=timedelta(days=90),
    )

    assert deleted == 4
    assert order.mock_calls == [
        call.delete_old_post_visits(session, before=datetime(2026, 9, 15, tzinfo=UTC)),
        call.commit(),
    ]
