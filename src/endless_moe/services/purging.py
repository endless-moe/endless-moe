"""
Purging deleted content, and the versions edits saved, once the retention window ends: the
operation the CLI performs.

Commits its own work; the post and comment primitives it calls don't. Kept out of the CLI so
another scheduler can call it.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.comments import purge_comment_edits, purge_deleted_comments
from endless_moe.data.posts import purge_deleted_posts, purge_post_edits


@dataclass(frozen=True)
class PurgeCounts:
    posts: int
    comments: int
    post_edits: int
    comment_edits: int


async def purge_deleted_content(
    session: AsyncSession, *, now: datetime, retention: timedelta
) -> PurgeCounts:
    """
    Erase posts and comments deleted more than `retention` before `now`, delete versions
    replaced that long before `now`, and commit.
    """
    before = now - retention
    posts = await purge_deleted_posts(session, before=before)
    comments = await purge_deleted_comments(session, before=before)
    post_edits = await purge_post_edits(session, before=before)
    comment_edits = await purge_comment_edits(session, before=before)
    await session.commit()
    return PurgeCounts(
        posts=posts, comments=comments, post_edits=post_edits, comment_edits=comment_edits
    )
