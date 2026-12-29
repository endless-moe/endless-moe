"""
Notifications about replies and mentions.

The caller has to commit after the functions outside `NotificationService`. When syncing mentions
it also has to hold the item's row lock. Otherwise two edits at once could both add a notification
for the same user, which fails because a user can only have one per item.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.groups import list_group_paths
from endless_moe.data.notifications import (
    add_notification,
    count_unread_notifications,
    delete_mention_notifications,
    item_notifications,
    list_read_notifications,
    list_unread_notifications,
    mark_notifications_read,
)
from endless_moe.data.users import get_users_by_usernames
from endless_moe.lib.markdown import linked_usernames, render_markdown
from endless_moe.models.comment import Comment
from endless_moe.models.notification import Notification, NotificationKind
from endless_moe.models.post import Post
from endless_moe.models.user import User
from endless_moe.models.viewer import Viewer

# a post or comment that mentions more names than this doesn't notify any of them. replies still
# notify
MENTION_LIMIT = 10

NOTIFICATIONS_PER_PAGE = 25

NOTIFICATION_TEXT = {
    NotificationKind.COMMENT_REPLY: "replied to your comment",
    NotificationKind.POST_REPLY: "commented on your post",
    NotificationKind.MENTION: "mentioned you",
}


async def mentioned_users(session: AsyncSession, text: str | None, *, author_id: int) -> list[User]:
    """
    Get the users that `text` mentions, leaving out its author.

    Only names that the renderer turns into links count. Empty if there are more than
    `MENTION_LIMIT` different names, including ones that don't belong to a user.
    """
    if text is None:
        return []
    names = list(dict.fromkeys(name.lower() for name in linked_usernames(text)))
    if len(names) > MENTION_LIMIT:
        return []
    users = await get_users_by_usernames(session, names)
    return [user for user in users if user.id != author_id]


async def notify_comment(
    session: AsyncSession, *, comment: Comment, post: Post, parent: Comment | None
) -> None:
    """
    Notify users about a new comment that replies to them or mentions them.

    A reply to a comment counts as a reply to that comment's author but not to the post's author.
    Someone who is both replied to and mentioned is only notified of the reply. `parent` and `post`
    need their authors loaded.
    """
    recipients: dict[int, NotificationKind] = {}
    if parent is not None:
        owner, kind = parent.user, NotificationKind.COMMENT_REPLY
    else:
        owner, kind = post.user, NotificationKind.POST_REPLY
    if owner.deleted_at is None and owner.id != comment.user_id:
        recipients[owner.id] = kind
    for user in await mentioned_users(session, comment.text, author_id=comment.user_id):
        recipients.setdefault(user.id, NotificationKind.MENTION)
    for recipient_id, kind in recipients.items():
        await add_notification(session, recipient_id=recipient_id, kind=kind, comment_id=comment.id)


async def notify_post(session: AsyncSession, *, post: Post) -> None:
    """Notify the users that a new post mentions."""
    for user in await mentioned_users(session, post.text, author_id=post.user_id):
        await add_notification(
            session, recipient_id=user.id, kind=NotificationKind.MENTION, post_id=post.id
        )


async def sync_comment_mentions(session: AsyncSession, *, comment: Comment) -> None:
    """
    Update mention notifications after a comment is edited.

    Users who are no longer mentioned lose theirs even if it was read. Newly mentioned users get one
    unless they were already notified about the comment.
    """
    existing = await item_notifications(session, comment_id=comment.id)
    mentioned = await mentioned_users(session, comment.text, author_id=comment.user_id)
    stale = {
        recipient_id for recipient_id, kind in existing.items() if kind == NotificationKind.MENTION
    } - {user.id for user in mentioned}
    if stale:
        await delete_mention_notifications(session, recipient_ids=stale, comment_id=comment.id)
    for user in mentioned:
        if user.id not in existing:
            await add_notification(
                session, recipient_id=user.id, kind=NotificationKind.MENTION, comment_id=comment.id
            )


async def sync_post_mentions(session: AsyncSession, *, post: Post) -> None:
    """
    Update mention notifications after a post is edited.

    Users who are no longer mentioned lose theirs even if it was read. Newly mentioned users get
    one.
    """
    existing = await item_notifications(session, post_id=post.id)
    mentioned = await mentioned_users(session, post.text, author_id=post.user_id)
    stale = {
        recipient_id for recipient_id, kind in existing.items() if kind == NotificationKind.MENTION
    } - {user.id for user in mentioned}
    if stale:
        await delete_mention_notifications(session, recipient_ids=stale, post_id=post.id)
    for user in mentioned:
        if user.id not in existing:
            await add_notification(
                session, recipient_id=user.id, kind=NotificationKind.MENTION, post_id=post.id
            )


@dataclass(frozen=True)
class NotificationView:
    kind: str
    # what happened, shown after the author's name
    text: str
    created_at: datetime
    new: bool
    post: Post
    # False if the comment is on a post the user can't see
    post_visible: bool
    # None if a post mentioned the user
    comment: Comment | None
    content_html: str
    # links to the comment if there is one
    url: str


@dataclass(frozen=True)
class NotificationPage:
    unread: list[NotificationView]
    read: list[NotificationView]
    # None on the last page
    next_after: str | None
    # None on the first page
    prev_before: str | None = None


class NotificationService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def page(self, user: Viewer, after: str | None, before: str | None) -> NotificationPage:
        """
        List a user's notifications, newest first. This marks the listed ones as read.

        Every unread notification is on the first page and only the read ones are split into pages.
        `after` and `before` are slugs of read notifications. A `before` page that reaches the start
        shows the full first page instead.
        """
        read_page = await list_read_notifications(
            self.session, user.id, limit=NOTIFICATIONS_PER_PAGE, after=after, before=before
        )
        unread = (
            await list_unread_notifications(self.session, user.id) if read_page.first_page else []
        )
        read = read_page.rows
        items = [(row, True) for row in unread] + [(row, False) for row in read]
        group_paths: set[str] = set()
        if any(
            (item := row.comment or row.post) is not None and item.text_html is None and item.text
            for row, _ in items
        ):
            group_paths = await list_group_paths(self.session)
        views = [_view(row, user, new, group_paths) for row, new in items]
        if unread:
            await mark_notifications_read(
                self.session, [row.id for row in unread], at=datetime.now(UTC)
            )
            await self.session.commit()
        return NotificationPage(
            views[: len(unread)],
            views[len(unread) :],
            read_page.next_after,
            read_page.prev_before,
        )

    async def unread_count(self, user: Viewer) -> int:
        return await count_unread_notifications(self.session, user.id)


def _view(row: Notification, user: Viewer, new: bool, group_paths: set[str]) -> NotificationView:
    comment = row.comment
    post = comment.post if comment is not None else row.post
    # a row has a comment or a post
    assert post is not None
    post_visible = post.visible_to(user)
    item = comment or post
    if item.text_html is not None:
        content_html = item.text_html
    elif item.text:
        content_html = render_markdown(item.text, item.markdown_id_prefix, group_paths)
    else:
        content_html = ""
    url = post.url_path + (f"#comment-{comment.slug}" if comment is not None else "")
    return NotificationView(
        kind=row.kind,
        text=NOTIFICATION_TEXT[NotificationKind(row.kind)],
        created_at=row.created_at,
        new=new,
        post=post,
        post_visible=post_visible,
        comment=comment,
        content_html=content_html,
        url=url,
    )
