"""
Notifications: recording them for new and edited comments and posts, and listing them.

The module functions run inside the caller's transaction. The item's row lock, or the item
being new, keeps two callers from adding a second row for one recipient.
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

# an item naming more distinct users than this doesn't trigger mention notifications; reply
# notifications are unaffected
MENTION_LIMIT = 10

NOTIFICATIONS_PER_PAGE = 25

NOTIFICATION_TEXT = {
    NotificationKind.COMMENT_REPLY: "replied to your comment",
    NotificationKind.POST_REPLY: "commented on your post",
    NotificationKind.MENTION: "mentioned you",
}


async def mentioned_users(session: AsyncSession, text: str | None, *, author_id: int) -> list[User]:
    """
    Return the live users `text` mentions, other than user `author_id`.

    A mention is an `@name` the renderer links; names compare case-insensitively. Text naming
    more than `MENTION_LIMIT` distinct names, known or not, returns `[]`.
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
    Notify the recipients of a new `comment` on `post`, replying to `parent` if given.

    `parent` and `post` have their authors loaded. The parent's author gets a `comment_reply`;
    for a top-level comment the post's author gets a `post_reply`; each mentioned user gets a
    `mention`. A user gets one notification, the first of those, and the comment's author and
    deleted accounts get none.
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
    """Add a `mention` notification for each user the text of the new `post` mentions."""
    for user in await mentioned_users(session, post.text, author_id=post.user_id):
        await add_notification(
            session, recipient_id=user.id, kind=NotificationKind.MENTION, post_id=post.id
        )


async def sync_comment_mentions(session: AsyncSession, *, comment: Comment) -> None:
    """
    Bring the `mention` notifications of `comment` in line with its current text.

    Deletes those of users no longer mentioned, read or not, and adds unread ones for users
    mentioned who have no notification for the comment. Other notifications stay.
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
    """As `sync_comment_mentions`, for the text of `post`."""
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
    # the wording of the entry
    text: str
    created_at: datetime
    new: bool
    post: Post
    # whether the recipient may see the post's title
    post_visible: bool
    # the comment for a reply or a mention in a comment; None for a mention in a post
    comment: Comment | None
    content_html: str
    # the post's path, with the comment's fragment for a comment
    url: str


@dataclass(frozen=True)
class NotificationPage:
    unread: list[NotificationView]
    read: list[NotificationView]
    # the `after` value for the next page of read ones; None on the last page
    next_after: str | None
    # the `before` value for the previous page of read ones; None on the first page
    prev_before: str | None = None


class NotificationService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def page(self, user: Viewer, after: str | None, before: str | None) -> NotificationPage:
        """
        Return `user`'s notifications, newest first, and mark the unread ones returned as read.

        The first page holds every unread notification and the first `NOTIFICATIONS_PER_PAGE`
        read ones. With `after` or `before`, the slug of a read one: only the read ones after
        or before it, unless `before` reaches the start, which serves the first page. Stored
        HTML is used where present; the rest is rendered now and not saved. Raises
        `NotificationNotFound` for an unknown `after` or `before`.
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
        """Return how many notifications `page` lists as unread for `user`."""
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
