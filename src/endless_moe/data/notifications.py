"""Notification rows: recording, listing and deleting."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ColumnElement, and_, delete, func, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from endless_moe.db import insert_with_slug
from endless_moe.errors import NotFound
from endless_moe.lib.slug import is_slug
from endless_moe.models.comment import Comment
from endless_moe.models.notification import Notification, NotificationKind
from endless_moe.models.post import Post


class NotificationNotFound(NotFound):
    def __init__(self, slug: str) -> None:
        super().__init__(f"no notification {slug}")
        self.slug = slug


def _shown(recipient_id: int) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    """Conditions for the recipient's rows whose item is neither deleted nor removed."""
    return (
        Notification.recipient_id == recipient_id,
        or_(
            Notification.comment.has(
                and_(Comment.deleted_at.is_(None), Comment.removed_at.is_(None))
            ),
            Notification.post.has(and_(Post.deleted_at.is_(None), Post.removed_at.is_(None))),
        ),
    )


# the comment with its author and its post with the group; the post with group and author.
# A comment's post may be deleted or removed, so it isn't filtered.
_LOADS = (
    joinedload(Notification.comment).options(
        joinedload(Comment.user, innerjoin=True),
        joinedload(Comment.post, innerjoin=True).joinedload(Post.group, innerjoin=True),
    ),
    joinedload(Notification.post).options(
        joinedload(Post.group, innerjoin=True), joinedload(Post.user, innerjoin=True)
    ),
)


async def add_notification(
    session: AsyncSession,
    *,
    recipient_id: int,
    kind: NotificationKind,
    comment_id: int | None = None,
    post_id: int | None = None,
) -> None:
    """
    Insert an unread notification for a comment or a post.

    Raises `IntegrityError` if the recipient already has one for the item.
    """
    await insert_with_slug(
        session,
        Notification,
        recipient_id=recipient_id,
        kind=kind,
        comment_id=comment_id,
        post_id=post_id,
    )


async def item_notifications(
    session: AsyncSession, *, comment_id: int | None = None, post_id: int | None = None
) -> dict[int, str]:
    """Return recipient id to kind for every notification of the comment or the post."""
    item = (
        Notification.comment_id == comment_id
        if comment_id is not None
        else (Notification.post_id == post_id)
    )
    rows = await session.execute(select(Notification.recipient_id, Notification.kind).where(item))
    return {row.recipient_id: row.kind for row in rows}


async def delete_mention_notifications(
    session: AsyncSession,
    *,
    recipient_ids: set[int],
    comment_id: int | None = None,
    post_id: int | None = None,
) -> None:
    """Delete the `mention` notifications of the comment or the post addressed to these users."""
    if not recipient_ids:
        return
    item = (
        Notification.comment_id == comment_id
        if comment_id is not None
        else (Notification.post_id == post_id)
    )
    await session.execute(
        delete(Notification).where(
            item,
            Notification.recipient_id.in_(sorted(recipient_ids)),
            Notification.kind == NotificationKind.MENTION,
        )
    )


async def list_unread_notifications(session: AsyncSession, recipient_id: int) -> list[Notification]:
    """
    Return every unread notification of user `recipient_id`, newest first.

    Rows whose comment or post is deleted or removed are left out. Loads the comment with its
    author and its post with the group, or the post with its group and author. Ties on
    `created_at` break on `id`.
    """
    query = (
        select(Notification)
        .where(*_shown(recipient_id), Notification.read_at.is_(None))
        .options(*_LOADS)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
    )
    return list(await session.scalars(query))


@dataclass(frozen=True)
class ReadNotificationPage:
    rows: list[Notification]
    # the `after` value for the next page; None on the last page
    next_after: str | None
    # the `before` value for the previous page; None on the first page
    prev_before: str | None
    # True when the page served is the first one, cursor or not
    first_page: bool


async def list_read_notifications(
    session: AsyncSession,
    recipient_id: int,
    *,
    limit: int,
    after: str | None,
    before: str | None,
) -> ReadNotificationPage:
    """
    Return up to `limit` read notifications of user `recipient_id`, newest first, with the
    cursors for the pages next to it.

    `after` is the slug of one of the recipient's rows, case-insensitive: the page starts
    with the row ordered right after it. `before`, given in place of `after`, is one too: the
    page ends with the row ordered right before it. When fewer than `limit + 1` rows come
    before it, the first page is returned instead. Raises `NotificationNotFound` for any other
    `after` or `before`. Filtering and loading as in `list_unread_notifications`.
    """
    # one extra row tells whether a next page exists
    query = (
        select(Notification)
        .where(*_shown(recipient_id), Notification.read_at.is_not(None))
        .options(*_LOADS)
        .limit(limit + 1)
    )
    cursor_slug = before if before is not None else after
    if cursor_slug is not None:
        slug = cursor_slug.lower()
        cursor = None
        # as in data.posts.get_post
        if is_slug(slug):
            cursor = (
                await session.execute(
                    select(Notification.created_at, Notification.id).where(
                        Notification.slug == slug, Notification.recipient_id == recipient_id
                    )
                )
            ).one_or_none()
        if cursor is None:
            raise NotificationNotFound(cursor_slug)
        position = tuple_(Notification.created_at, Notification.id)
        cursor_position = tuple_(cursor.created_at, cursor.id)
        query = query.where(
            position > cursor_position if before is not None else position < cursor_position
        )

    if before is not None:
        # read backwards from the cursor, then put back in display order
        query = query.order_by(Notification.created_at.asc(), Notification.id.asc())
        rows = list(await session.scalars(query))
        if len(rows) <= limit:
            return await list_read_notifications(
                session, recipient_id, limit=limit, after=None, before=None
            )
        shown = rows[:limit][::-1]
        return ReadNotificationPage(shown, shown[-1].slug, shown[0].slug, first_page=False)

    query = query.order_by(Notification.created_at.desc(), Notification.id.desc())
    rows = list(await session.scalars(query))
    prev_before = rows[0].slug if after is not None and rows else None
    next_after = rows[limit - 1].slug if len(rows) > limit else None
    return ReadNotificationPage(rows[:limit], next_after, prev_before, first_page=after is None)


async def count_unread_notifications(session: AsyncSession, recipient_id: int) -> int:
    """Return how many notifications `list_unread_notifications` returns."""
    return (
        await session.scalar(
            select(func.count())
            .select_from(Notification)
            .where(*_shown(recipient_id), Notification.read_at.is_(None))
        )
        or 0
    )


async def mark_notifications_read(session: AsyncSession, ids: list[int], *, at: datetime) -> None:
    """Mark the notifications with these ids read at `at`; rows already read keep their time."""
    if not ids:
        return
    await session.execute(
        update(Notification)
        .where(Notification.id.in_(ids), Notification.read_at.is_(None))
        .values(read_at=at)
    )


async def delete_user_notifications(session: AsyncSession, *, recipient_id: int) -> None:
    """Delete every notification addressed to user `recipient_id`."""
    await session.execute(delete(Notification).where(Notification.recipient_id == recipient_id))
