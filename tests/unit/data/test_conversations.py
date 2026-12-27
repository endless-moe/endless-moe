from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, create_autospec

import pytest
from sqlalchemy.engine import CursorResult, Result

from endless_moe.data import conversations
from endless_moe.data.conversations import (
    APPEAL_UNIQUE_INDEXES,
    ConversationNotFound,
    ConversationRow,
    MessageNotFound,
    TeamInboxRow,
    appeal_conversation_slug,
    count_unread_conversations,
    count_unread_team_conversations,
    create_conversation,
    create_message,
    create_team_conversation,
    delete_user_messages,
    delete_user_subjects,
    get_conversation,
    get_team_conversation,
    list_conversations,
    list_messages,
    list_team_conversations,
    lock_message,
    mark_team_read,
    purge_deleted_messages,
    purge_deleted_subjects,
    team_conversation_slugs_for_bans,
    team_conversation_slugs_for_reports,
)
from endless_moe.errors import NotFound
from endless_moe.models import Conversation, ConversationParticipant, Message
from endless_moe.models.conversation import TeamKind, TeamState
from tests.unit.builders import make_user
from tests.unit.data.statements import executed, params, result_rows, sql
from tests.unit.mocks import patch_calls

AT = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)

UNREAD = (
    "EXISTS (SELECT * FROM messages "
    "WHERE messages.conversation_id = {p}.conversation_id "
    "AND (messages.team_kind IS NULL AND messages.author_id != {p}.user_id "
    "OR messages.team_kind IN (__[POSTCOMPILE_team_kind_1])) "
    "AND messages.deleted_at IS NULL "
    "AND ({p}.last_read_at IS NULL OR messages.created_at > {p}.last_read_at))"
)

# the user side of every conversation the caller is in; the other side outer-joined, so a team
# conversation (no other user-side row) comes back with no other user
USER_SIDE_JOINS = (
    "JOIN conversation_participants AS conversation_participants_1 "
    "ON conversation_participants_1.conversation_id = conversations.id "
    "AND conversation_participants_1.user_id = %(user_id_1)s::BIGINT "
    "AND conversation_participants_1.is_team IS false "
    "LEFT OUTER JOIN conversation_participants AS conversation_participants_2 "
    "ON conversation_participants_2.conversation_id = conversations.id "
    "AND conversation_participants_2.user_id != %(user_id_2)s::BIGINT "
    "AND conversation_participants_2.is_team IS false "
    "LEFT OUTER JOIN users ON users.id = conversation_participants_2.user_id"
)

TEAM_UNREAD = (
    "EXISTS (SELECT * FROM messages "
    "WHERE messages.conversation_id = conversations.id "
    "AND messages.author_id != %(author_id_1)s::BIGINT "
    "AND messages.deleted_at IS NULL "
    "AND (conversation_participants_1.last_read_at IS NULL "
    "OR messages.created_at > conversation_participants_1.last_read_at))"
)

TEAM_ROW_JOIN = (
    "LEFT OUTER JOIN conversation_participants AS conversation_participants_1 "
    "ON conversation_participants_1.conversation_id = conversations.id "
    "AND conversation_participants_1.user_id = %(user_id_1)s::BIGINT "
    "AND conversation_participants_1.is_team IS true"
)


def _row_result(row: object | None) -> MagicMock:
    result: MagicMock = create_autospec(Result, instance=True)
    result.one_or_none.return_value = row
    return result


@pytest.fixture
def insert_with_slug(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock: MagicMock = patch_calls(monkeypatch, conversations, "insert_with_slug").insert_with_slug
    return mock


def test_not_found_errors() -> None:
    conversation_error = ConversationNotFound("abcd2345")
    message_error = MessageNotFound("efgh6789")

    assert isinstance(conversation_error, NotFound)
    assert conversation_error.slug == "abcd2345"
    assert isinstance(message_error, NotFound)
    assert message_error.slug == "efgh6789"


async def test_create_conversation_adds_two_participants(
    session: MagicMock, insert_with_slug: MagicMock
) -> None:
    inserted = Conversation(id=9, slug="abcd2345")
    insert_with_slug.return_value = inserted

    conversation = await create_conversation(
        session,
        creator_id=3,
        recipient=make_user(id=7),
        subject="Hello",
        at=AT,
    )

    assert conversation is inserted
    insert_with_slug.assert_awaited_once_with(
        session,
        Conversation,
        subject="Hello",
        creator_id=3,
        created_at=AT,
        last_activity_at=AT,
    )
    session.add_all.assert_called_once()
    participants = session.add_all.call_args.args[0]
    assert [type(p) for p in participants] == [ConversationParticipant, ConversationParticipant]
    assert [(p.conversation_id, p.user_id, p.last_read_at) for p in participants] == [
        (9, 3, None),
        (9, 7, None),
    ]
    session.commit.assert_not_awaited()


async def test_create_message_updates_last_activity(
    session: MagicMock, insert_with_slug: MagicMock
) -> None:
    inserted = Message(id=12, slug="efgh6789")
    insert_with_slug.return_value = inserted
    conversation = Conversation(id=9, last_activity_at=datetime(2026, 11, 1, tzinfo=UTC))

    message = await create_message(
        session, conversation=conversation, author_id=3, text="Hi", at=AT
    )

    assert message is inserted
    insert_with_slug.assert_awaited_once_with(
        session,
        Message,
        conversation_id=9,
        author_id=3,
        text="Hi",
        created_at=AT,
        team_kind=None,
    )
    assert conversation.last_activity_at == AT
    session.commit.assert_not_awaited()


@pytest.mark.parametrize("kind", [TeamKind.TEAM, TeamKind.TEAM_NAMED])
async def test_create_message_public_team_kind_updates_last_activity(
    session: MagicMock, insert_with_slug: MagicMock, kind: TeamKind
) -> None:
    insert_with_slug.return_value = Message(id=12, slug="efgh6789")
    conversation = Conversation(id=9, last_activity_at=datetime(2026, 11, 1, tzinfo=UTC))

    await create_message(
        session,
        conversation=conversation,
        author_id=4,
        text="Hi",
        at=AT,
        team_kind=kind,
    )

    assert insert_with_slug.await_args is not None
    assert insert_with_slug.await_args.kwargs["team_kind"] is kind
    assert conversation.last_activity_at == AT


async def test_create_message_private_note_keeps_last_activity(
    session: MagicMock, insert_with_slug: MagicMock
) -> None:
    insert_with_slug.return_value = Message(id=12, slug="efgh6789")
    before = datetime(2026, 11, 1, tzinfo=UTC)
    conversation = Conversation(id=9, last_activity_at=before)

    await create_message(
        session,
        conversation=conversation,
        author_id=4,
        text="Hi",
        at=AT,
        team_kind=TeamKind.PRIVATE_NOTE,
    )

    assert insert_with_slug.await_args is not None
    assert insert_with_slug.await_args.kwargs["team_kind"] is TeamKind.PRIVATE_NOTE
    assert conversation.last_activity_at == before


async def test_get_conversation_participant(session: MagicMock) -> None:
    conversation = Conversation(id=9, slug="abcd2345")
    participant = ConversationParticipant(id=1, conversation_id=9, user_id=3)
    other = make_user(id=7)
    session.execute.return_value = _row_result((conversation, participant, other))

    found = await get_conversation(session, slug="ABCD2345", user_id=3)

    assert found == (conversation, participant, other)
    statement = executed(session)
    compiled = sql(statement)
    assert compiled.startswith("SELECT conversations.subject, ")
    assert "conversation_participants_1.last_read_at" in compiled.split(" FROM ", 1)[0]
    assert "FROM conversations " + USER_SIDE_JOINS + " WHERE" in compiled
    assert compiled.endswith("WHERE conversations.slug = %(slug_2)s::VARCHAR")
    assert "user_grants" not in compiled
    bound = params(statement)
    assert bound == {"user_id_1": 3, "user_id_2": 3, "slug_2": "abcd2345"}
    assert "populate_existing" not in statement.get_execution_options()


async def test_get_conversation_team_for_user(session: MagicMock) -> None:
    conversation = Conversation(id=9, slug="abcd2345", team_state=TeamState.NEW)
    participant = ConversationParticipant(id=1, conversation_id=9, user_id=3)
    session.execute.return_value = _row_result((conversation, participant, None))

    found = await get_conversation(session, slug="abcd2345", user_id=3)

    assert found == (conversation, participant, None)
    # the other side's join is outer, so a conversation with no other user-side row is found
    assert "LEFT OUTER JOIN users" in sql(executed(session))


async def test_get_conversation_not_on_user_side(session: MagicMock) -> None:
    session.execute.return_value = _row_result(None)

    assert await get_conversation(session, slug="abcd2345", user_id=4) is None

    # the caller's own row must be a user-side one
    assert (
        "AND conversation_participants_1.user_id = %(user_id_1)s::BIGINT "
        "AND conversation_participants_1.is_team IS false" in sql(executed(session))
    )


async def test_get_conversation_lock(session: MagicMock) -> None:
    conversation = Conversation(id=9, slug="abcd2345")
    participant = ConversationParticipant(id=1, conversation_id=9, user_id=3)
    other = make_user(id=7)
    session.execute.return_value = _row_result((conversation, participant, other))

    found = await get_conversation(session, slug="abcd2345", user_id=3, lock=True)

    assert found == (conversation, participant, other)
    statement = executed(session)
    compiled = sql(statement)
    assert compiled.endswith(
        "WHERE conversations.slug = %(slug_2)s::VARCHAR FOR UPDATE OF conversations"
    )
    assert statement.get_execution_options()["populate_existing"] is True


@pytest.mark.parametrize("slug", ["", "to", "ab\x00c"])
async def test_get_conversation_not_slug(session: MagicMock, slug: str) -> None:
    assert await get_conversation(session, slug=slug, user_id=3) is None
    session.execute.assert_not_awaited()


async def test_list_messages_order(session: MagicMock) -> None:
    rows = [Message(id=1), Message(id=2)]
    session.scalars.return_value = rows

    assert await list_messages(session, 9) == rows

    statement = session.scalars.await_args.args[0]
    compiled = sql(statement)
    assert "WHERE messages.conversation_id = %(conversation_id_1)s::BIGINT" in compiled
    # the author always exists
    assert "JOIN users AS users_1 ON users_1.id = messages.author_id" in compiled
    assert "LEFT OUTER JOIN" not in compiled
    assert compiled.endswith("ORDER BY messages.created_at, messages.id")
    assert params(statement) == {"conversation_id_1": 9}


async def test_lock_message_scoped_to_conversation(session: MagicMock) -> None:
    found = Message(id=12, slug="efgh6789")
    session.scalar.return_value = found

    locked = await lock_message(session, conversation_id=9, slug="EFGH6789")

    assert locked is found
    statement = session.scalar.await_args.args[0]
    compiled = sql(statement)
    assert (
        "WHERE messages.conversation_id = %(conversation_id_1)s::BIGINT "
        "AND messages.slug = %(slug_1)s::VARCHAR" in compiled
    )
    assert params(statement) == {"conversation_id_1": 9, "slug_1": "efgh6789"}
    assert "JOIN" not in compiled
    assert compiled.endswith("FOR UPDATE")
    assert "populate_existing" not in statement.get_execution_options()


@pytest.mark.parametrize("slug", ["", "o0", "ab\x00c"])
async def test_lock_message_not_slug(session: MagicMock, slug: str) -> None:
    assert await lock_message(session, conversation_id=9, slug=slug) is None
    session.scalar.assert_not_awaited()


async def _list(
    session: MagicMock, *, limit: int = 25, after: str | None = None, before: str | None = None
) -> tuple[list[ConversationRow], str | None, str | None]:
    return await list_conversations(session, user_id=3, limit=limit, after=after, before=before)


async def test_list_conversations_order(session: MagicMock) -> None:
    first = Conversation(id=2, slug="abcd2345")
    second = Conversation(id=1, slug="efgh6789")
    alice, bob = make_user(id=7), make_user(id=8)
    session.execute.return_value = result_rows((first, alice, True), (second, bob, False))

    rows, next_after, prev_before = await _list(session)

    assert rows == [ConversationRow(first, alice, True), ConversationRow(second, bob, False)]
    assert next_after is None
    assert prev_before is None
    session.execute.assert_awaited_once()
    statement = executed(session)
    compiled = sql(statement)
    assert compiled.startswith("SELECT conversations.subject, ")
    assert UNREAD.format(p="conversation_participants_1") + " AS anon_1" in compiled
    assert "AS anon_1 FROM conversations " + USER_SIDE_JOINS + " ORDER BY" in compiled
    assert "WHERE" not in compiled.split("AS anon_1", 1)[1]
    assert compiled.endswith(
        "ORDER BY conversations.last_activity_at DESC, conversations.id DESC "
        "LIMIT %(param_1)s::INTEGER"
    )
    bound = params(statement)
    assert bound["user_id_1"] == 3
    assert bound["user_id_2"] == 3
    assert bound["param_1"] == 26
    assert bound["team_kind_1"] == [TeamKind.TEAM, TeamKind.TEAM_NAMED]


async def test_list_conversations_ignores_team_rows(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list(session)

    # a holder's is_team row joins neither as their own row nor as the other side
    compiled = sql(executed(session))
    assert "conversation_participants_1.is_team IS false" in compiled
    assert "conversation_participants_2.is_team IS false" in compiled


async def test_list_conversations_team_row_has_no_other(session: MagicMock) -> None:
    team = Conversation(id=2, slug="abcd2345", team_state=TeamState.IN_PROGRESS)
    session.execute.return_value = result_rows((team, None, True))

    rows, _, _ = await _list(session)

    assert rows == [ConversationRow(team, None, True)]


async def test_list_conversations_same_activity_time_breaks_on_id(session: MagicMock) -> None:
    session.execute.side_effect = [
        _row_result(SimpleNamespace(last_activity_at=AT, id=5)),
        result_rows(),
    ]

    await _list(session, after="abcd2345")

    compiled = sql(executed(session))
    # a row-value comparison: same time with a lower id comes next, nothing is skipped
    assert (
        "WHERE (conversations.last_activity_at, conversations.id) "
        "< (%(param_1)s::TIMESTAMP WITH TIME ZONE, %(param_2)s::INTEGER)" in compiled
    )
    assert "ORDER BY conversations.last_activity_at DESC, conversations.id DESC" in compiled


async def test_list_conversations_after(session: MagicMock) -> None:
    session.execute.side_effect = [
        _row_result(SimpleNamespace(last_activity_at=AT, id=5)),
        result_rows(),
    ]

    assert await _list(session, after="ABCD2345") == ([], None, None)

    cursor_statement = executed(session, 0)
    cursor_sql = sql(cursor_statement)
    assert cursor_sql == (
        "SELECT conversations.last_activity_at, conversations.id FROM conversations "
        "JOIN conversation_participants "
        "ON conversation_participants.conversation_id = conversations.id "
        "AND conversation_participants.user_id = %(user_id_1)s::BIGINT "
        "AND conversation_participants.is_team IS false "
        "WHERE conversations.slug = %(slug_1)s::VARCHAR"
    )
    assert params(cursor_statement) == {"user_id_1": 3, "slug_1": "abcd2345"}
    bound = params(executed(session))
    assert bound["param_1"] == AT
    assert bound["param_2"] == 5


@pytest.mark.parametrize(("after", "before"), [("abcd2345", None), (None, "abcd2345")])
async def test_list_conversations_unknown_cursor(
    session: MagicMock, after: str | None, before: str | None
) -> None:
    session.execute.return_value = _row_result(None)

    with pytest.raises(ConversationNotFound) as raised:
        await _list(session, after=after, before=before)

    assert raised.value.slug == "abcd2345"
    # unknown, or not one of the user's: the cursor query only, never the listing
    session.execute.assert_awaited_once()


async def test_list_conversations_next_cursor(session: MagicMock) -> None:
    found = [
        (Conversation(id=10 - i, slug=f"abcd234{i}"), make_user(id=7), False) for i in range(3)
    ]
    session.execute.return_value = result_rows(*found)

    rows, next_after, _ = await _list(session, limit=2)

    assert [row.conversation.slug for row in rows] == ["abcd2340", "abcd2341"]
    assert next_after == "abcd2341"


async def test_list_conversations_after_sets_prev(session: MagicMock) -> None:
    found = [
        (Conversation(id=10 - i, slug=f"abcd234{i}"), make_user(id=7), False) for i in range(2)
    ]
    session.execute.side_effect = [
        _row_result(SimpleNamespace(last_activity_at=AT, id=11)),
        result_rows(*found),
    ]

    _, next_after, prev_before = await _list(session, limit=2, after="abcd2349")

    assert next_after is None
    assert prev_before == "abcd2340"


async def test_list_conversations_before(session: MagicMock) -> None:
    # oldest first, as the reversed query returns them
    found = [(Conversation(id=5 + i, slug=f"abcd234{i}"), make_user(id=7), False) for i in range(3)]
    session.execute.side_effect = [
        _row_result(SimpleNamespace(last_activity_at=AT, id=4)),
        result_rows(*found),
    ]

    rows, next_after, prev_before = await _list(session, limit=2, before="ABCD2349")

    assert [row.conversation.slug for row in rows] == ["abcd2341", "abcd2340"]
    assert next_after == "abcd2340"
    assert prev_before == "abcd2341"
    assert params(executed(session, 0))["slug_1"] == "abcd2349"
    statement = executed(session)
    compiled = sql(statement)
    assert (
        "WHERE (conversations.last_activity_at, conversations.id) "
        "> (%(param_1)s::TIMESTAMP WITH TIME ZONE, %(param_2)s::INTEGER)" in compiled
    )
    assert "ORDER BY conversations.last_activity_at ASC, conversations.id ASC LIMIT" in compiled
    assert params(statement)["param_3"] == 3


async def test_list_conversations_before_reaches_start(session: MagicMock) -> None:
    first_page = [(Conversation(id=9, slug="abcd2340"), make_user(id=7), False)]
    session.execute.side_effect = [
        _row_result(SimpleNamespace(last_activity_at=AT, id=4)),
        result_rows((Conversation(id=9, slug="abcd2340"), make_user(id=7), False)),
        result_rows(*first_page),
    ]

    rows, next_after, prev_before = await _list(session, limit=2, before="abcd2349")

    assert [row.conversation.slug for row in rows] == ["abcd2340"]
    assert next_after is None
    assert prev_before is None
    assert session.execute.await_count == 3
    compiled = sql(executed(session))
    assert "(conversations.last_activity_at, conversations.id)" not in compiled
    assert compiled.endswith(
        "ORDER BY conversations.last_activity_at DESC, conversations.id DESC "
        "LIMIT %(param_1)s::INTEGER"
    )


async def test_unread_other_message_after_read(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list(session)

    compiled = sql(executed(session))
    assert "messages.created_at > conversation_participants_1.last_read_at" in compiled


async def test_unread_never_read(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list(session)

    assert "conversation_participants_1.last_read_at IS NULL OR " in sql(executed(session))


async def test_unread_ignores_own_messages(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list(session)

    # the subquery is correlated to the user's own participant row, not the other side's
    assert (
        "messages.team_kind IS NULL AND messages.author_id != conversation_participants_1.user_id"
        in sql(executed(session))
    )


async def test_unread_team_public_message_for_user(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list(session)

    statement = executed(session)
    assert "OR messages.team_kind IN (__[POSTCOMPILE_team_kind_1])" in sql(statement)
    assert params(statement)["team_kind_1"] == [TeamKind.TEAM, TeamKind.TEAM_NAMED]


async def test_unread_ignores_private_notes_for_user(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list(session)

    # a private note has a team_kind outside the IN list and so never matches
    assert TeamKind.PRIVATE_NOTE not in params(executed(session))["team_kind_1"]


async def test_unread_team_message_by_same_account(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list(session)

    # a team-kind message counts whoever wrote it: the author check applies to team_kind NULL only
    compiled = sql(executed(session))
    assert (
        "(messages.team_kind IS NULL AND messages.author_id != conversation_participants_1.user_id "
        "OR messages.team_kind IN (__[POSTCOMPILE_team_kind_1]))" in compiled
    )


async def test_unread_ignores_deleted(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list(session)

    assert "AND messages.deleted_at IS NULL AND" in sql(executed(session))


async def test_count_unread_conversations(session: MagicMock) -> None:
    result: MagicMock = create_autospec(Result, instance=True)
    result.scalar_one.return_value = 2
    session.execute.return_value = result

    assert await count_unread_conversations(session, 3) == 2

    statement = executed(session)
    assert sql(statement) == (
        "SELECT count(*) AS count_1 FROM conversation_participants "
        "WHERE conversation_participants.user_id = %(user_id_1)s::BIGINT "
        "AND conversation_participants.is_team IS false AND ("
        + UNREAD.format(p="conversation_participants")
        + ")"
    )
    assert params(statement) == {
        "user_id_1": 3,
        "team_kind_1": [TeamKind.TEAM, TeamKind.TEAM_NAMED],
    }


async def test_count_unread_conversations_ignores_team_rows(session: MagicMock) -> None:
    result: MagicMock = create_autospec(Result, instance=True)
    result.scalar_one.return_value = 0
    session.execute.return_value = result

    await count_unread_conversations(session, 4)

    assert "AND conversation_participants.is_team IS false AND" in sql(executed(session))


async def test_delete_user_messages(session: MagicMock) -> None:
    await delete_user_messages(session, user=make_user(id=7), at=AT)

    statement = executed(session)
    assert sql(statement) == (
        "UPDATE messages SET deleted_at=%(deleted_at)s::TIMESTAMP WITH TIME ZONE "
        "WHERE messages.author_id = %(author_id_1)s::BIGINT AND messages.team_kind IS NULL "
        "AND messages.deleted_at IS NULL"
    )
    assert params(statement) == {"deleted_at": AT, "author_id_1": 7}
    session.commit.assert_not_awaited()


async def test_delete_user_messages_skips_team_kinds(session: MagicMock) -> None:
    await delete_user_messages(session, user=make_user(id=7), at=AT)

    assert "AND messages.team_kind IS NULL AND" in sql(executed(session))


async def test_delete_user_subjects(session: MagicMock) -> None:
    await delete_user_subjects(session, user=make_user(id=7), at=AT)

    statement = executed(session)
    assert sql(statement) == (
        "UPDATE conversations SET subject_deleted_at=%(subject_deleted_at)s::TIMESTAMP WITH TIME "
        "ZONE WHERE conversations.creator_id = %(creator_id_1)s::BIGINT "
        "AND conversations.subject_deleted_at IS NULL "
        "AND (conversations.team_state IS NULL OR (EXISTS (SELECT * FROM conversation_participants "
        "WHERE conversation_participants.conversation_id = conversations.id "
        "AND conversation_participants.user_id = %(user_id_1)s::BIGINT "
        "AND conversation_participants.is_team IS false)))"
    )
    assert params(statement) == {"subject_deleted_at": AT, "creator_id_1": 7, "user_id_1": 7}
    session.commit.assert_not_awaited()


async def test_delete_user_subjects_skips_team_started(session: MagicMock) -> None:
    await delete_user_subjects(session, user=make_user(id=4), at=AT)

    # a team conversation qualifies only through the user's own user-side row; a holder who
    # started one for the team isn't on its user side
    compiled = sql(executed(session))
    assert (
        "conversations.team_state IS NULL OR (EXISTS (SELECT * FROM conversation_participants"
        in compiled
    )
    assert "conversation_participants.is_team IS false" in compiled


async def test_purge_deleted_messages(session: MagicMock) -> None:
    session.execute.return_value = create_autospec(CursorResult, instance=True, rowcount=2)

    assert await purge_deleted_messages(session, before=AT) == 2

    statement = executed(session)
    assert sql(statement) == (
        "UPDATE messages SET text=%(text)s::VARCHAR, text_html=%(text_html)s::VARCHAR "
        "WHERE messages.deleted_at < %(deleted_at_1)s::TIMESTAMP WITH TIME ZONE "
        "AND messages.text IS NOT NULL"
    )
    assert params(statement) == {"text": None, "text_html": None, "deleted_at_1": AT}
    assert statement.get_execution_options()["synchronize_session"] is False
    session.commit.assert_not_awaited()


async def test_purge_deleted_subjects(session: MagicMock) -> None:
    session.execute.return_value = create_autospec(CursorResult, instance=True, rowcount=1)

    assert await purge_deleted_subjects(session, before=AT) == 1

    statement = executed(session)
    assert sql(statement) == (
        "UPDATE conversations SET subject=%(subject)s::VARCHAR "
        "WHERE conversations.subject_deleted_at < "
        "%(subject_deleted_at_1)s::TIMESTAMP WITH TIME ZONE "
        "AND conversations.subject IS NOT NULL"
    )
    assert params(statement) == {"subject": None, "subject_deleted_at_1": AT}
    assert statement.get_execution_options()["synchronize_session"] is False
    session.commit.assert_not_awaited()


async def test_create_team_conversation_one_participant(
    session: MagicMock, insert_with_slug: MagicMock
) -> None:
    inserted = Conversation(id=9, slug="abcd2345")
    insert_with_slug.return_value = inserted

    conversation = await create_team_conversation(
        session,
        user_id=7,
        creator_id=4,
        subject="Hello",
        state=TeamState.IN_PROGRESS,
        at=AT,
    )

    assert conversation is inserted
    insert_with_slug.assert_awaited_once_with(
        session,
        Conversation,
        subject="Hello",
        creator_id=4,
        created_at=AT,
        last_activity_at=AT,
        team_state=TeamState.IN_PROGRESS,
        report_id=None,
        ban_id=None,
        post_id=None,
        comment_id=None,
    )
    session.add.assert_called_once()
    participant = session.add.call_args.args[0]
    assert isinstance(participant, ConversationParticipant)
    assert (participant.conversation_id, participant.user_id, participant.last_read_at) == (
        9,
        7,
        None,
    )
    # the column default false makes it the user-side row
    assert participant.is_team is None
    session.add_all.assert_not_called()
    session.commit.assert_not_awaited()


async def test_team_conversation_slugs_for_bans(session: MagicMock) -> None:
    result: MagicMock = create_autospec(Result, instance=True)
    result.__iter__.return_value = iter([(52, "convaaaa"), (51, "convbbbb")])
    session.execute.return_value = result

    slugs = await team_conversation_slugs_for_bans(session, {52, 51, 50})

    assert slugs == {52: "convaaaa", 51: "convbbbb"}
    statement = executed(session)
    assert sql(statement) == (
        "SELECT conversations.ban_id, conversations.slug FROM conversations "
        "WHERE conversations.ban_id IN (__[POSTCOMPILE_ban_id_1])"
    )
    assert params(statement) == {"ban_id_1": [50, 51, 52]}


async def test_team_conversation_slugs_for_no_bans(session: MagicMock) -> None:
    assert await team_conversation_slugs_for_bans(session, set()) == {}

    session.execute.assert_not_called()


async def test_team_conversation_slugs_for_reports(session: MagicMock) -> None:
    result: MagicMock = create_autospec(Result, instance=True)
    result.__iter__.return_value = iter([(31, "convaaaa"), (32, "convbbbb"), (31, "convcccc")])
    session.execute.return_value = result

    slugs = await team_conversation_slugs_for_reports(session, {32, 31})

    assert slugs == {31: ["convaaaa", "convcccc"], 32: ["convbbbb"]}
    statement = executed(session)
    assert sql(statement) == (
        "SELECT conversations.report_id, conversations.slug FROM conversations "
        "WHERE conversations.report_id IN (__[POSTCOMPILE_report_id_1]) "
        "ORDER BY conversations.id"
    )
    assert params(statement) == {"report_id_1": [31, 32]}


async def test_team_conversation_slugs_for_no_reports(session: MagicMock) -> None:
    assert await team_conversation_slugs_for_reports(session, set()) == {}

    session.execute.assert_not_called()


async def test_get_team_conversation(session: MagicMock) -> None:
    conversation = Conversation(id=9, slug="abcd2345", team_state=TeamState.NEW)
    user = make_user(id=7)
    session.execute.return_value = _row_result((conversation, user))

    found = await get_team_conversation(session, "ABCD2345")

    assert found == (conversation, user)
    statement = executed(session)
    assert sql(statement).endswith(
        "FROM conversations JOIN conversation_participants "
        "ON conversation_participants.conversation_id = conversations.id "
        "AND conversation_participants.is_team IS false "
        "JOIN users ON users.id = conversation_participants.user_id "
        "WHERE conversations.slug = %(slug_2)s::VARCHAR AND conversations.team_state IS NOT NULL"
    )
    assert params(statement) == {"slug_2": "abcd2345"}
    assert "populate_existing" not in statement.get_execution_options()


async def test_get_team_conversation_ignores_ordinary(session: MagicMock) -> None:
    session.execute.return_value = _row_result(None)

    assert await get_team_conversation(session, "abcd2345") is None

    assert "AND conversations.team_state IS NOT NULL" in sql(executed(session))


async def test_get_team_conversation_lock(session: MagicMock) -> None:
    conversation = Conversation(id=9, slug="abcd2345", team_state=TeamState.NEW)
    user = make_user(id=7)
    session.execute.return_value = _row_result((conversation, user))

    found = await get_team_conversation(session, "abcd2345", lock=True)

    assert found == (conversation, user)
    statement = executed(session)
    assert sql(statement).endswith("FOR UPDATE OF conversations")
    assert statement.get_execution_options()["populate_existing"] is True


@pytest.mark.parametrize("slug", ["", "to", "ab\x00c"])
async def test_get_team_conversation_not_slug(session: MagicMock, slug: str) -> None:
    assert await get_team_conversation(session, slug) is None
    session.execute.assert_not_awaited()


async def test_get_team_conversation_with_reference(session: MagicMock) -> None:
    conversation = Conversation(id=9, slug="abcd2345", team_state=TeamState.NEW)
    user = make_user(id=7)
    session.execute.return_value = _row_result((conversation, user))

    found = await get_team_conversation(session, "abcd2345", with_reference=True)

    assert found == (conversation, user)
    statement = executed(session)
    # "ORM Path[Mapper[A] -> A.b -> Mapper[B] -> B.c -> ...]" as "A.b B.c"
    paths = {" ".join(path.split(" -> ")[1::2]) for path in _loader_paths(statement)}
    for prefix in ("Conversation.post", "Conversation.report Report.post"):
        for attribute in ("Post.group", "Post.user", "Post.removed_by"):
            assert f"{prefix} {attribute}" in paths
    for prefix in ("Conversation.comment", "Conversation.report Report.comment"):
        for attribute in ("Comment.user", "Comment.removed_by", "Comment.post Post.group"):
            assert f"{prefix} {attribute}" in paths
    assert "Conversation.ban" in paths
    assert "Conversation.report Report.reporter" in paths
    assert "Conversation.report Report.reasons" in paths
    assert "populate_existing" not in statement.get_execution_options()


async def test_get_team_conversation_without_reference_loads_none(session: MagicMock) -> None:
    session.execute.return_value = _row_result(None)

    await get_team_conversation(session, "abcd2345")

    assert not _loader_paths(executed(session))


async def test_get_team_conversation_with_reference_never_locked(session: MagicMock) -> None:
    with pytest.raises(AssertionError):
        await get_team_conversation(session, "abcd2345", lock=True, with_reference=True)


async def test_mark_team_read_upserts(session: MagicMock) -> None:
    await mark_team_read(session, conversation_id=9, user_id=4, at=AT)

    statement = executed(session)
    compiled = sql(statement)
    assert compiled.startswith(
        "INSERT INTO conversation_participants (conversation_id, user_id, last_read_at, is_team) "
        "VALUES (%(conversation_id)s::BIGINT, %(user_id)s::BIGINT, "
        "%(last_read_at)s::TIMESTAMP WITH TIME ZONE, %(is_team)s) "
        "ON CONFLICT (conversation_id, user_id, is_team) "
        "DO UPDATE SET last_read_at = %(param_1)s::TIMESTAMP WITH TIME ZONE"
    )
    assert params(statement) == {
        "conversation_id": 9,
        "user_id": 4,
        "last_read_at": AT,
        "is_team": True,
        "param_1": AT,
    }
    session.commit.assert_not_awaited()


async def _list_team(
    session: MagicMock,
    *,
    state: TeamState = TeamState.NEW,
    limit: int = 25,
    after: str | None = None,
    before: str | None = None,
) -> tuple[list[TeamInboxRow], str | None, str | None]:
    return await list_team_conversations(
        session,
        holder_id=4,
        state=state,
        limit=limit,
        after=after,
        before=before,
    )


@pytest.mark.parametrize("state", list(TeamState))
async def test_list_team_conversations_by_state(session: MagicMock, state: TeamState) -> None:
    conversation = Conversation(id=2, slug="abcd2345", team_state=state)
    user = make_user(id=7)
    session.execute.return_value = result_rows((conversation, user, True))

    rows, next_after, prev_before = await _list_team(session, state=state)

    assert rows == [TeamInboxRow(conversation, user, True)]
    assert next_after is None
    assert prev_before is None
    session.execute.assert_awaited_once()
    statement = executed(session)
    compiled = sql(statement)
    assert compiled.startswith("SELECT conversations.subject, ")
    assert TEAM_UNREAD + " AS anon_1" in compiled
    assert (
        "AS anon_1 FROM conversations "
        "JOIN conversation_participants "
        "ON conversation_participants.conversation_id = conversations.id "
        "AND conversation_participants.is_team IS false "
        "JOIN users ON users.id = conversation_participants.user_id "
        + TEAM_ROW_JOIN + " WHERE conversations.team_state = %(team_state_1)s::VARCHAR ORDER BY"
        in compiled
    )
    bound = params(statement)
    assert bound["team_state_1"] is state
    assert bound["user_id_1"] == 4
    assert bound["author_id_1"] == 4


async def test_list_team_conversations_order(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list_team(session)

    statement = executed(session)
    assert sql(statement).endswith(
        "ORDER BY conversations.last_activity_at DESC, conversations.id DESC "
        "LIMIT %(param_1)s::INTEGER"
    )
    assert params(statement)["param_1"] == 26


async def test_list_team_conversations_next_cursor(session: MagicMock) -> None:
    found = [
        (Conversation(id=10 - i, slug=f"abcd234{i}"), make_user(id=7), False) for i in range(3)
    ]
    session.execute.return_value = result_rows(*found)

    rows, next_after, _ = await _list_team(session, limit=2)

    assert [row.conversation.slug for row in rows] == ["abcd2340", "abcd2341"]
    assert next_after == "abcd2341"


async def test_list_team_conversations_after_sets_prev(session: MagicMock) -> None:
    found = [
        (Conversation(id=10 - i, slug=f"abcd234{i}"), make_user(id=7), False) for i in range(2)
    ]
    session.execute.side_effect = [
        _row_result(SimpleNamespace(last_activity_at=AT, id=11)),
        result_rows(*found),
    ]

    _, next_after, prev_before = await _list_team(session, limit=2, after="abcd2349")

    assert next_after is None
    assert prev_before == "abcd2340"


async def test_list_team_conversations_before(session: MagicMock) -> None:
    # oldest first, as the reversed query returns them
    found = [(Conversation(id=5 + i, slug=f"abcd234{i}"), make_user(id=7), False) for i in range(3)]
    session.execute.side_effect = [
        _row_result(SimpleNamespace(last_activity_at=AT, id=4)),
        result_rows(*found),
    ]

    rows, next_after, prev_before = await _list_team(session, limit=2, before="ABCD2349")

    assert [row.conversation.slug for row in rows] == ["abcd2341", "abcd2340"]
    assert next_after == "abcd2340"
    assert prev_before == "abcd2341"
    assert params(executed(session, 0))["slug_1"] == "abcd2349"
    compiled = sql(executed(session))
    assert (
        "AND (conversations.last_activity_at, conversations.id) "
        "> (%(param_1)s::TIMESTAMP WITH TIME ZONE, %(param_2)s::INTEGER)" in compiled
    )
    assert "ORDER BY conversations.last_activity_at ASC, conversations.id ASC LIMIT" in compiled


async def test_list_team_conversations_before_reaches_start(session: MagicMock) -> None:
    first_page = [(Conversation(id=9, slug="abcd2340"), make_user(id=7), False)]
    session.execute.side_effect = [
        _row_result(SimpleNamespace(last_activity_at=AT, id=4)),
        result_rows((Conversation(id=9, slug="abcd2340"), make_user(id=7), False)),
        result_rows(*first_page),
    ]

    rows, next_after, prev_before = await _list_team(
        session, state=TeamState.ARCHIVED, limit=2, before="abcd2349"
    )

    assert [row.conversation.slug for row in rows] == ["abcd2340"]
    assert (next_after, prev_before) == (None, None)
    statement = executed(session)
    compiled = sql(statement)
    assert "(conversations.last_activity_at, conversations.id)" not in compiled
    assert "ORDER BY conversations.last_activity_at DESC, conversations.id DESC LIMIT" in compiled
    assert params(statement)["team_state_1"] is TeamState.ARCHIVED


async def test_list_team_conversations_after(session: MagicMock) -> None:
    session.execute.side_effect = [
        _row_result(SimpleNamespace(last_activity_at=AT, id=5)),
        result_rows(),
    ]

    assert await _list_team(session, after="ABCD2345") == ([], None, None)

    cursor_statement = executed(session, 0)
    # any state: a thread that changed state since the last page still marks the position
    assert sql(cursor_statement) == (
        "SELECT conversations.last_activity_at, conversations.id FROM conversations "
        "WHERE conversations.slug = %(slug_1)s::VARCHAR AND conversations.team_state IS NOT NULL"
    )
    assert params(cursor_statement) == {"slug_1": "abcd2345"}
    statement = executed(session)
    assert (
        "AND (conversations.last_activity_at, conversations.id) "
        "< (%(param_1)s::TIMESTAMP WITH TIME ZONE, %(param_2)s::INTEGER)" in sql(statement)
    )
    bound = params(statement)
    assert bound["param_1"] == AT
    assert bound["param_2"] == 5


@pytest.mark.parametrize(("after", "before"), [("abcd2345", None), (None, "abcd2345")])
async def test_list_team_conversations_unknown_cursor(
    session: MagicMock, after: str | None, before: str | None
) -> None:
    session.execute.return_value = _row_result(None)

    with pytest.raises(ConversationNotFound) as raised:
        await _list_team(session, after=after, before=before)

    assert raised.value.slug == "abcd2345"
    session.execute.assert_awaited_once()


@pytest.mark.parametrize("list_page", [_list, _list_team])
@pytest.mark.parametrize("after", ["", "to", "ab\x00c"])
async def test_list_after_not_slug(
    session: MagicMock, list_page: Callable[..., Awaitable[object]], after: str
) -> None:
    with pytest.raises(ConversationNotFound):
        await list_page(session, after=after)

    session.execute.assert_not_awaited()


async def test_team_unread_no_row(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list_team(session)

    # outer join: with no row for the holder, last_read_at reads NULL and any message counts
    compiled = sql(executed(session))
    assert TEAM_ROW_JOIN in compiled
    assert "(conversation_participants_1.last_read_at IS NULL OR " in compiled


async def test_team_unread_own_reply_not_unread(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list_team(session)

    statement = executed(session)
    assert "messages.author_id != %(author_id_1)s::BIGINT" in sql(statement)
    assert params(statement)["author_id_1"] == 4


async def test_team_unread_others_private_note(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list_team(session)

    # no team_kind condition: every kind by someone else counts, private notes included
    assert "team_kind" not in sql(executed(session)).split("EXISTS", 1)[1].split("AS anon_1")[0]


async def test_team_unread_user_message(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list_team(session)

    assert "messages.created_at > conversation_participants_1.last_read_at" in sql(
        executed(session)
    )


async def test_team_unread_ignores_deleted(session: MagicMock) -> None:
    session.execute.return_value = result_rows()

    await _list_team(session)

    assert "AND messages.deleted_at IS NULL AND" in sql(executed(session))


async def test_count_unread_team_excludes_archived(session: MagicMock) -> None:
    result: MagicMock = create_autospec(Result, instance=True)
    result.scalar_one.return_value = 3
    session.execute.return_value = result

    assert await count_unread_team_conversations(session, 4) == 3

    statement = executed(session)
    assert sql(statement) == (
        "SELECT count(*) AS count_1 FROM conversations "
        + TEAM_ROW_JOIN
        + " WHERE conversations.team_state IN (__[POSTCOMPILE_team_state_1]) AND ("
        + TEAM_UNREAD
        + ")"
    )
    assert params(statement) == {
        "user_id_1": 4,
        "team_state_1": [TeamState.NEW, TeamState.IN_PROGRESS],
        "author_id_1": 4,
    }


def test_appeal_unique_indexes() -> None:
    assert frozenset({"uq_conversations_post_id", "uq_conversations_comment_id"}) == (
        APPEAL_UNIQUE_INDEXES
    )


@pytest.mark.parametrize("column", ["report_id", "ban_id", "post_id", "comment_id"])
async def test_create_team_conversation_with_reference(
    session: MagicMock, insert_with_slug: MagicMock, column: str
) -> None:
    insert_with_slug.return_value = Conversation(id=9, slug="abcd2345")

    await create_team_conversation(
        session,
        user_id=7,
        creator_id=4,
        subject="Hello",
        state=TeamState.IN_PROGRESS,
        at=AT,
        **{column: 61},
    )

    assert insert_with_slug.await_args is not None
    kwargs = insert_with_slug.await_args.kwargs
    assert kwargs[column] == 61
    others = {"post_id", "comment_id", "report_id", "ban_id"} - {column}
    assert all(kwargs[name] is None for name in others)


async def test_appeal_conversation_slug_post(session: MagicMock) -> None:
    session.scalar.return_value = "convaaaa"

    slug = await appeal_conversation_slug(session, post_id=61, comment_id=None)

    assert slug == "convaaaa"
    statement = session.scalar.await_args.args[0]
    assert sql(statement) == (
        "SELECT conversations.slug FROM conversations "
        "WHERE conversations.post_id = %(post_id_1)s::BIGINT"
    )
    assert params(statement) == {"post_id_1": 61}


async def test_appeal_conversation_slug_comment(session: MagicMock) -> None:
    session.scalar.return_value = None

    slug = await appeal_conversation_slug(session, post_id=None, comment_id=62)

    assert slug is None
    statement = session.scalar.await_args.args[0]
    assert sql(statement) == (
        "SELECT conversations.slug FROM conversations "
        "WHERE conversations.comment_id = %(comment_id_1)s::BIGINT"
    )
    assert params(statement) == {"comment_id_1": 62}


@pytest.mark.parametrize(("post_id", "comment_id"), [(1, 2), (None, None)])
async def test_appeal_conversation_slug_needs_one(
    session: MagicMock, post_id: int | None, comment_id: int | None
) -> None:
    with pytest.raises(AssertionError):
        await appeal_conversation_slug(session, post_id=post_id, comment_id=comment_id)


def _loader_paths(statement: Any) -> set[str]:
    return {str(context.path) for option in statement._with_options for context in option.context}


async def test_get_conversation_with_item(session: MagicMock) -> None:
    conversation = Conversation(id=9, slug="abcd2345", team_state=TeamState.NEW)
    participant = ConversationParticipant(id=1, conversation_id=9, user_id=3)
    session.execute.return_value = _row_result((conversation, participant, None))

    found = await get_conversation(session, slug="abcd2345", user_id=3, with_item=True)

    assert found == (conversation, participant, None)
    statement = executed(session)
    paths = _loader_paths(statement)
    assert any("Conversation.post" in path and "Post.group" in path for path in paths)
    assert any(
        "Conversation.comment" in path and "Comment.post" in path and "Post.group" in path
        for path in paths
    )
    # the item's users aren't loaded
    assert not any("Post.user" in path or "Comment.user" in path for path in paths)
    assert "populate_existing" not in statement.get_execution_options()


async def test_get_conversation_without_item_loads_none(session: MagicMock) -> None:
    session.execute.return_value = _row_result(None)

    await get_conversation(session, slug="abcd2345", user_id=3)

    assert not _loader_paths(executed(session))


async def test_get_conversation_with_item_never_locked(session: MagicMock) -> None:
    with pytest.raises(AssertionError):
        await get_conversation(session, slug="abcd2345", user_id=3, lock=True, with_item=True)
