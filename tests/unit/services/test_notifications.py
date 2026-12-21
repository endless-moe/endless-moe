from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from unittest.mock import MagicMock, call, create_autospec

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.notifications import NotificationNotFound, ReadNotificationPage
from endless_moe.models import Comment, Group, Notification, Post, User
from endless_moe.models.notification import NotificationKind
from endless_moe.models.viewer import Viewer
from endless_moe.services import notifications as notifications_module
from endless_moe.services.notifications import (
    MENTION_LIMIT,
    NOTIFICATIONS_PER_PAGE,
    NotificationService,
    mentioned_users,
    notify_comment,
    notify_post,
    sync_comment_mentions,
    sync_post_mentions,
)

_PATCHED = (
    "count_unread_notifications",
    "list_group_paths",
    "list_read_notifications",
    "list_unread_notifications",
    "mark_notifications_read",
    "add_notification",
    "delete_mention_notifications",
    "item_notifications",
    "get_users_by_usernames",
    "linked_usernames",
)

AUTHOR = User(id=7, username="Author")
POST_OWNER = User(id=8, username="PostOwner")
PARENT_OWNER = User(id=9, username="ParentOwner")
CAROL = User(id=21, username="Carol")
DAVE = User(id=22, username="Dave")
COMMENT_ID = 12
POST_ID = 3


@dataclass
class Calls:
    """The functions the notification service calls, each replaced by an autospecced mock."""

    count_unread_notifications: MagicMock
    list_group_paths: MagicMock
    list_read_notifications: MagicMock
    list_unread_notifications: MagicMock
    mark_notifications_read: MagicMock
    add_notification: MagicMock
    delete_mention_notifications: MagicMock
    item_notifications: MagicMock
    get_users_by_usernames: MagicMock
    linked_usernames: MagicMock


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    mocks = {name: create_autospec(getattr(notifications_module, name)) for name in _PATCHED}
    for name, mock in mocks.items():
        monkeypatch.setattr(notifications_module, name, mock)
    calls = Calls(**mocks)
    calls.add_notification.return_value = None
    calls.delete_mention_notifications.return_value = None
    calls.item_notifications.return_value = {}
    calls.get_users_by_usernames.return_value = []
    calls.linked_usernames.return_value = []
    calls.count_unread_notifications.return_value = 0
    calls.list_group_paths.return_value = {"anime"}
    calls.list_read_notifications.return_value = ReadNotificationPage(
        [], None, None, first_page=True
    )
    calls.list_unread_notifications.return_value = []
    calls.mark_notifications_read.return_value = None
    return calls


@pytest.fixture
def session() -> AsyncSession:
    return cast(AsyncSession, MagicMock(spec=AsyncSession))


def _comment(text: str | None = "Hi") -> Comment:
    return Comment(id=COMMENT_ID, slug="m4y8rb", user_id=AUTHOR.id, text=text)


def _post(*, owner: User = POST_OWNER, text: str | None = "Body") -> Post:
    post = Post(id=POST_ID, slug="abc12", user_id=owner.id, text=text)
    post.user = owner
    return post


def _parent(owner: User = PARENT_OWNER) -> Comment:
    parent = Comment(id=11, slug="k3x9qa", user_id=owner.id, text="parent")
    parent.user = owner
    return parent


def _deleted(user: User) -> User:
    return User(id=user.id, username=None, deleted_at=datetime(2026, 11, 1, tzinfo=UTC))


def _added(calls: Calls) -> list[tuple[int, str]]:
    return [
        (c.kwargs["recipient_id"], c.kwargs["kind"]) for c in calls.add_notification.await_args_list
    ]


async def test_notify_comment_reply(session: AsyncSession, calls: Calls) -> None:
    await notify_comment(session, comment=_comment(), post=_post(), parent=_parent())

    calls.add_notification.assert_awaited_once_with(
        session,
        recipient_id=PARENT_OWNER.id,
        kind=NotificationKind.COMMENT_REPLY,
        comment_id=COMMENT_ID,
    )


async def test_notify_comment_top_level_post_reply(session: AsyncSession, calls: Calls) -> None:
    await notify_comment(session, comment=_comment(), post=_post(), parent=None)

    calls.add_notification.assert_awaited_once_with(
        session,
        recipient_id=POST_OWNER.id,
        kind=NotificationKind.POST_REPLY,
        comment_id=COMMENT_ID,
    )


async def test_notify_comment_no_self_reply(session: AsyncSession, calls: Calls) -> None:
    await notify_comment(session, comment=_comment(), post=_post(), parent=_parent(AUTHOR))

    calls.add_notification.assert_not_awaited()


async def test_notify_comment_no_self_post_reply(session: AsyncSession, calls: Calls) -> None:
    await notify_comment(session, comment=_comment(), post=_post(owner=AUTHOR), parent=None)

    calls.add_notification.assert_not_awaited()


async def test_notify_comment_no_self_mention(session: AsyncSession, calls: Calls) -> None:
    calls.linked_usernames.return_value = ["author"]
    calls.get_users_by_usernames.return_value = [AUTHOR]

    await notify_comment(session, comment=_comment("@author"), post=_post(), parent=None)

    assert _added(calls) == [(POST_OWNER.id, NotificationKind.POST_REPLY)]


async def test_notify_comment_reply_beats_mention(session: AsyncSession, calls: Calls) -> None:
    calls.linked_usernames.return_value = ["ParentOwner"]
    calls.get_users_by_usernames.return_value = [PARENT_OWNER]

    await notify_comment(session, comment=_comment("@ParentOwner"), post=_post(), parent=_parent())

    assert _added(calls) == [(PARENT_OWNER.id, NotificationKind.COMMENT_REPLY)]


async def test_notify_comment_mentions_others(session: AsyncSession, calls: Calls) -> None:
    calls.linked_usernames.return_value = ["Carol", "Dave"]
    calls.get_users_by_usernames.return_value = [CAROL, DAVE]

    await notify_comment(session, comment=_comment("@Carol @Dave"), post=_post(), parent=_parent())

    assert _added(calls) == [
        (PARENT_OWNER.id, NotificationKind.COMMENT_REPLY),
        (CAROL.id, NotificationKind.MENTION),
        (DAVE.id, NotificationKind.MENTION),
    ]
    assert calls.add_notification.await_args_list[1] == call(
        session, recipient_id=CAROL.id, kind=NotificationKind.MENTION, comment_id=COMMENT_ID
    )


async def test_notify_comment_skips_deleted_parent_author(
    session: AsyncSession, calls: Calls
) -> None:
    await notify_comment(
        session, comment=_comment(), post=_post(), parent=_parent(_deleted(PARENT_OWNER))
    )

    calls.add_notification.assert_not_awaited()


async def test_notify_comment_skips_deleted_post_author(
    session: AsyncSession, calls: Calls
) -> None:
    await notify_comment(
        session, comment=_comment(), post=_post(owner=_deleted(POST_OWNER)), parent=None
    )

    calls.add_notification.assert_not_awaited()


async def test_notify_comment_reply_does_not_notify_post_author(
    session: AsyncSession, calls: Calls
) -> None:
    await notify_comment(session, comment=_comment(), post=_post(), parent=_parent())

    assert _added(calls) == [(PARENT_OWNER.id, NotificationKind.COMMENT_REPLY)]


async def test_notify_comment_reply_to_removed_parent(session: AsyncSession, calls: Calls) -> None:
    parent = _parent()
    parent.removed_at = datetime(2026, 11, 2, tzinfo=UTC)

    await notify_comment(session, comment=_comment(), post=_post(), parent=parent)

    assert _added(calls) == [(PARENT_OWNER.id, NotificationKind.COMMENT_REPLY)]


async def test_notify_comment_on_removed_post(session: AsyncSession, calls: Calls) -> None:
    post = _post()
    post.removed_at = datetime(2026, 11, 2, tzinfo=UTC)

    await notify_comment(session, comment=_comment(), post=post, parent=None)

    assert _added(calls) == [(POST_OWNER.id, NotificationKind.POST_REPLY)]


async def test_mentions_skip_unknown_and_deleted(session: AsyncSession, calls: Calls) -> None:
    calls.linked_usernames.return_value = ["Carol", "nobody", "gone"]
    # the lookup returns live users only
    calls.get_users_by_usernames.return_value = [CAROL]

    assert await mentioned_users(session, "text", author_id=AUTHOR.id) == [CAROL]

    calls.linked_usernames.assert_called_once_with("text")
    calls.get_users_by_usernames.assert_awaited_once_with(session, ["carol", "nobody", "gone"])


async def test_mentions_none_text(session: AsyncSession, calls: Calls) -> None:
    assert await mentioned_users(session, None, author_id=AUTHOR.id) == []

    calls.linked_usernames.assert_not_called()
    calls.get_users_by_usernames.assert_not_awaited()


async def test_mentions_dedupe(session: AsyncSession, calls: Calls) -> None:
    calls.linked_usernames.return_value = ["Carol", "carol", "CAROL"]
    calls.get_users_by_usernames.return_value = [CAROL]

    assert await mentioned_users(session, "text", author_id=AUTHOR.id) == [CAROL]

    calls.get_users_by_usernames.assert_awaited_once_with(session, ["carol"])


def _names(count: int) -> list[str]:
    return [f"user{n}" for n in range(count)]


async def test_mention_limit_at_ten(session: AsyncSession, calls: Calls) -> None:
    calls.linked_usernames.return_value = _names(MENTION_LIMIT)
    calls.get_users_by_usernames.return_value = [CAROL]

    assert await mentioned_users(session, "text", author_id=AUTHOR.id) == [CAROL]

    calls.get_users_by_usernames.assert_awaited_once_with(session, _names(MENTION_LIMIT))


async def test_mention_limit_over_ten_no_lookup(session: AsyncSession, calls: Calls) -> None:
    calls.linked_usernames.return_value = _names(MENTION_LIMIT + 1)

    assert await mentioned_users(session, "text", author_id=AUTHOR.id) == []

    calls.get_users_by_usernames.assert_not_awaited()


async def test_mention_limit_case_variants_count_once(session: AsyncSession, calls: Calls) -> None:
    calls.linked_usernames.return_value = [*_names(MENTION_LIMIT), "USER0", "User1"]
    calls.get_users_by_usernames.return_value = [CAROL]

    assert await mentioned_users(session, "text", author_id=AUTHOR.id) == [CAROL]

    calls.get_users_by_usernames.assert_awaited_once_with(session, _names(MENTION_LIMIT))


async def test_mention_limit_counts_unknown_names(session: AsyncSession, calls: Calls) -> None:
    # the lookup would find only one of them; the limit counts all
    calls.linked_usernames.return_value = ["carol", *_names(MENTION_LIMIT)]
    calls.get_users_by_usernames.return_value = [CAROL]

    assert await mentioned_users(session, "text", author_id=AUTHOR.id) == []

    calls.get_users_by_usernames.assert_not_awaited()


async def test_mention_limit_keeps_reply(session: AsyncSession, calls: Calls) -> None:
    calls.linked_usernames.return_value = _names(MENTION_LIMIT + 1)

    await notify_comment(session, comment=_comment("text"), post=_post(), parent=_parent())

    assert _added(calls) == [(PARENT_OWNER.id, NotificationKind.COMMENT_REPLY)]


async def test_notify_post_mentions(session: AsyncSession, calls: Calls) -> None:
    calls.linked_usernames.return_value = ["Carol", "Dave"]
    calls.get_users_by_usernames.return_value = [CAROL, DAVE]

    await notify_post(session, post=_post(owner=AUTHOR, text="@Carol @Dave"))

    assert calls.add_notification.await_args_list == [
        call(session, recipient_id=CAROL.id, kind=NotificationKind.MENTION, post_id=POST_ID),
        call(session, recipient_id=DAVE.id, kind=NotificationKind.MENTION, post_id=POST_ID),
    ]


async def test_notify_post_no_self(session: AsyncSession, calls: Calls) -> None:
    calls.linked_usernames.return_value = ["Author"]
    calls.get_users_by_usernames.return_value = [AUTHOR]

    await notify_post(session, post=_post(owner=AUTHOR, text="@Author"))

    calls.add_notification.assert_not_awaited()


async def test_sync_adds_new_mention(session: AsyncSession, calls: Calls) -> None:
    calls.linked_usernames.return_value = ["Carol"]
    calls.get_users_by_usernames.return_value = [CAROL]

    await sync_comment_mentions(session, comment=_comment("@Carol"))

    calls.item_notifications.assert_awaited_once_with(session, comment_id=COMMENT_ID)
    calls.add_notification.assert_awaited_once_with(
        session, recipient_id=CAROL.id, kind=NotificationKind.MENTION, comment_id=COMMENT_ID
    )
    calls.delete_mention_notifications.assert_not_awaited()


async def test_sync_removes_dropped_mention(session: AsyncSession, calls: Calls) -> None:
    # the data layer deletes the row whether or not it was read
    calls.item_notifications.return_value = {CAROL.id: NotificationKind.MENTION}

    await sync_comment_mentions(session, comment=_comment("no mentions"))

    calls.delete_mention_notifications.assert_awaited_once_with(
        session, recipient_ids={CAROL.id}, comment_id=COMMENT_ID
    )
    calls.add_notification.assert_not_awaited()


async def test_sync_keeps_existing_mention(session: AsyncSession, calls: Calls) -> None:
    calls.item_notifications.return_value = {CAROL.id: NotificationKind.MENTION}
    calls.linked_usernames.return_value = ["Carol"]
    calls.get_users_by_usernames.return_value = [CAROL]

    await sync_comment_mentions(session, comment=_comment("@Carol"))

    calls.add_notification.assert_not_awaited()
    calls.delete_mention_notifications.assert_not_awaited()


async def test_sync_leaves_reply_rows(session: AsyncSession, calls: Calls) -> None:
    calls.item_notifications.return_value = {
        PARENT_OWNER.id: NotificationKind.COMMENT_REPLY,
        CAROL.id: NotificationKind.MENTION,
    }

    await sync_comment_mentions(session, comment=_comment("no mentions"))

    calls.delete_mention_notifications.assert_awaited_once_with(
        session, recipient_ids={CAROL.id}, comment_id=COMMENT_ID
    )


async def test_sync_mention_of_reply_recipient_adds_nothing(
    session: AsyncSession, calls: Calls
) -> None:
    calls.item_notifications.return_value = {PARENT_OWNER.id: NotificationKind.COMMENT_REPLY}
    calls.linked_usernames.return_value = ["ParentOwner"]
    calls.get_users_by_usernames.return_value = [PARENT_OWNER]

    await sync_comment_mentions(session, comment=_comment("@ParentOwner"))

    calls.add_notification.assert_not_awaited()
    calls.delete_mention_notifications.assert_not_awaited()


async def test_sync_remove_then_readd(session: AsyncSession, calls: Calls) -> None:
    order = MagicMock()
    order.attach_mock(calls.delete_mention_notifications, "delete")
    order.attach_mock(calls.add_notification, "add")
    calls.item_notifications.side_effect = [{CAROL.id: NotificationKind.MENTION}, {}]
    calls.get_users_by_usernames.side_effect = [[], [CAROL]]

    await sync_comment_mentions(session, comment=_comment("none"))
    calls.linked_usernames.return_value = ["Carol"]
    await sync_comment_mentions(session, comment=_comment("@Carol"))

    assert order.mock_calls == [
        call.delete(session, recipient_ids={CAROL.id}, comment_id=COMMENT_ID),
        call.add(
            session, recipient_id=CAROL.id, kind=NotificationKind.MENTION, comment_id=COMMENT_ID
        ),
    ]


async def test_sync_over_limit_deletes_mentions(session: AsyncSession, calls: Calls) -> None:
    calls.item_notifications.return_value = {CAROL.id: NotificationKind.MENTION}
    calls.linked_usernames.return_value = _names(MENTION_LIMIT + 1)
    calls.get_users_by_usernames.return_value = [CAROL]

    await sync_comment_mentions(session, comment=_comment("text"))

    calls.delete_mention_notifications.assert_awaited_once_with(
        session, recipient_ids={CAROL.id}, comment_id=COMMENT_ID
    )
    calls.add_notification.assert_not_awaited()


async def test_sync_back_under_limit_adds(session: AsyncSession, calls: Calls) -> None:
    calls.linked_usernames.return_value = _names(MENTION_LIMIT)
    calls.get_users_by_usernames.return_value = [CAROL]

    await sync_comment_mentions(session, comment=_comment("text"))

    calls.add_notification.assert_awaited_once_with(
        session, recipient_id=CAROL.id, kind=NotificationKind.MENTION, comment_id=COMMENT_ID
    )


async def test_sync_post_adds_and_removes(session: AsyncSession, calls: Calls) -> None:
    calls.item_notifications.return_value = {DAVE.id: NotificationKind.MENTION}
    calls.linked_usernames.return_value = ["Carol"]
    calls.get_users_by_usernames.return_value = [CAROL]

    await sync_post_mentions(session, post=_post(owner=AUTHOR, text="@Carol"))

    calls.item_notifications.assert_awaited_once_with(session, post_id=POST_ID)
    calls.delete_mention_notifications.assert_awaited_once_with(
        session, recipient_ids={DAVE.id}, post_id=POST_ID
    )
    calls.add_notification.assert_awaited_once_with(
        session, recipient_id=CAROL.id, kind=NotificationKind.MENTION, post_id=POST_ID
    )


async def test_sync_post_keeps_existing_mention(session: AsyncSession, calls: Calls) -> None:
    calls.item_notifications.return_value = {CAROL.id: NotificationKind.MENTION}
    calls.linked_usernames.return_value = ["Carol"]
    calls.get_users_by_usernames.return_value = [CAROL]

    await sync_post_mentions(session, post=_post(owner=AUTHOR, text="@Carol"))

    calls.add_notification.assert_not_awaited()
    calls.delete_mention_notifications.assert_not_awaited()


RECIPIENT = Viewer(id=5, username="Recipient", is_admin=False, grants=frozenset(), ban=None)
CREATED = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


@pytest.fixture
def mock_session() -> MagicMock:
    return MagicMock(spec=AsyncSession)


@pytest.fixture
def service(mock_session: MagicMock) -> NotificationService:
    return NotificationService(cast(AsyncSession, mock_session))


def _row(
    row_id: int,
    *,
    kind: NotificationKind = NotificationKind.COMMENT_REPLY,
    comment_text: str | None = "Hi",
    comment_html: str | None = "<p>Hi</p>\n",
    post: Post | None = None,
    on_post: bool = False,
) -> Notification:
    """Build a notification for a comment on a post, or with `on_post`, for the post's text."""
    group = Group(id=1, path="anime")
    the_post = post or Post(
        id=POST_ID, slug="abc12", title="A title", user_id=RECIPIENT.id, text="Body", group=group
    )
    the_post.group = group
    row = Notification(id=row_id, slug=f"n{row_id:07d}", kind=kind, created_at=CREATED)
    if on_post:
        row.post = the_post
        return row
    comment = Comment(
        id=row_id,
        slug=f"c{row_id:05d}",
        user_id=AUTHOR.id,
        text=comment_text,
        text_html=comment_html,
    )
    comment.post = the_post
    comment.user = AUTHOR
    row.comment = comment
    return row


async def test_page_first_lists_unread_and_read(
    service: NotificationService, mock_session: MagicMock, calls: Calls
) -> None:
    calls.list_unread_notifications.return_value = [_row(1), _row(2, kind=NotificationKind.MENTION)]
    calls.list_read_notifications.return_value = ReadNotificationPage(
        [_row(3, kind=NotificationKind.POST_REPLY)], None, None, first_page=True
    )

    page = await service.page(RECIPIENT, None, None)

    calls.list_unread_notifications.assert_awaited_once_with(mock_session, 5)
    calls.list_read_notifications.assert_awaited_once_with(
        mock_session, 5, limit=NOTIFICATIONS_PER_PAGE, after=None, before=None
    )
    assert [(v.kind, v.text, v.new) for v in page.unread] == [
        ("comment_reply", "replied to your comment", True),
        ("mention", "mentioned you", True),
    ]
    assert [(v.kind, v.text, v.new) for v in page.read] == [
        ("post_reply", "commented on your post", False)
    ]
    view = page.unread[0]
    assert view.created_at == CREATED
    assert view.comment is not None
    assert view.post is view.comment.post
    assert view.content_html == "<p>Hi</p>\n"
    assert view.url == "/~anime/abc12/a_title#comment-c00001"
    assert page.next_after is None


async def test_page_marks_only_shown(
    service: NotificationService, mock_session: MagicMock, calls: Calls
) -> None:
    calls.list_unread_notifications.return_value = [_row(1), _row(2)]
    calls.list_read_notifications.return_value = ReadNotificationPage(
        [_row(3)], None, None, first_page=True
    )

    await service.page(RECIPIENT, None, None)

    calls.mark_notifications_read.assert_awaited_once()
    assert calls.mark_notifications_read.await_args is not None
    assert calls.mark_notifications_read.await_args.args == (mock_session, [1, 2])
    assert calls.mark_notifications_read.await_args.kwargs["at"].tzinfo is UTC
    mock_session.commit.assert_awaited_once()


async def test_page_nothing_unread_no_write(
    service: NotificationService, mock_session: MagicMock, calls: Calls
) -> None:
    calls.list_read_notifications.return_value = ReadNotificationPage(
        [_row(3)], None, None, first_page=True
    )

    await service.page(RECIPIENT, None, None)

    calls.mark_notifications_read.assert_not_awaited()
    mock_session.commit.assert_not_awaited()


async def test_page_after_has_no_unread_and_marks_nothing(
    service: NotificationService, mock_session: MagicMock, calls: Calls
) -> None:
    calls.list_read_notifications.return_value = ReadNotificationPage(
        [_row(3)], None, "n0000003", first_page=False
    )

    page = await service.page(RECIPIENT, "n0000009", None)

    calls.list_unread_notifications.assert_not_awaited()
    calls.list_read_notifications.assert_awaited_once_with(
        mock_session, 5, limit=NOTIFICATIONS_PER_PAGE, after="n0000009", before=None
    )
    assert page.unread == []
    assert len(page.read) == 1
    assert page.prev_before == "n0000003"
    calls.mark_notifications_read.assert_not_awaited()
    mock_session.commit.assert_not_awaited()


async def test_page_next_after(service: NotificationService, calls: Calls) -> None:
    calls.list_read_notifications.return_value = ReadNotificationPage(
        [_row(3)], "n0000003", None, first_page=True
    )

    page = await service.page(RECIPIENT, None, None)

    assert page.next_after == "n0000003"
    assert page.prev_before is None


async def test_page_before(
    service: NotificationService, mock_session: MagicMock, calls: Calls
) -> None:
    calls.list_read_notifications.return_value = ReadNotificationPage(
        [_row(3)], "n0000003", "n0000003", first_page=False
    )

    page = await service.page(RECIPIENT, None, "n0000002")

    calls.list_read_notifications.assert_awaited_once_with(
        mock_session, 5, limit=NOTIFICATIONS_PER_PAGE, after=None, before="n0000002"
    )
    calls.list_unread_notifications.assert_not_awaited()
    assert page.unread == []
    assert [view.new for view in page.read] == [False]
    assert (page.next_after, page.prev_before) == ("n0000003", "n0000003")
    calls.mark_notifications_read.assert_not_awaited()
    mock_session.commit.assert_not_awaited()


async def test_page_before_reaches_start(
    service: NotificationService, mock_session: MagicMock, calls: Calls
) -> None:
    calls.list_unread_notifications.return_value = [_row(1)]
    calls.list_read_notifications.return_value = ReadNotificationPage(
        [_row(3)], None, None, first_page=True
    )

    page = await service.page(RECIPIENT, None, "n0000002")

    calls.list_unread_notifications.assert_awaited_once_with(mock_session, 5)
    assert [view.new for view in page.unread] == [True]
    assert [view.new for view in page.read] == [False]
    assert page.prev_before is None
    assert calls.mark_notifications_read.await_args is not None
    assert calls.mark_notifications_read.await_args.args == (mock_session, [1])
    mock_session.commit.assert_awaited_once()


async def test_page_bad_cursor_raises(
    service: NotificationService, mock_session: MagicMock, calls: Calls
) -> None:
    calls.list_read_notifications.side_effect = NotificationNotFound("nope")

    with pytest.raises(NotificationNotFound):
        await service.page(RECIPIENT, "nope", None)

    calls.mark_notifications_read.assert_not_awaited()
    mock_session.commit.assert_not_awaited()


async def test_page_live_render_when_no_stored_html(
    service: NotificationService, mock_session: MagicMock, calls: Calls
) -> None:
    calls.list_unread_notifications.return_value = [
        _row(1, comment_text="**bold**", comment_html=None)
    ]

    page = await service.page(RECIPIENT, None, None)

    calls.list_group_paths.assert_awaited_once_with(mock_session)
    assert "<strong>bold</strong>" in page.unread[0].content_html


async def test_page_stored_html_skips_group_paths(
    service: NotificationService, calls: Calls
) -> None:
    calls.list_unread_notifications.return_value = [_row(1)]

    await service.page(RECIPIENT, None, None)

    calls.list_group_paths.assert_not_awaited()


async def test_page_post_mention(service: NotificationService, calls: Calls) -> None:
    post = Post(
        id=POST_ID,
        slug="abc12",
        title="A title",
        user_id=AUTHOR.id,
        text="Hello @Recipient",
        text_html=None,
    )
    post.user = AUTHOR
    calls.list_unread_notifications.return_value = [
        _row(1, kind=NotificationKind.MENTION, post=post, on_post=True)
    ]

    page = await service.page(RECIPIENT, None, None)

    view = page.unread[0]
    assert view.comment is None
    assert view.post is post
    assert "Hello" in view.content_html
    assert view.url == "/~anime/abc12/a_title"


async def test_page_item_without_text(service: NotificationService, calls: Calls) -> None:
    calls.list_unread_notifications.return_value = [_row(1, comment_text=None, comment_html=None)]

    page = await service.page(RECIPIENT, None, None)

    assert page.unread[0].content_html == ""
    calls.list_group_paths.assert_not_awaited()


async def test_page_post_visible_flag(service: NotificationService, calls: Calls) -> None:
    visible = _row(1)
    hidden_post = Post(
        id=4,
        slug="del123",
        title="Gone",
        user_id=AUTHOR.id,
        text="x",
        deleted_at=CREATED,
    )
    hidden = _row(2, post=hidden_post)
    calls.list_unread_notifications.return_value = [visible, hidden]

    page = await service.page(RECIPIENT, None, None)

    assert [v.post_visible for v in page.unread] == [True, False]
    assert page.unread[1].url == "/~anime/del123#comment-c00002"


async def test_unread_count_passthrough(
    service: NotificationService, mock_session: MagicMock, calls: Calls
) -> None:
    calls.count_unread_notifications.return_value = 4

    assert await service.unread_count(RECIPIENT) == 4

    calls.count_unread_notifications.assert_awaited_once_with(mock_session, 5)
