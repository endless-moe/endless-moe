"""Conversations and their messages: creating, reading, listing, unread state, deletion, purge."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import ColumnElement, CursorResult, and_, exists, func, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, joinedload
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.orm.util import AliasedClass

from endless_moe.db import insert_with_slug
from endless_moe.errors import NotFound
from endless_moe.lib.slug import is_slug
from endless_moe.models.conversation import Conversation, ConversationParticipant, Message
from endless_moe.models.user import User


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
    """A conversation in a user's list, with the other participant and the user's unread mark."""

    conversation: Conversation
    other: User
    unread: bool


def _unread(participant: type[ConversationParticipant] | AliasedClass[Any]) -> ColumnElement[bool]:
    """
    Whether `participant`'s conversation holds a live message by someone else newer than
    `participant` last read it.
    """
    return exists().where(
        Message.conversation_id == participant.conversation_id,
        Message.author_id != participant.user_id,
        Message.deleted_at.is_(None),
        or_(participant.last_read_at.is_(None), Message.created_at > participant.last_read_at),
    )


async def create_conversation(
    session: AsyncSession, *, creator: User, recipient: User, subject: str, at: datetime
) -> Conversation:
    """Insert a conversation created and last active at `at`, and a participant row per side."""
    conversation = await insert_with_slug(
        session,
        Conversation,
        subject=subject,
        creator_id=creator.id,
        created_at=at,
        last_activity_at=at,
    )
    session.add_all(
        [
            ConversationParticipant(conversation_id=conversation.id, user_id=creator.id),
            ConversationParticipant(conversation_id=conversation.id, user_id=recipient.id),
        ]
    )
    return conversation


async def create_message(
    session: AsyncSession, *, conversation: Conversation, author: User, text: str, at: datetime
) -> Message:
    """
    Insert a message created at `at` and make `at` the conversation's last activity; `author`
    is set on it as already loaded.
    """
    message = await insert_with_slug(
        session,
        Message,
        conversation_id=conversation.id,
        author_id=author.id,
        text=text,
        created_at=at,
    )
    conversation.last_activity_at = at
    set_committed_value(message, "author", author)
    return message


async def get_conversation(
    session: AsyncSession, *, slug: str, user_id: int
) -> tuple[Conversation, ConversationParticipant, User] | None:
    """
    Return the conversation with `slug`, case-insensitively, with user `user_id`'s participant
    row and the other participant's user (grants not loaded); `None` when there is none or
    user `user_id` isn't in it.
    """
    slug = slug.lower()
    # as in data.posts.get_post
    if not is_slug(slug):
        return None
    own = aliased(ConversationParticipant)
    other = aliased(ConversationParticipant)
    query = (
        select(Conversation, own, User)
        .join(own, and_(own.conversation_id == Conversation.id, own.user_id == user_id))
        .join(other, and_(other.conversation_id == Conversation.id, other.user_id != user_id))
        .join(User, User.id == other.user_id)
        .where(Conversation.slug == slug)
    )
    row = (await session.execute(query)).one_or_none()
    if row is None:
        return None
    return row[0], row[1], row[2]


async def list_messages(session: AsyncSession, conversation_id: int) -> list[Message]:
    """Return every message in conversation `conversation_id`, oldest first, authors loaded."""
    query = (
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .options(joinedload(Message.author, innerjoin=True))
        .order_by(Message.created_at, Message.id)
    )
    return list(await session.scalars(query))


async def lock_message(session: AsyncSession, *, conversation_id: int, slug: str) -> Message | None:
    """
    Return the message in conversation `conversation_id` with `slug`, case-insensitively,
    locked until the transaction ends; relations not loaded.
    """
    slug = slug.lower()
    # as in data.posts.get_post
    if not is_slug(slug):
        return None
    query = (
        select(Message)
        .where(Message.conversation_id == conversation_id, Message.slug == slug)
        .with_for_update()
    )
    return await session.scalar(query)


async def list_conversations(
    session: AsyncSession, *, user_id: int, limit: int, after: str | None
) -> tuple[list[ConversationRow], str | None]:
    """
    Return up to `limit` of user `user_id`'s conversations, most recently active first, and the
    slug to pass as `after` for the next page (`None` on the last page).

    `after` is the slug of a conversation the user is in, case-insensitive: the page starts with
    the conversation ordered right after it. Ties on `last_activity_at` break on `id`. Raises
    `ConversationNotFound` for an unknown `after` or one the user isn't in.
    """
    own = aliased(ConversationParticipant)
    other = aliased(ConversationParticipant)
    # one extra row tells whether a next page exists
    query = (
        select(Conversation, User, _unread(own))
        .join(own, and_(own.conversation_id == Conversation.id, own.user_id == user_id))
        .join(other, and_(other.conversation_id == Conversation.id, other.user_id != user_id))
        .join(User, User.id == other.user_id)
        .order_by(Conversation.last_activity_at.desc(), Conversation.id.desc())
        .limit(limit + 1)
    )
    if after is not None:
        slug = after.lower()
        cursor = None
        # as in data.posts.get_post
        if is_slug(slug):
            cursor = (
                await session.execute(
                    select(Conversation.last_activity_at, Conversation.id)
                    .join(
                        ConversationParticipant,
                        and_(
                            ConversationParticipant.conversation_id == Conversation.id,
                            ConversationParticipant.user_id == user_id,
                        ),
                    )
                    .where(Conversation.slug == slug)
                )
            ).one_or_none()
        if cursor is None:
            raise ConversationNotFound(after)
        query = query.where(
            tuple_(Conversation.last_activity_at, Conversation.id)
            < tuple_(cursor.last_activity_at, cursor.id)
        )

    rows = [
        ConversationRow(conversation, other_user, unread)
        for conversation, other_user, unread in (await session.execute(query)).all()
    ]
    if len(rows) > limit:
        return rows[:limit], rows[limit - 1].conversation.slug
    return rows, None


async def count_unread_conversations(session: AsyncSession, user_id: int) -> int:
    """Return how many of user `user_id`'s conversations are unread for them."""
    query = (
        select(func.count())
        .select_from(ConversationParticipant)
        .where(ConversationParticipant.user_id == user_id, _unread(ConversationParticipant))
    )
    return (await session.execute(query)).scalar_one()


async def delete_user_messages(session: AsyncSession, *, user: User, at: datetime) -> None:
    """Mark every message by `user` not already deleted as deleted at `at`."""
    # modmail adds messages written on the moderation team's behalf; this must leave them alone
    await session.execute(
        update(Message)
        .where(Message.author_id == user.id, Message.deleted_at.is_(None))
        .values(deleted_at=at)
    )


async def delete_user_subjects(session: AsyncSession, *, user: User, at: datetime) -> None:
    """Mark the subject of every conversation `user` started as deleted at `at`, once."""
    await session.execute(
        update(Conversation)
        .where(Conversation.creator_id == user.id, Conversation.subject_deleted_at.is_(None))
        .values(subject_deleted_at=at)
    )


async def purge_deleted_messages(session: AsyncSession, *, before: datetime) -> int:
    """
    Erase the text of messages deleted before `before` and not purged yet; return how many.

    The rows stay. Every live message has text, so NULL text marks a purged one.
    """
    result = await session.execute(
        update(Message)
        .where(Message.deleted_at < before, Message.text.is_not(None))
        .values(text=None, text_html=None)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount


async def purge_deleted_subjects(session: AsyncSession, *, before: datetime) -> int:
    """Erase the subjects marked deleted before `before` and not purged yet; return how many."""
    result = await session.execute(
        update(Conversation)
        .where(Conversation.subject_deleted_at < before, Conversation.subject.is_not(None))
        .values(subject=None)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], result).rowcount
