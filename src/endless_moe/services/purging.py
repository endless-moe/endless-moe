"""
Purging deleted content once the retention window ends: the operation the CLI performs.

Commits its own work; the post and comment primitives it calls don't. Kept out of the CLI so
another scheduler can call it.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.models.base import DELETED_RETENTION
from endless_moe.services.comments import purge_deleted_comments
from endless_moe.services.posts import purge_deleted_posts


@dataclass(frozen=True)
class PurgeCounts:
    posts: int
    comments: int


async def purge_deleted_content(session: AsyncSession, *, now: datetime) -> PurgeCounts:
    """Erase posts and comments deleted more than `DELETED_RETENTION` before `now`, and commit."""
    before = now - DELETED_RETENTION
    posts = await purge_deleted_posts(session, before=before)
    comments = await purge_deleted_comments(session, before=before)
    await session.commit()
    return PurgeCounts(posts=posts, comments=comments)
