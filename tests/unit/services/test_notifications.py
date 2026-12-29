from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest

from endless_moe.data.notifications import NotificationNotFound, ReadNotificationPage
from endless_moe.models import Comment, Notification, Post
from endless_moe.models.notification import NotificationKind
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
from tests.unit.builders import UserFields, make_comment, make_post, make_user, make_viewer
from tests.unit.mocks import patch_calls

# the builders' default author wrote the new or edited item: user 3, comment 5, post 1
AUTHOR_ID = 3
RECIPIENT = make_viewer(id=7)
AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    calls = patch_calls(
        monkeypatch,
        notifications_module,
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
def service(session: MagicMock) -> NotificationService:
    return NotificationService(session)


def _added(calls: SimpleNamespace) -> list[tuple[int, str]]:
    return [
        (c.kwargs["recipient_id"], c.kwargs["kind"]) for c in calls.add_notification.await_args_list
    ]


def _names(count: int) -> list[str]:
    return [f"user{n}" for n in range(count)]


# new comments and posts


@pytest.mark.parametrize("removed_at", [None, AT], ids=["live-parent", "removed-parent"])
async def test_notify_comment_reply(
    session: MagicMock, calls: SimpleNamespace, comment: Comment, removed_at: datetime | None
) -> None:
    post = make_post(user=make_user(id=8))
    parent = make_comment(id=4, user=make_user(id=9), removed_at=removed_at)

    await notify_comment(session, comment=comment, post=post, parent=parent)

    # the post's author, user 8, isn't notified
    calls.add_notification.assert_awaited_once_with(
        session, recipient_id=9, kind=NotificationKind.COMMENT_REPLY, comment_id=5
    )


@pytest.mark.parametrize("removed_at", [None, AT], ids=["live-post", "removed-post"])
async def test_notify_comment_top_level(
    session: MagicMock, calls: SimpleNamespace, comment: Comment, removed_at: datetime | None
) -> None:
    post = make_post(user=make_user(id=8), removed_at=removed_at)

    await notify_comment(session, comment=comment, post=post, parent=None)

    calls.add_notification.assert_awaited_once_with(
        session, recipient_id=8, kind=NotificationKind.POST_REPLY, comment_id=5
    )


@pytest.mark.parametrize(
    "parent_author",
    [{"id": AUTHOR_ID}, {"id": 9, "username": None, "deleted_at": AT}],
    ids=["self", "deleted"],
)
async def test_notify_comment_skips_parent_author(
    session: MagicMock, calls: SimpleNamespace, comment: Comment, parent_author: UserFields
) -> None:
    post = make_post(user=make_user(id=8))
    parent = make_comment(id=4, user=make_user(**parent_author))

    await notify_comment(session, comment=comment, post=post, parent=parent)

    calls.add_notification.assert_not_awaited()


@pytest.mark.parametrize(
    "post_author",
    [{"id": AUTHOR_ID}, {"id": 8, "username": None, "deleted_at": AT}],
    ids=["self", "deleted"],
)
async def test_notify_comment_skips_post_author(
    session: MagicMock, calls: SimpleNamespace, comment: Comment, post_author: UserFields
) -> None:
    post = make_post(user=make_user(**post_author))

    await notify_comment(session, comment=comment, post=post, parent=None)

    calls.add_notification.assert_not_awaited()


async def test_notify_comment_no_self_mention(
    session: MagicMock, calls: SimpleNamespace, comment: Comment
) -> None:
    calls.linked_usernames.return_value = ["someone"]
    calls.get_users_by_usernames.return_value = [comment.user]

    await notify_comment(
        session, comment=comment, post=make_post(user=make_user(id=8)), parent=None
    )

    assert _added(calls) == [(8, NotificationKind.POST_REPLY)]


async def test_notify_comment_reply_beats_mention(
    session: MagicMock, calls: SimpleNamespace, comment: Comment
) -> None:
    parent = make_comment(id=4, user=make_user(id=9, username="ParentOwner"))
    calls.linked_usernames.return_value = ["ParentOwner"]
    calls.get_users_by_usernames.return_value = [parent.user]

    await notify_comment(
        session, comment=comment, post=make_post(user=make_user(id=8)), parent=parent
    )

    assert _added(calls) == [(9, NotificationKind.COMMENT_REPLY)]


async def test_notify_comment_mentions_others(
    session: MagicMock, calls: SimpleNamespace, comment: Comment
) -> None:
    parent = make_comment(id=4, user=make_user(id=9))
    calls.linked_usernames.return_value = ["Carol", "Dave"]
    calls.get_users_by_usernames.return_value = [make_user(id=21), make_user(id=22)]

    await notify_comment(
        session, comment=comment, post=make_post(user=make_user(id=8)), parent=parent
    )

    assert calls.add_notification.await_args_list == [
        call(session, recipient_id=9, kind=NotificationKind.COMMENT_REPLY, comment_id=5),
        call(session, recipient_id=21, kind=NotificationKind.MENTION, comment_id=5),
        call(session, recipient_id=22, kind=NotificationKind.MENTION, comment_id=5),
    ]


async def test_mention_limit_keeps_reply(
    session: MagicMock, calls: SimpleNamespace, comment: Comment
) -> None:
    parent = make_comment(id=4, user=make_user(id=9))
    calls.linked_usernames.return_value = _names(MENTION_LIMIT + 1)
    calls.get_users_by_usernames.return_value = [make_user(id=21)]

    await notify_comment(
        session, comment=comment, post=make_post(user=make_user(id=8)), parent=parent
    )

    assert _added(calls) == [(9, NotificationKind.COMMENT_REPLY)]


async def test_notify_post_mentions(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.linked_usernames.return_value = ["Carol", "Dave"]
    calls.get_users_by_usernames.return_value = [make_user(id=21), make_user(id=22)]

    await notify_post(session, post=make_post(id=1, text="@Carol @Dave"))

    assert calls.add_notification.await_args_list == [
        call(session, recipient_id=21, kind=NotificationKind.MENTION, post_id=1),
        call(session, recipient_id=22, kind=NotificationKind.MENTION, post_id=1),
    ]


async def test_notify_post_no_self(session: MagicMock, calls: SimpleNamespace) -> None:
    post = make_post(text="@SomeOne")
    calls.linked_usernames.return_value = ["SomeOne"]
    calls.get_users_by_usernames.return_value = [post.user]

    await notify_post(session, post=post)

    calls.add_notification.assert_not_awaited()


# mentioned users


@pytest.mark.parametrize(
    ("linked", "looked_up"),
    [
        # the lookup returns live users only
        (["Carol", "nobody", "gone"], ["carol", "nobody", "gone"]),
        (["Carol", "carol", "CAROL"], ["carol"]),
        (_names(MENTION_LIMIT), _names(MENTION_LIMIT)),
        ([*_names(MENTION_LIMIT), "USER0", "User1"], _names(MENTION_LIMIT)),
    ],
    ids=["unknown-and-deleted", "dedupe", "at-limit", "case-variants-count-once"],
)
async def test_mentioned_users(
    session: MagicMock, calls: SimpleNamespace, linked: list[str], looked_up: list[str]
) -> None:
    carol = make_user(id=21, username="Carol")
    calls.linked_usernames.return_value = linked
    calls.get_users_by_usernames.return_value = [carol]

    assert await mentioned_users(session, "text", author_id=AUTHOR_ID) == [carol]

    calls.linked_usernames.assert_called_once_with("text")
    calls.get_users_by_usernames.assert_awaited_once_with(session, looked_up)


@pytest.mark.parametrize(
    "linked",
    # only Carol exists, but unknown names count toward the limit too
    [_names(MENTION_LIMIT + 1), ["carol", *_names(MENTION_LIMIT)]],
    ids=["unknown", "one-known"],
)
async def test_mentioned_users_over_limit(
    session: MagicMock, calls: SimpleNamespace, linked: list[str]
) -> None:
    calls.linked_usernames.return_value = linked
    calls.get_users_by_usernames.return_value = [make_user(id=21, username="Carol")]

    assert await mentioned_users(session, "text", author_id=AUTHOR_ID) == []

    calls.get_users_by_usernames.assert_not_awaited()


async def test_mentioned_users_none_text(session: MagicMock, calls: SimpleNamespace) -> None:
    assert await mentioned_users(session, None, author_id=AUTHOR_ID) == []

    calls.linked_usernames.assert_not_called()
    calls.get_users_by_usernames.assert_not_awaited()


# edited comments and posts


@pytest.mark.parametrize("linked", [["Carol"], _names(MENTION_LIMIT)], ids=["one", "at-limit"])
async def test_sync_adds_new_mention(
    session: MagicMock, calls: SimpleNamespace, comment: Comment, linked: list[str]
) -> None:
    calls.linked_usernames.return_value = linked
    calls.get_users_by_usernames.return_value = [make_user(id=21)]

    await sync_comment_mentions(session, comment=comment)

    calls.item_notifications.assert_awaited_once_with(session, comment_id=5)
    calls.add_notification.assert_awaited_once_with(
        session, recipient_id=21, kind=NotificationKind.MENTION, comment_id=5
    )
    calls.delete_mention_notifications.assert_not_awaited()


@pytest.mark.parametrize(
    "existing",
    [
        {21: NotificationKind.MENTION},
        {9: NotificationKind.COMMENT_REPLY, 21: NotificationKind.MENTION},
    ],
    ids=["mention", "reply-and-mention"],
)
async def test_sync_removes_dropped_mention(
    session: MagicMock,
    calls: SimpleNamespace,
    comment: Comment,
    existing: dict[int, NotificationKind],
) -> None:
    # the data layer deletes the row whether or not it was read
    calls.item_notifications.return_value = existing

    await sync_comment_mentions(session, comment=comment)

    calls.delete_mention_notifications.assert_awaited_once_with(
        session, recipient_ids={21}, comment_id=5
    )
    calls.add_notification.assert_not_awaited()


@pytest.mark.parametrize("kind", [NotificationKind.MENTION, NotificationKind.COMMENT_REPLY])
async def test_sync_keeps_existing(
    session: MagicMock, calls: SimpleNamespace, comment: Comment, kind: NotificationKind
) -> None:
    calls.item_notifications.return_value = {21: kind}
    calls.linked_usernames.return_value = ["Carol"]
    calls.get_users_by_usernames.return_value = [make_user(id=21)]

    await sync_comment_mentions(session, comment=comment)

    calls.add_notification.assert_not_awaited()
    calls.delete_mention_notifications.assert_not_awaited()


async def test_sync_remove_then_readd(
    session: MagicMock, calls: SimpleNamespace, comment: Comment
) -> None:
    order = MagicMock()
    order.attach_mock(calls.delete_mention_notifications, "delete")
    order.attach_mock(calls.add_notification, "add")
    calls.item_notifications.side_effect = [{21: NotificationKind.MENTION}, {}]
    calls.get_users_by_usernames.side_effect = [[], [make_user(id=21)]]

    await sync_comment_mentions(session, comment=comment)
    calls.linked_usernames.return_value = ["Carol"]
    await sync_comment_mentions(session, comment=comment)

    assert order.mock_calls == [
        call.delete(session, recipient_ids={21}, comment_id=5),
        call.add(session, recipient_id=21, kind=NotificationKind.MENTION, comment_id=5),
    ]


async def test_sync_over_limit_deletes_mentions(
    session: MagicMock, calls: SimpleNamespace, comment: Comment
) -> None:
    calls.item_notifications.return_value = {21: NotificationKind.MENTION}
    calls.linked_usernames.return_value = _names(MENTION_LIMIT + 1)
    calls.get_users_by_usernames.return_value = [make_user(id=21)]

    await sync_comment_mentions(session, comment=comment)

    calls.delete_mention_notifications.assert_awaited_once_with(
        session, recipient_ids={21}, comment_id=5
    )
    calls.add_notification.assert_not_awaited()


async def test_sync_post_adds_and_removes(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.item_notifications.return_value = {22: NotificationKind.MENTION}
    calls.linked_usernames.return_value = ["Carol"]
    calls.get_users_by_usernames.return_value = [make_user(id=21)]

    await sync_post_mentions(session, post=make_post(id=1, text="@Carol"))

    calls.item_notifications.assert_awaited_once_with(session, post_id=1)
    calls.delete_mention_notifications.assert_awaited_once_with(
        session, recipient_ids={22}, post_id=1
    )
    calls.add_notification.assert_awaited_once_with(
        session, recipient_id=21, kind=NotificationKind.MENTION, post_id=1
    )


async def test_sync_post_keeps_existing_mention(session: MagicMock, calls: SimpleNamespace) -> None:
    calls.item_notifications.return_value = {21: NotificationKind.MENTION}
    calls.linked_usernames.return_value = ["Carol"]
    calls.get_users_by_usernames.return_value = [make_user(id=21)]

    await sync_post_mentions(session, post=make_post(text="@Carol"))

    calls.add_notification.assert_not_awaited()
    calls.delete_mention_notifications.assert_not_awaited()


# the notifications page


def _row(
    row_id: int,
    *,
    kind: NotificationKind = NotificationKind.COMMENT_REPLY,
    comment: Comment | None = None,
    post: Post | None = None,
) -> Notification:
    """Return a notification about `comment` or, for a mention in a post's text, `post`."""
    return Notification(
        id=row_id,
        slug=f"n{row_id:07d}",
        kind=kind,
        created_at=AT,
        comment=comment,
        post=post,
    )


# a `before` page that reaches the start shows the full first page instead
@pytest.mark.parametrize("before", [None, "n0000002"], ids=["no-cursor", "before-reaches-start"])
async def test_page_first(
    service: NotificationService, session: MagicMock, calls: SimpleNamespace, before: str | None
) -> None:
    comment = make_comment(slug="cmt123", text="Hi", text_html="<p>Hi</p>\n")
    calls.list_unread_notifications.return_value = [
        _row(1, comment=comment),
        _row(2, kind=NotificationKind.MENTION, comment=comment),
    ]
    calls.list_read_notifications.return_value = ReadNotificationPage(
        [_row(3, kind=NotificationKind.POST_REPLY, comment=comment)],
        "n0000003",
        None,
        first_page=True,
    )

    page = await service.page(RECIPIENT, None, before)

    calls.list_unread_notifications.assert_awaited_once_with(session, 7)
    calls.list_read_notifications.assert_awaited_once_with(
        session, 7, limit=NOTIFICATIONS_PER_PAGE, after=None, before=before
    )
    assert [(v.kind, v.text, v.new) for v in page.unread] == [
        ("comment_reply", "replied to your comment", True),
        ("mention", "mentioned you", True),
    ]
    assert [(v.kind, v.text, v.new) for v in page.read] == [
        ("post_reply", "commented on your post", False)
    ]
    view = page.unread[0]
    assert view.created_at == AT
    assert view.comment is comment
    assert view.post is comment.post
    assert view.content_html == "<p>Hi</p>\n"
    assert view.url == "/~anime/abc123/ngnl_season_2_announced#comment-cmt123"
    assert (page.next_after, page.prev_before) == ("n0000003", None)
    # every item has stored HTML
    calls.list_group_paths.assert_not_awaited()
    # only the unread ones shown are marked
    calls.mark_notifications_read.assert_awaited_once()
    assert calls.mark_notifications_read.await_args is not None
    assert calls.mark_notifications_read.await_args.args == (session, [1, 2])
    assert calls.mark_notifications_read.await_args.kwargs["at"].tzinfo is UTC
    session.commit.assert_awaited_once()


async def test_page_first_nothing_unread(
    service: NotificationService, session: MagicMock, calls: SimpleNamespace, comment: Comment
) -> None:
    calls.list_read_notifications.return_value = ReadNotificationPage(
        [_row(3, comment=comment)], None, None, first_page=True
    )

    page = await service.page(RECIPIENT, None, None)

    assert (page.next_after, page.prev_before) == (None, None)
    calls.mark_notifications_read.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("after", "before", "next_after"),
    [("n0000009", None, None), (None, "n0000002", "n0000003")],
    ids=["after", "before"],
)
async def test_page_cursor(
    service: NotificationService,
    session: MagicMock,
    calls: SimpleNamespace,
    comment: Comment,
    after: str | None,
    before: str | None,
    next_after: str | None,
) -> None:
    calls.list_read_notifications.return_value = ReadNotificationPage(
        [_row(3, comment=comment)], next_after, "n0000003", first_page=False
    )

    page = await service.page(RECIPIENT, after, before)

    calls.list_unread_notifications.assert_not_awaited()
    calls.list_read_notifications.assert_awaited_once_with(
        session, 7, limit=NOTIFICATIONS_PER_PAGE, after=after, before=before
    )
    assert page.unread == []
    assert [view.new for view in page.read] == [False]
    assert (page.next_after, page.prev_before) == (next_after, "n0000003")
    calls.mark_notifications_read.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_page_unknown_cursor(
    service: NotificationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.list_read_notifications.side_effect = NotificationNotFound("nope")

    with pytest.raises(NotificationNotFound):
        await service.page(RECIPIENT, "nope", None)

    calls.mark_notifications_read.assert_not_awaited()
    session.commit.assert_not_awaited()


async def test_page_live_render_when_no_stored_html(
    service: NotificationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    comment = make_comment(text="**bold**", text_html=None)
    calls.list_unread_notifications.return_value = [_row(1, comment=comment)]

    page = await service.page(RECIPIENT, None, None)

    calls.list_group_paths.assert_awaited_once_with(session)
    assert "<strong>bold</strong>" in page.unread[0].content_html


async def test_page_post_mention(service: NotificationService, calls: SimpleNamespace) -> None:
    post = make_post(text="Hello @MyUser", text_html=None)
    calls.list_unread_notifications.return_value = [
        _row(1, kind=NotificationKind.MENTION, post=post)
    ]

    page = await service.page(RECIPIENT, None, None)

    view = page.unread[0]
    assert view.comment is None
    assert view.post is post
    assert "Hello" in view.content_html
    assert view.url == "/~anime/abc123/ngnl_season_2_announced"


async def test_page_item_without_text(service: NotificationService, calls: SimpleNamespace) -> None:
    comment = make_comment(text=None, text_html=None)
    calls.list_unread_notifications.return_value = [_row(1, comment=comment)]

    page = await service.page(RECIPIENT, None, None)

    assert page.unread[0].content_html == ""
    calls.list_group_paths.assert_not_awaited()


async def test_page_post_visible_flag(
    service: NotificationService, calls: SimpleNamespace, comment: Comment
) -> None:
    on_deleted_post = make_comment(slug="cmt456", post=make_post(slug="del123", deleted_at=AT))
    calls.list_unread_notifications.return_value = [
        _row(1, comment=comment),
        _row(2, comment=on_deleted_post),
    ]

    page = await service.page(RECIPIENT, None, None)

    assert [v.post_visible for v in page.unread] == [True, False]
    assert page.unread[1].url == "/~anime/del123#comment-cmt456"


async def test_unread_count_passthrough(
    service: NotificationService, session: MagicMock, calls: SimpleNamespace
) -> None:
    calls.count_unread_notifications.return_value = 4

    assert await service.unread_count(RECIPIENT) == 4

    calls.count_unread_notifications.assert_awaited_once_with(session, 7)
