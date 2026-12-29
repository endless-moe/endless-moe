"""
Conversations and their messages.

A team conversation is one between a user and the mod team. The user reads it through the same
functions as private messages. The team reads it through the functions with `team` in their name.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import ColumnElement, CursorResult, and_, exists, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, joinedload, selectinload
from sqlalchemy.orm.util import AliasedClass

from endless_moe.db import insert_with_slug
from endless_moe.errors import NotFound
from endless_moe.lib.slug import is_slug
from endless_moe.models.comment import Comment
from endless_moe.models.conversation import (
    PUBLIC_TEAM_KINDS,
    Conversation,
    ConversationParticipant,
    Message,
    TeamKind,
    TeamState,
)
from endless_moe.models.post import Post
from endless_moe.models.report import Report
from endless_moe.models.user import User

# the indexes that allow one appeal conversation per post and per comment
APPEAL_UNIQUE_INDEXES = frozenset({"uq_conversations_post_id", "uq_conversations_comment_id"})


class ConversationNotFound(NotFound):
    def __init__(self, slug: str) -> None:
        super().__init__(f"no conversation {slug}")
        self.slug = slug


class MessageNotFound(NotFound):
    def __init__(self, slug: str) -> None:
        super().__init__(f"no message {slug}")
        self.slug = slug


@dataclass(frozen=True)
class ConversationRow:
    """A conversation in a user's list."""

    conversation: Conversation
    # None for a team conversation
    other: User | None
    unread: bool


@dataclass(frozen=True)
class TeamInboxRow:
    """A team conversation in the team inbox."""

    conversation: Conversation
    user: User
    # for the modmail holder viewing the inbox
    unread: bool


def _unread(participant: type[ConversationParticipant] | AliasedClass[Any]) -> ColumnElement[bool]:
    """
    Build the condition for a user-side participant having unread messages.

    Private notes don't count. If the participant is also a modmail holder, team messages they sent
    in their own conversation do.
    """
    return exists().where(
        Message.conversation_id == participant.conversation_id,
        or_(
            and_(Message.team_kind.is_(None), Message.author_id != participant.user_id),
            Message.team_kind.in_(sorted(PUBLIC_TEAM_KINDS)),
        ),
        Message.deleted_at.is_(None),
        or_(participant.last_read_at.is_(None), Message.created_at > participant.last_read_at),
    )


def _team_unread(
    team_row: type[ConversationParticipant] | AliasedClass[Any], holder_id: int
) -> ColumnElement[bool]:
    """
    Build the condition for a modmail holder having unread messages in a team conversation.

    `team_row` is the holder's `is_team` row. It has to be outer-joined because it doesn't exist
    until they open the conversation. Private notes from other holders count.
    """
    return exists().where(
        Message.conversation_id == Conversation.id,
        Message.author_id != holder_id,
        Message.deleted_at.is_(None),
        or_(team_row.last_read_at.is_(None), Message.created_at > team_row.last_read_at),
    )


async def create_conversation(
    session: AsyncSession, *, creator_id: int, recipient: User, subject: str, at: datetime
) -> Conversation:
    conversation = await insert_with_slug(
        session,
        Conversation,
        subject=subject,
        creator_id=creator_id,
        created_at=at,
        last_activity_at=at,
    )
    session.add_all(
        [
            ConversationParticipant(conversation_id=conversation.id, user_id=creator_id),
            ConversationParticipant(conversation_id=conversation.id, user_id=recipient.id),
        ]
    )
    return conversation


async def create_team_conversation(
    session: AsyncSession,
    *,
    user_id: int,
    creator_id: int,
    subject: str,
    state: TeamState,
    at: datetime,
    report_id: int | None = None,
    ban_id: int | None = None,
    post_id: int | None = None,
    comment_id: int | None = None,
) -> Conversation:
    """
    Create a conversation between user `user_id` and the mod team.

    `creator_id` is that user or a modmail holder. The conversation can be about one report, ban,
    post or comment at most.
    """
    conversation = await insert_with_slug(
        session,
        Conversation,
        subject=subject,
        creator_id=creator_id,
        created_at=at,
        last_activity_at=at,
        team_state=state,
        report_id=report_id,
        ban_id=ban_id,
        post_id=post_id,
        comment_id=comment_id,
    )
    session.add(ConversationParticipant(conversation_id=conversation.id, user_id=user_id))
    return conversation


async def create_message(
    session: AsyncSession,
    *,
    conversation: Conversation,
    author_id: int,
    text: str,
    at: datetime,
    team_kind: TeamKind | None = None,
) -> Message:
    """Add a message. Private notes don't change the conversation's last activity."""
    message = await insert_with_slug(
        session,
        Message,
        conversation_id=conversation.id,
        author_id=author_id,
        text=text,
        created_at=at,
        team_kind=team_kind,
    )
    if team_kind != TeamKind.PRIVATE_NOTE:
        conversation.last_activity_at = at
    return message


async def get_conversation(
    session: AsyncSession,
    *,
    slug: str,
    user_id: int,
    lock: bool = False,
    with_item: bool = False,
) -> tuple[Conversation, ConversationParticipant, User | None] | None:
    """
    Get a conversation, user `user_id`'s participant row and the other user.

    The other user is None in a team conversation. The whole result is None if `user_id` isn't on
    the user side, even for a modmail holder.

    With `lock`, the conversation's row stays locked until the transaction ends. Its values are read
    again even if the session already had it.

    `with_item` loads the appealed post or comment with its group but without its users.
    """
    assert not (lock and with_item)
    slug = slug.lower()
    # skip the query when the input can't be a slug. Postgres rejects text containing NUL
    if not is_slug(slug):
        return None
    own = aliased(ConversationParticipant)
    other = aliased(ConversationParticipant)
    query = (
        select(Conversation, own, User)
        .join(
            own,
            and_(
                own.conversation_id == Conversation.id,
                own.user_id == user_id,
                own.is_team.is_(False),
            ),
        )
        .outerjoin(
            other,
            and_(
                other.conversation_id == Conversation.id,
                other.user_id != user_id,
                other.is_team.is_(False),
            ),
        )
        .outerjoin(User, User.id == other.user_id)
        .where(Conversation.slug == slug)
    )
    if lock:
        # OF conversations leaves the joined rows unlocked. Postgres can't lock the nullable side of
        # an outer join
        query = query.with_for_update(of=Conversation).execution_options(populate_existing=True)
    if with_item:
        query = query.options(
            selectinload(Conversation.post).joinedload(Post.group, innerjoin=True),
            selectinload(Conversation.comment)
            .joinedload(Comment.post, innerjoin=True)
            .joinedload(Post.group, innerjoin=True),
        )
    row = (await session.execute(query)).one_or_none()
    if row is None:
        return None
    return row[0], row[1], row[2]


async def appeal_conversation_slug(
    session: AsyncSession, *, post_id: int | None, comment_id: int | None
) -> str | None:
    """Get the slug of the conversation appealing a post or comment. Give exactly one id."""
    assert (post_id is None) != (comment_id is None)
    if post_id is not None:
        query = select(Conversation.slug).where(Conversation.post_id == post_id)
    else:
        query = select(Conversation.slug).where(Conversation.comment_id == comment_id)
    return await session.scalar(query)


async def list_messages(session: AsyncSession, conversation_id: int) -> list[Message]:
    """List every message, oldest first, including deleted ones. Authors are loaded."""
    query = (
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .options(joinedload(Message.author, innerjoin=True))
        .order_by(Message.created_at, Message.id)
    )
    return list(await session.scalars(query))


async def lock_message(session: AsyncSession, *, conversation_id: int, slug: str) -> Message | None:
    """Get a message and lock it until the transaction ends. Its author isn't loaded."""
    slug = slug.lower()
    # skip the query when the input can't be a slug. Postgres rejects text containing NUL
    if not is_slug(slug):
        return None
    query = (
        select(Message)
        .where(Message.conversation_id == conversation_id, Message.slug == slug)
        .with_for_update()
    )
    return await session.scalar(query)


async def list_conversations(
    session: AsyncSession, *, user_id: int, limit: int, after: str | None, before: str | None
) -> tuple[list[ConversationRow], str | None, str | None]:
    """
    List a page of a user's conversations, most recently active first with ties ordered by id.

    A team conversation is only listed for the user it's with. Modmail holders who opened it don't
    get it here.

    `after` and `before` are slugs of the user's own conversations. Give only one. The page starts
    right after the `after` conversation or ends right before the `before` one. If
    `limit` conversations or fewer come before the `before` one, the first page is returned.

    The returned slugs are the next page's `after`, None on the last page, then the previous page's
    `before`, None on the first page.
    """
    own = aliased(ConversationParticipant)
    other = aliased(ConversationParticipant)
    # one extra row tells whether a next page exists
    query = (
        select(Conversation, User, _unread(own))
        .join(
            own,
            and_(
                own.conversation_id == Conversation.id,
                own.user_id == user_id,
                own.is_team.is_(False),
            ),
        )
        .outerjoin(
            other,
            and_(
                other.conversation_id == Conversation.id,
                other.user_id != user_id,
                other.is_team.is_(False),
            ),
        )
        .outerjoin(User, User.id == other.user_id)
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
                    select(Conversation.last_activity_at, Conversation.id)
                    .join(
                        ConversationParticipant,
                        and_(
                            ConversationParticipant.conversation_id == Conversation.id,
                            ConversationParticipant.user_id == user_id,
                            ConversationParticipant.is_team.is_(False),
                        ),
                    )
                    .where(Conversation.slug == slug)
                )
            ).one_or_none()
        if cursor is None:
            raise ConversationNotFound(cursor_slug)
        position = tuple_(Conversation.last_activity_at, Conversation.id)
        cursor_position = tuple_(cursor.last_activity_at, cursor.id)
        query = query.where(
            position > cursor_position if before is not None else position < cursor_position
        )
    # a `before` page reads backwards from its cursor, then is put back in display order
    query = query.order_by(
        *(
            (Conversation.last_activity_at.asc(), Conversation.id.asc())
            if before is not None
            else (Conversation.last_activity_at.desc(), Conversation.id.desc())
        )
    )

    rows = [
        ConversationRow(conversation, other_user, unread)
        for conversation, other_user, unread in (await session.execute(query)).all()
    ]
    if before is not None:
        if len(rows) <= limit:
            return await list_conversations(
                session, user_id=user_id, limit=limit, after=None, before=None
            )
        shown = rows[:limit][::-1]
        return shown, shown[-1].conversation.slug, shown[0].conversation.slug
    prev_before = rows[0].conversation.slug if after is not None and rows else None
    if len(rows) > limit:
        return rows[:limit], rows[limit - 1].conversation.slug, prev_before
    return rows, None, prev_before


async def count_unread_conversations(session: AsyncSession, user_id: int) -> int:
    """Count a user's unread conversations. The ones they read as a modmail holder don't count."""
    query = (
        select(func.count())
        .select_from(ConversationParticipant)
        .where(
            ConversationParticipant.user_id == user_id,
            ConversationParticipant.is_team.is_(False),
            _unread(ConversationParticipant),
        )
    )
    return (await session.execute(query)).scalar_one()


async def delete_user_messages(session: AsyncSession, *, user: User, at: datetime) -> None:
    """Mark a user's messages as deleted. Messages they sent as the mod team stay."""
    await session.execute(
        update(Message)
        .where(
            Message.author_id == user.id,
            Message.team_kind.is_(None),
            Message.deleted_at.is_(None),
        )
        .values(deleted_at=at)
    )


async def delete_user_subjects(session: AsyncSession, *, user: User, at: datetime) -> None:
    """
    Mark the subjects of conversations a user started as deleted.

    Subjects of conversations they started as the mod team stay.
    """
    user_side = exists().where(
        ConversationParticipant.conversation_id == Conversation.id,
        ConversationParticipant.user_id == user.id,
        ConversationParticipant.is_team.is_(False),
    )
    await session.execute(
        update(Conversation)
        .where(
            Conversation.creator_id == user.id,
            Conversation.subject_deleted_at.is_(None),
            or_(Conversation.team_state.is_(None), user_side),
        )
        .values(subject_deleted_at=at)
    )


async def purge_deleted_messages(session: AsyncSession, *, before: datetime) -> int:
    """
    Erase the text of messages deleted before `before` and return how many.

    The rows stay. Only purged messages have NULL text.
    """
    result = await session.execute(
        update(Message)
        .where(Message.deleted_at < before, Message.text.is_not(None))
        .values(text=None, text_html=None)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount


async def purge_deleted_subjects(session: AsyncSession, *, before: datetime) -> int:
    """Erase subjects marked as deleted before `before` and return how many."""
    result = await session.execute(
        update(Conversation)
        .where(Conversation.subject_deleted_at < before, Conversation.subject.is_not(None))
        .values(subject=None)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount


async def get_team_conversation(
    session: AsyncSession, slug: str, *, lock: bool = False, with_reference: bool = False
) -> tuple[Conversation, User] | None:
    """
    Get a team conversation and the user it's with. Private messages aren't found.

    With `lock`, the conversation's row stays locked until the transaction ends. The values of the
    conversation and the user are read again even if the session already had them.

    `with_reference` loads the post, comment, ban or report it's about. Posts and comments come with
    their group, author and remover. Reports come with their reporter, reasons and item.
    """
    assert not (lock and with_reference)
    slug = slug.lower()
    # skip the query when the input can't be a slug. Postgres rejects text containing NUL
    if not is_slug(slug):
        return None
    query = (
        select(Conversation, User)
        .join(
            ConversationParticipant,
            and_(
                ConversationParticipant.conversation_id == Conversation.id,
                ConversationParticipant.is_team.is_(False),
            ),
        )
        .join(User, User.id == ConversationParticipant.user_id)
        .where(Conversation.slug == slug, Conversation.team_state.is_not(None))
    )
    if lock:
        # OF conversations leaves the joined rows unlocked
        query = query.with_for_update(of=Conversation).execution_options(populate_existing=True)
    if with_reference:
        post_loads = (
            joinedload(Post.group, innerjoin=True),
            joinedload(Post.user, innerjoin=True),
            joinedload(Post.removed_by),
        )
        comment_loads = (
            joinedload(Comment.user, innerjoin=True),
            joinedload(Comment.removed_by),
            joinedload(Comment.post, innerjoin=True).joinedload(Post.group, innerjoin=True),
        )
        query = query.options(
            selectinload(Conversation.post).options(*post_loads),
            selectinload(Conversation.comment).options(*comment_loads),
            selectinload(Conversation.ban),
            selectinload(Conversation.report).options(
                joinedload(Report.reporter, innerjoin=True),
                selectinload(Report.reasons),
                selectinload(Report.post).options(*post_loads),
                selectinload(Report.comment).options(*comment_loads),
            ),
        )
    row = (await session.execute(query)).one_or_none()
    if row is None:
        return None
    return row[0], row[1]


async def team_conversation_slugs_for_reports(
    session: AsyncSession, report_ids: set[int]
) -> dict[int, list[str]]:
    """
    Map report ids to the slugs of their conversations, oldest first.

    Reports without a conversation are left out.
    """
    if not report_ids:
        return {}
    rows = await session.execute(
        select(Conversation.report_id, Conversation.slug)
        .where(Conversation.report_id.in_(sorted(report_ids)))
        .order_by(Conversation.id)
    )
    slugs: dict[int, list[str]] = {}
    for report_id, slug in rows:
        # IN leaves out NULL report ids
        slugs.setdefault(cast(int, report_id), []).append(slug)
    return slugs


async def team_conversation_slugs_for_bans(
    session: AsyncSession, ban_ids: set[int]
) -> dict[int, str]:
    """Map ban ids to the slugs of their conversations. Bans without one are left out."""
    if not ban_ids:
        return {}
    rows = await session.execute(
        select(Conversation.ban_id, Conversation.slug).where(
            Conversation.ban_id.in_(sorted(ban_ids))
        )
    )
    # IN leaves out NULL ban ids
    return {cast(int, ban_id): slug for ban_id, slug in rows}


async def mark_team_read(
    session: AsyncSession, *, conversation_id: int, user_id: int, at: datetime
) -> None:
    """Save when a modmail holder last read a team conversation. Their first read adds the row."""
    await session.execute(
        insert(ConversationParticipant)
        .values(conversation_id=conversation_id, user_id=user_id, is_team=True, last_read_at=at)
        .on_conflict_do_update(
            index_elements=["conversation_id", "user_id", "is_team"],
            set_={"last_read_at": at},
        )
    )


async def list_team_conversations(
    session: AsyncSession,
    *,
    holder_id: int,
    state: TeamState,
    limit: int,
    after: str | None,
    before: str | None,
) -> tuple[list[TeamInboxRow], str | None, str | None]:
    """
    List a page of team conversations, most recently active first with ties ordered by id.

    `after` and `before` are slugs of team conversations in any state. Give only one. The page
    starts right after the `after` conversation or ends right before the `before` one. If
    `limit` conversations or fewer come before the `before` one, the first page is returned.

    The returned slugs are the next page's `after`, None on the last page, then the previous page's
    `before`, None on the first page.
    """
    team_row = aliased(ConversationParticipant)
    # one extra row tells whether a next page exists
    query = (
        select(Conversation, User, _team_unread(team_row, holder_id))
        .join(
            ConversationParticipant,
            and_(
                ConversationParticipant.conversation_id == Conversation.id,
                ConversationParticipant.is_team.is_(False),
            ),
        )
        .join(User, User.id == ConversationParticipant.user_id)
        .outerjoin(
            team_row,
            and_(
                team_row.conversation_id == Conversation.id,
                team_row.user_id == holder_id,
                team_row.is_team.is_(True),
            ),
        )
        .where(Conversation.team_state == state)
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
                    select(Conversation.last_activity_at, Conversation.id).where(
                        Conversation.slug == slug, Conversation.team_state.is_not(None)
                    )
                )
            ).one_or_none()
        if cursor is None:
            raise ConversationNotFound(cursor_slug)
        position = tuple_(Conversation.last_activity_at, Conversation.id)
        cursor_position = tuple_(cursor.last_activity_at, cursor.id)
        query = query.where(
            position > cursor_position if before is not None else position < cursor_position
        )
    # a `before` page reads backwards from its cursor, then is put back in display order
    query = query.order_by(
        *(
            (Conversation.last_activity_at.asc(), Conversation.id.asc())
            if before is not None
            else (Conversation.last_activity_at.desc(), Conversation.id.desc())
        )
    )

    rows = [
        TeamInboxRow(conversation, user, unread)
        for conversation, user, unread in (await session.execute(query)).all()
    ]
    if before is not None:
        if len(rows) <= limit:
            return await list_team_conversations(
                session, holder_id=holder_id, state=state, limit=limit, after=None, before=None
            )
        shown = rows[:limit][::-1]
        return shown, shown[-1].conversation.slug, shown[0].conversation.slug
    prev_before = rows[0].conversation.slug if after is not None and rows else None
    if len(rows) > limit:
        return rows[:limit], rows[limit - 1].conversation.slug, prev_before
    return rows, None, prev_before


async def count_unread_team_conversations(session: AsyncSession, holder_id: int) -> int:
    """Count a modmail holder's unread team conversations. Archived ones don't count."""
    team_row = aliased(ConversationParticipant)
    query = (
        select(func.count())
        .select_from(Conversation)
        .outerjoin(
            team_row,
            and_(
                team_row.conversation_id == Conversation.id,
                team_row.user_id == holder_id,
                team_row.is_team.is_(True),
            ),
        )
        .where(
            Conversation.team_state.in_([TeamState.NEW, TeamState.IN_PROGRESS]),
            _team_unread(team_row, holder_id),
        )
    )
    return (await session.execute(query)).scalar_one()
