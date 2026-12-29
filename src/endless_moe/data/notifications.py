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
    """
    Build the conditions for a user's notifications whose comment or post isn't deleted or removed.

    A comment on a deleted or removed post still counts.
    """
    return (
        Notification.recipient_id == recipient_id,
        or_(
            Notification.comment.has(
                and_(Comment.deleted_at.is_(None), Comment.removed_at.is_(None))
            ),
            Notification.post.has(and_(Post.deleted_at.is_(None), Post.removed_at.is_(None))),
        ),
    )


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
    Add an unread notification for a comment or post.

    Fails with an `IntegrityError` if the recipient already has one for the same item.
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
    """Map recipient ids to the kind of notification they have for a comment or post."""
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
    List a user's unread notifications, newest first with ties ordered by id.

    Those for deleted or removed items are left out. Comments come with their author, post and the
    post's group. Posts come with their group and author.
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
    # the last notification's slug or None on the last page
    next_after: str | None
    # the first notification's slug or None on the first page
    prev_before: str | None
    # also True if a `before` page reached the start and the first page was returned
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
    List a page of a user's read notifications, newest first with ties ordered by id.

    Those for deleted or removed items are left out. Comments come with their author, post and the
    post's group. Posts come with their group and author.

    `after` and `before` are slugs of the user's own notifications. Give only one. The page starts
    right after the `after` notification or ends right before the `before` one. If `limit`
    notifications or fewer come before the `before` one, the first page is returned.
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
        # skip the query when the input can't be a slug. Postgres rejects text containing NUL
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
    """Count the notifications `list_unread_notifications` lists."""
    return (
        await session.scalar(
            select(func.count())
            .select_from(Notification)
            .where(*_shown(recipient_id), Notification.read_at.is_(None))
        )
        or 0
    )


async def mark_notifications_read(session: AsyncSession, ids: list[int], *, at: datetime) -> None:
    """Mark notifications as read. Those already read keep their time."""
    if not ids:
        return
    await session.execute(
        update(Notification)
        .where(Notification.id.in_(ids), Notification.read_at.is_(None))
        .values(read_at=at)
    )


async def delete_user_notifications(session: AsyncSession, *, recipient_id: int) -> None:
    await session.execute(delete(Notification).where(Notification.recipient_id == recipient_id))
