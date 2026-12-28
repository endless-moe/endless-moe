import re
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.engine import Result
from sqlalchemy.exc import IntegrityError

from endless_moe.data import notifications
from endless_moe.data.notifications import (
    NotificationNotFound,
    ReadNotificationPage,
    add_notification,
    count_unread_notifications,
    delete_mention_notifications,
    delete_user_notifications,
    item_notifications,
    list_read_notifications,
    list_unread_notifications,
    mark_notifications_read,
)
from endless_moe.errors import NotFound
from endless_moe.models import Notification
from endless_moe.models.notification import NotificationKind
from tests.unit.data.statements import executed, params, sql
from tests.unit.mocks import patch_calls

CREATED = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


def _cursor_result(row: object | None) -> MagicMock:
    result: MagicMock = create_autospec(Result, instance=True)
    result.one_or_none.return_value = row
    return result


async def _read(
    session: MagicMock, *, limit: int = 25, after: str | None = None, before: str | None = None
) -> ReadNotificationPage:
    return await list_read_notifications(session, 7, limit=limit, after=after, before=before)


@pytest.fixture
def insert_with_slug(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = patch_calls(monkeypatch, notifications, "insert_with_slug").insert_with_slug
    mock.return_value = Notification(id=5)
    return mock


def test_not_found_is_not_found() -> None:
    error = NotificationNotFound("abcd1234")

    assert isinstance(error, NotFound)
    assert error.slug == "abcd1234"


async def test_add_notification_comment(session: MagicMock, insert_with_slug: MagicMock) -> None:
    await add_notification(
        session,
        recipient_id=7,
        kind=NotificationKind.COMMENT_REPLY,
        comment_id=3,
    )

    insert_with_slug.assert_awaited_once_with(
        session,
        Notification,
        recipient_id=7,
        kind=NotificationKind.COMMENT_REPLY,
        comment_id=3,
        post_id=None,
    )
    session.commit.assert_not_awaited()


async def test_add_notification_post(session: MagicMock, insert_with_slug: MagicMock) -> None:
    await add_notification(session, recipient_id=7, kind=NotificationKind.MENTION, post_id=4)

    assert insert_with_slug.await_args is not None
    kwargs = insert_with_slug.await_args.kwargs
    assert (kwargs["kind"], kwargs["comment_id"], kwargs["post_id"]) == (
        NotificationKind.MENTION,
        None,
        4,
    )


async def test_add_notification_duplicate_raises(
    session: MagicMock, insert_with_slug: MagicMock
) -> None:
    insert_with_slug.side_effect = IntegrityError("insert", {}, Exception("duplicate"))

    with pytest.raises(IntegrityError):
        await add_notification(
            session,
            recipient_id=7,
            kind=NotificationKind.MENTION,
            comment_id=3,
        )


async def test_item_notifications_comment(session: MagicMock) -> None:
    session.execute.return_value = [
        SimpleNamespace(recipient_id=7, kind="mention"),
        SimpleNamespace(recipient_id=8, kind="comment_reply"),
    ]

    result = await item_notifications(session, comment_id=3)

    assert result == {7: "mention", 8: "comment_reply"}
    compiled = sql(executed(session))
    assert compiled.endswith("WHERE notifications.comment_id = %(comment_id_1)s::BIGINT")
    assert params(executed(session)) == {"comment_id_1": 3}


async def test_item_notifications_post(session: MagicMock) -> None:
    session.execute.return_value = []

    assert await item_notifications(session, post_id=4) == {}

    assert sql(executed(session)).endswith("WHERE notifications.post_id = %(post_id_1)s::BIGINT")
    assert params(executed(session)) == {"post_id_1": 4}


async def test_delete_mention_notifications_only_mentions(session: MagicMock) -> None:
    await delete_mention_notifications(session, recipient_ids={9, 7}, comment_id=3)

    statement = executed(session)
    compiled = sql(statement)
    assert compiled.startswith("DELETE FROM notifications WHERE notifications.comment_id =")
    assert "notifications.recipient_id IN (__[POSTCOMPILE_recipient_id_1])" in compiled
    assert "notifications.kind = %(kind_1)s::VARCHAR" in compiled
    bound = params(statement)
    assert bound["kind_1"] == "mention"
    assert [7, 9] in bound.values()
    session.commit.assert_not_awaited()


async def test_delete_mention_notifications_post(session: MagicMock) -> None:
    await delete_mention_notifications(session, recipient_ids={7}, post_id=4)

    compiled = sql(executed(session))
    assert compiled.startswith("DELETE FROM notifications WHERE notifications.post_id =")
    assert "comment_id" not in compiled


async def test_delete_mention_notifications_no_recipients(session: MagicMock) -> None:
    await delete_mention_notifications(session, recipient_ids=set(), post_id=4)

    session.execute.assert_not_awaited()


async def test_list_unread_notifications(session: MagicMock) -> None:
    rows = [Notification(slug="a1"), Notification(slug="a2")]
    session.scalars.return_value = rows

    assert await list_unread_notifications(session, 7) == rows

    statement = session.scalars.await_args.args[0]
    compiled = sql(statement)
    assert "notifications.recipient_id = %(recipient_id_1)s::BIGINT" in compiled
    assert "notifications.read_at IS NULL" in compiled
    assert "LIMIT" not in compiled
    assert compiled.endswith("ORDER BY notifications.created_at DESC, notifications.id DESC")
    assert params(statement)["recipient_id_1"] == 7


async def test_list_notifications_loads_relations(session: MagicMock) -> None:
    session.scalars.return_value = []

    await list_unread_notifications(session, 7)

    compiled = sql(session.scalars.await_args.args[0])
    # the comment with its author and its post with the group; the post with its group and author
    comment_join = re.search(
        r"LEFT OUTER JOIN \(comments AS (\w+) ([^()]*)\) ON \1\.id = notifications\.comment_id",
        compiled,
    )
    assert comment_join is not None
    comments, inner = comment_join.groups()
    assert re.search(rf"JOIN users AS \w+ ON \w+\.id = {comments}\.user_id", inner)
    comment_post = re.search(rf"JOIN posts AS (\w+) ON \1\.id = {comments}\.post_id", inner)
    assert comment_post is not None
    assert re.search(rf"JOIN groups AS \w+ ON \w+\.id = {comment_post[1]}\.group_id", inner)
    post_join = re.search(
        r"LEFT OUTER JOIN \(posts AS (\w+) ([^()]*)\) ON \1\.id = notifications\.post_id", compiled
    )
    assert post_join is not None
    posts, inner = post_join.groups()
    assert re.search(rf"JOIN users AS \w+ ON \w+\.id = {posts}\.user_id", inner)
    assert re.search(rf"JOIN groups AS \w+ ON \w+\.id = {posts}\.group_id", inner)


async def test_list_notifications_filters_hidden(session: MagicMock) -> None:
    session.scalars.return_value = []

    await list_unread_notifications(session, 7)

    compiled = sql(session.scalars.await_args.args[0])
    # a comment item must itself be neither deleted nor removed; the comment's post may be
    assert re.search(
        r"EXISTS \(SELECT 1 FROM comments WHERE comments\.id = notifications\.comment_id"
        r" AND comments\.deleted_at IS NULL AND comments\.removed_at IS NULL\)",
        compiled,
    )
    assert re.search(
        r"EXISTS \(SELECT 1 FROM posts WHERE posts\.id = notifications\.post_id"
        r" AND posts\.deleted_at IS NULL AND posts\.removed_at IS NULL\)",
        compiled,
    )
    assert re.search(r"\)\) OR \(EXISTS \(", compiled)
    assert compiled.count("deleted_at IS NULL") == 2
    assert compiled.count("removed_at IS NULL") == 2


async def test_count_matches_list_filter(session: MagicMock) -> None:
    session.scalars.return_value = []
    session.scalar.return_value = 3
    await list_unread_notifications(session, 7)

    assert await count_unread_notifications(session, 7) == 3

    count_sql = sql(session.scalar.await_args.args[0])
    list_sql = sql(session.scalars.await_args.args[0])
    assert count_sql.startswith("SELECT count(*) AS count_1 FROM notifications WHERE ")
    where = count_sql.removeprefix("SELECT count(*) AS count_1 FROM notifications ")
    # joinedload adds joins and a new alias numbering only to the list; the filter is shared
    assert where in re.sub(r"LEFT OUTER JOIN .*? WHERE ", "WHERE ", list_sql).split(" ORDER BY")[0]


async def test_count_none_is_zero(session: MagicMock) -> None:
    session.scalar.return_value = None

    assert await count_unread_notifications(session, 7) == 0


async def test_list_read_notifications_first_page(session: MagicMock) -> None:
    rows = [Notification(slug="a1"), Notification(slug="a2")]
    session.scalars.return_value = rows

    assert await _read(session, limit=2) == ReadNotificationPage(rows, None, None, first_page=True)

    statement = session.scalars.await_args.args[0]
    compiled = sql(statement)
    assert "notifications.read_at IS NOT NULL" in compiled
    assert "notifications.read_at IS NULL" not in compiled
    assert compiled.endswith(
        "ORDER BY notifications.created_at DESC, notifications.id DESC LIMIT %(param_1)s::INTEGER"
    )
    assert params(statement)["param_1"] == 3  # limit + 1
    assert "EXISTS (SELECT 1 FROM comments" in compiled
    session.execute.assert_not_awaited()


async def test_list_read_cursor(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(created_at=CREATED, id=9))
    session.scalars.return_value = [
        Notification(slug="a1"),
        Notification(slug="a2"),
        Notification(slug="a3"),
    ]

    page = await _read(session, limit=2, after="A2")

    assert [row.slug for row in page.rows] == ["a1", "a2"]
    assert page.next_after == "a2"
    assert page.prev_before == "a1"
    assert page.first_page is False
    cursor_query = executed(session)
    assert sql(cursor_query) == (
        "SELECT notifications.created_at, notifications.id FROM notifications"
        " WHERE notifications.slug = %(slug_1)s::VARCHAR"
        " AND notifications.recipient_id = %(recipient_id_1)s::BIGINT"
    )
    assert params(cursor_query) == {"slug_1": "a2", "recipient_id_1": 7}
    statement = session.scalars.await_args.args[0]
    assert "AND (notifications.created_at, notifications.id) < (" in sql(statement)
    values = params(statement).values()
    assert CREATED in values
    assert 9 in values


async def test_list_read_cursor_last_page(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(created_at=CREATED, id=9))
    session.scalars.return_value = [Notification(slug="a1"), Notification(slug="a2")]

    assert (await _read(session, limit=2, after="a9")).next_after is None


async def test_list_read_cursor_past_the_end(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(created_at=CREATED, id=9))
    session.scalars.return_value = []

    page = await _read(session, limit=2, after="a9")

    assert page == ReadNotificationPage([], None, None, first_page=False)


async def test_list_read_before(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(created_at=CREATED, id=9))
    # oldest first, as the reversed query returns them
    session.scalars.return_value = [
        Notification(slug="a3"),
        Notification(slug="a2"),
        Notification(slug="a1"),
    ]

    page = await _read(session, limit=2, before="A4")

    assert [row.slug for row in page.rows] == ["a2", "a3"]
    assert page.next_after == "a3"
    assert page.prev_before == "a2"
    assert page.first_page is False
    assert params(executed(session))["slug_1"] == "a4"
    statement = session.scalars.await_args.args[0]
    compiled = sql(statement)
    assert "AND (notifications.created_at, notifications.id) > (" in compiled
    assert "ORDER BY notifications.created_at ASC, notifications.id ASC LIMIT" in compiled
    values = params(statement).values()
    assert CREATED in values
    assert 3 in values  # limit + 1


async def test_list_read_before_reaches_start(session: MagicMock) -> None:
    session.execute.return_value = _cursor_result(SimpleNamespace(created_at=CREATED, id=9))
    first_page = [Notification(slug="a1"), Notification(slug="a2"), Notification(slug="a3")]
    session.scalars.side_effect = [[Notification(slug="a1")], first_page]

    page = await _read(session, limit=2, before="a2")

    assert page == ReadNotificationPage(first_page[:2], "a2", None, first_page=True)
    assert session.scalars.await_count == 2
    compiled = sql(session.scalars.await_args_list[1].args[0])
    assert "(notifications.created_at, notifications.id)" not in compiled
    assert compiled.endswith(
        "ORDER BY notifications.created_at DESC, notifications.id DESC LIMIT %(param_1)s::INTEGER"
    )
    session.execute.assert_awaited_once()


@pytest.mark.parametrize(("after", "before"), [("zzzzzzzz", None), (None, "zzzzzzzz")])
async def test_list_read_unknown_or_other_recipients(
    session: MagicMock, after: str | None, before: str | None
) -> None:
    session.execute.return_value = _cursor_result(None)

    with pytest.raises(NotificationNotFound) as raised:
        await _read(session, after=after, before=before)

    assert raised.value.slug == "zzzzzzzz"
    session.scalars.assert_not_awaited()


@pytest.mark.parametrize("after", ["", "a\x002", "gone"])
async def test_list_read_cursor_not_a_slug(session: MagicMock, after: str) -> None:
    with pytest.raises(NotificationNotFound):
        await _read(session, after=after)

    session.execute.assert_not_awaited()
    session.scalars.assert_not_awaited()


async def test_mark_notifications_read(session: MagicMock) -> None:
    await mark_notifications_read(session, [3, 1], at=CREATED)

    statement = executed(session)
    compiled = sql(statement)
    assert compiled.startswith("UPDATE notifications SET read_at=")
    assert "notifications.id IN (__[POSTCOMPILE_id_1])" in compiled
    assert "notifications.read_at IS NULL" in compiled
    bound = params(statement)
    assert bound["read_at"] == CREATED
    assert [3, 1] in bound.values()
    session.commit.assert_not_awaited()


async def test_mark_notifications_read_none(session: MagicMock) -> None:
    await mark_notifications_read(session, [], at=CREATED)

    session.execute.assert_not_awaited()


async def test_delete_user_notifications(session: MagicMock) -> None:
    await delete_user_notifications(session, recipient_id=7)

    statement = executed(session)
    assert sql(statement) == (
        "DELETE FROM notifications WHERE notifications.recipient_id = %(recipient_id_1)s::BIGINT"
    )
    assert params(statement) == {"recipient_id_1": 7}
    session.commit.assert_not_awaited()
