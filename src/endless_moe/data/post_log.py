from typing import Any, cast

from sqlalchemy import CursorResult, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from endless_moe.db import insert_with_slug
from endless_moe.errors import NotFound
from endless_moe.lib.slug import is_slug
from endless_moe.models.post import Post
from endless_moe.models.post_log import PostLogAction, PostLogEntry


class PostLogEntryNotFound(NotFound):
    def __init__(self, slug: str) -> None:
        super().__init__(f"no post log entry {slug}")
        self.slug = slug


async def record_post_log_entry(
    session: AsyncSession,
    *,
    action: PostLogAction,
    actor_id: int,
    post_id: int,
    comment_id: int | None = None,
    details: dict[str, object] | None = None,
) -> PostLogEntry:
    return await insert_with_slug(
        session,
        PostLogEntry,
        action=action,
        actor_id=actor_id,
        post_id=post_id,
        comment_id=comment_id,
        details={} if details is None else details,
    )


async def lock_post_log_entry(session: AsyncSession, slug: str) -> PostLogEntry | None:
    """
    Get an entry with its post and the post's group and author loaded.

    The entry's row stays locked until the transaction ends. Its values are read again even if the
    session already had the entry.
    """
    slug = slug.lower()
    # skip the query when the input can't be a slug. Postgres rejects text containing NUL
    if not is_slug(slug):
        return None
    query = (
        select(PostLogEntry)
        .where(PostLogEntry.slug == slug)
        .options(
            joinedload(PostLogEntry.post, innerjoin=True).options(
                joinedload(Post.group, innerjoin=True), joinedload(Post.user, innerjoin=True)
            )
        )
        # without `of`, the joined post, group and user rows would be locked too
        .with_for_update(of=PostLogEntry)
        .execution_options(populate_existing=True)
    )
    return await session.scalar(query)


async def list_post_log(session: AsyncSession, post_id: int) -> list[PostLogEntry]:
    """List a post's log entries, newest first, with actor and comment loaded."""
    query = (
        select(PostLogEntry)
        .where(PostLogEntry.post_id == post_id)
        .options(joinedload(PostLogEntry.actor, innerjoin=True), joinedload(PostLogEntry.comment))
        .order_by(PostLogEntry.created_at.desc(), PostLogEntry.id.desc())
    )
    return list(await session.scalars(query))


async def blank_purged_post_log(session: AsyncSession) -> int:
    """Erase the details of log entries for purged posts and return how many had any."""
    # only purged posts have a NULL title
    purged = select(Post.id).where(Post.title.is_(None))
    result = await session.execute(
        update(PostLogEntry)
        .where(
            PostLogEntry.post_id.in_(purged),
            PostLogEntry.details != {},
        )
        .values(details={})
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount
