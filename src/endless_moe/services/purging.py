"""
Purging deleted content, the versions edits saved, old audit log details and old post visits
once their retention windows end: the operations the CLI performs.

Each commits its own work; the primitives they call don't. Kept out of the CLI so another
scheduler can call them.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.audit_events import (
    delete_routine_audit_events,
    scrub_audit_events,
    scrub_email_hashes,
)
from endless_moe.data.comments import purge_comment_edits, purge_deleted_comments
from endless_moe.data.conversations import purge_deleted_messages, purge_deleted_subjects
from endless_moe.data.mod_notes import purge_deleted_mod_notes
from endless_moe.data.post_log import blank_purged_post_log
from endless_moe.data.post_visits import delete_old_post_visits
from endless_moe.data.posts import purge_deleted_posts, purge_post_edits
from endless_moe.data.reports import blank_purged_report_text


@dataclass(frozen=True)
class PurgeCounts:
    posts: int
    comments: int
    post_edits: int
    comment_edits: int
    post_log_entries: int
    mod_notes: int
    messages: int
    conversation_subjects: int
    report_texts: int


@dataclass(frozen=True)
class AuditPurgeCounts:
    scrubbed: int
    deleted: int
    email_hashes: int


async def purge_deleted_content(
    session: AsyncSession, *, now: datetime, retention: timedelta
) -> PurgeCounts:
    """
    Erase posts and comments deleted more than `retention` before `now`, removal reasons
    included, blank the post log values and report text of purged items, delete versions
    replaced that long before `now` and mod notes about accounts deleted that long before `now`,
    erase the text of messages and the conversation subjects deleted that long before `now`, and
    commit.
    """
    before = now - retention
    posts = await purge_deleted_posts(session, before=before)
    post_log_entries = await blank_purged_post_log(session)
    comments = await purge_deleted_comments(session, before=before)
    report_texts = await blank_purged_report_text(session)
    post_edits = await purge_post_edits(session, before=before)
    comment_edits = await purge_comment_edits(session, before=before)
    mod_notes = await purge_deleted_mod_notes(session, before=before)
    messages = await purge_deleted_messages(session, before=before)
    conversation_subjects = await purge_deleted_subjects(session, before=before)
    await session.commit()
    return PurgeCounts(
        posts=posts,
        comments=comments,
        post_edits=post_edits,
        comment_edits=comment_edits,
        post_log_entries=post_log_entries,
        mod_notes=mod_notes,
        messages=messages,
        conversation_subjects=conversation_subjects,
        report_texts=report_texts,
    )


async def purge_audit_log(
    session: AsyncSession, *, now: datetime, scrub_after: timedelta, delete_after: timedelta
) -> AuditPurgeCounts:
    """
    Delete routine audit rows older than `delete_after`, blank IP, user agent and attempted
    username on rows older than `scrub_after`, remove old email hashes from rows that old, and
    commit.

    Deletes first, so rows about to go aren't scrubbed and counted too.
    """
    deleted = await delete_routine_audit_events(session, before=now - delete_after)
    scrubbed = await scrub_audit_events(session, before=now - scrub_after)
    email_hashes = await scrub_email_hashes(session, before=now - scrub_after)
    await session.commit()
    return AuditPurgeCounts(scrubbed=scrubbed, deleted=deleted, email_hashes=email_hashes)


async def purge_post_visits(session: AsyncSession, *, now: datetime, retention: timedelta) -> int:
    """
    Delete post visit rows last visited more than `retention` before `now`, commit, and return
    how many.
    """
    deleted = await delete_old_post_visits(session, before=now - retention)
    await session.commit()
    return deleted
