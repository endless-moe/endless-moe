"""
Scheduled jobs that erase old data, such as deleted content and the votes on old items.

The CLI runs these. They're separate from it so another scheduler can call them.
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
from endless_moe.data.votes import ClosedVoting, close_old_items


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
    Erase what was deleted or replaced more than `retention` ago.

    Posts, comments, messages and conversations keep their rows but lose their content, including
    removal reasons and conversation subjects. The post log details of purged posts are erased too.
    So is the text of reports on purged posts and comments.

    Earlier versions of posts and comments are deleted once they were replaced that long ago. Mod
    notes are deleted once the account they're about was deleted that long ago.
    """
    before = now - retention
    # the post log and report steps look for purged items so they run after those are purged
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
    Delete old routine events and scrub personal details from the other old ones.

    Events in `ROUTINE_ACTIONS` are deleted once they're older than `delete_after`. Any event older
    than `scrub_after` loses its IP, user agent, attempted username and hash of an earlier email.
    """
    # deleted first so these rows aren't scrubbed and counted too
    deleted = await delete_routine_audit_events(session, before=now - delete_after)
    scrubbed = await scrub_audit_events(session, before=now - scrub_after)
    email_hashes = await scrub_email_hashes(session, before=now - scrub_after)
    await session.commit()
    return AuditPurgeCounts(scrubbed=scrubbed, deleted=deleted, email_hashes=email_hashes)


async def purge_post_visits(session: AsyncSession, *, now: datetime, retention: timedelta) -> int:
    """Delete visits to posts last visited more than `retention` ago and return how many."""
    deleted = await delete_old_post_visits(session, before=now - retention)
    await session.commit()
    return deleted


async def close_voting(session: AsyncSession, *, now: datetime, period: timedelta) -> ClosedVoting:
    """Close voting on items at least `period` old and delete who voted. The totals stay."""
    closed = await close_old_items(session, before=now - period)
    await session.commit()
    return closed
