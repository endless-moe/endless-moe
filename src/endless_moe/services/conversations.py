"""
Starting conversations, replying, reading one, listing them and deleting a message: the
operations the message routes perform.

Starting is rate limited per user, conversations with the moderation team included; two
concurrent starts can exceed the limit by one. Replies aren't limited.

A team conversation reaches its user through these operations too: its team messages without
their author, and without its private notes.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.conversations import (
    ConversationNotFound,
    ConversationRow,
    MessageNotFound,
    count_unread_conversations,
    create_conversation,
    create_message,
    create_team_conversation,
    get_conversation,
    list_conversations,
    list_messages,
    lock_message,
)
from endless_moe.data.groups import list_group_paths
from endless_moe.data.posts import normalize_text
from endless_moe.data.rate_limits import (
    RateLimited,
    attempt_count,
    count_attempt,
    rate_limit_key,
    retry_after,
)
from endless_moe.data.users import UserNotFound, get_user_by_username
from endless_moe.errors import Banned, NotAllowed
from endless_moe.lib.markdown import render_markdown
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.conversation import (
    TEAM_NAME,
    Conversation,
    Message,
    TeamKind,
    TeamState,
    validate_subject,
)
from endless_moe.models.post import validate_text
from endless_moe.models.user import User

CONVERSATIONS_PER_PAGE = 25

BLANK_TEXT = "Messages can't be blank."


class ConversationInvalid(Exception):
    """
    Start refused; `errors` maps form field names to messages.

    `values` holds `subject` and `text` as normalized, for re-rendering the form to `recipient`,
    `None` for a conversation with the moderation team.
    """

    def __init__(
        self, recipient: User | None, values: dict[str, str], errors: dict[str, str]
    ) -> None:
        super().__init__(f"conversation invalid: {', '.join(errors)}")
        self.recipient = recipient
        self.values = values
        self.errors = errors


class MessageInvalid(Exception):
    """Reply refused; `errors` maps `text` to its message, `values` holds `text` as normalized."""

    def __init__(self, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(f"message invalid: {', '.join(errors)}")
        self.values = values
        self.errors = errors


@dataclass(frozen=True)
class MessageView:
    """One message as a participant sees it."""

    slug: str
    created_at: datetime
    # None for a message sent for the moderation team
    author: User | None
    # the viewer wrote it as themself
    own: bool
    deleted: bool
    # None when deleted
    text_html: str | None
    # the sender's name as the user sees it, for a message sent for the moderation team
    team_label: str | None = None


@dataclass(frozen=True)
class ConversationView:
    """
    A conversation as a participant sees it, oldest message first. `other` is `None` and `team`
    True for a conversation with the moderation team.
    """

    conversation: Conversation
    other: User | None
    messages: list[MessageView]
    can_reply: bool
    team: bool = False


@dataclass(frozen=True)
class ConversationPage:
    """A page of a user's conversations; `next_after` is `None` on the last page."""

    rows: list[ConversationRow]
    next_after: str | None


def _start_fields(recipient: User | None, subject: str, text: str) -> tuple[str, str]:
    """
    Return `subject` trimmed and `text` normalized, or raise `ConversationInvalid` for
    `recipient` with every field error.
    """
    subject = subject.strip()
    normalized_text = normalize_text(text)
    errors = {}
    try:
        validate_subject(subject)
    except ValueError as error:
        errors["subject"] = str(error)
    if normalized_text is None:
        errors["text"] = BLANK_TEXT
    else:
        try:
            validate_text(normalized_text)
        except ValueError as error:
            errors["text"] = str(error)
    if normalized_text is None or errors:
        values = {"subject": subject, "text": normalized_text or ""}
        raise ConversationInvalid(recipient, values, errors)
    return subject, normalized_text


class ConversationService:
    def __init__(self, session: AsyncSession, redis: Redis, settings: Settings) -> None:
        self.session = session
        self.redis = redis
        self.settings = settings

    def may_send(self, sender: User, recipient: User) -> bool:
        """Return whether `sender` may start a conversation with or reply to `recipient`."""
        return not sender.banned and sender.id != recipient.id and recipient.deleted_at is None

    async def compose_target(self, user: User, username: str) -> User:
        """
        Return the user named `username`, case-insensitively, for `user` to write to.

        Raises `Banned` for a banned user; `UserNotFound` for an unknown or deleted account;
        `NotAllowed` when `user` may not send to them.
        """
        if user.banned:
            raise Banned
        recipient = await get_user_by_username(self.session, username)
        if recipient is None:
            raise UserNotFound(username)
        if not self.may_send(user, recipient):
            raise NotAllowed(f"messages to {username} refused")
        return recipient

    async def start(
        self, *, user: User, username: str, subject: str, text: str, origin: Origin
    ) -> Conversation:
        """
        Start a conversation from `user` to the user named `username` with its first message.

        Raises what `compose_target` raises; `RateLimited` without checking the fields once
        `user` has started `conversation_user_limit` conversations in the window; and
        `ConversationInvalid` with every field error. Writes an audit event naming the
        conversation.
        """
        recipient = await self.compose_target(user, username)
        limit_key = rate_limit_key("conversation", str(user.id))
        if await attempt_count(self.redis, limit_key) >= self.settings.conversation_user_limit:
            raise RateLimited(await retry_after(self.redis, limit_key))
        subject, normalized_text = _start_fields(recipient, subject, text)

        now = datetime.now(UTC)
        conversation = await create_conversation(
            self.session, creator=user, recipient=recipient, subject=subject, at=now
        )
        message = await create_message(
            self.session, conversation=conversation, author=user, text=normalized_text, at=now
        )
        # needs the slug create_message assigns; flushed as an UPDATE by the commit
        message.text_html = render_markdown(
            normalized_text, message.markdown_id_prefix, await list_group_paths(self.session)
        )
        record_audit_event(
            self.session,
            action=AuditAction.CONVERSATION_STARTED,
            origin=origin,
            actor_id=user.id,
            target_user_id=recipient.id,
            details={"conversation_id": conversation.id},
        )
        await self.session.commit()
        # after the commit so only created conversations count toward the limit
        await count_attempt(self.redis, limit_key)
        return conversation

    async def start_with_team(
        self, *, user: User, subject: str, text: str, origin: Origin
    ) -> Conversation:
        """
        Start a conversation from `user` to the moderation team with its first message, in the
        New state.

        Raises `RateLimited` as `start` does, counted with `start`; and `ConversationInvalid`
        with every field error. Writes an audit event naming the conversation.
        """
        limit_key = rate_limit_key("conversation", str(user.id))
        if await attempt_count(self.redis, limit_key) >= self.settings.conversation_user_limit:
            raise RateLimited(await retry_after(self.redis, limit_key))
        subject, normalized_text = _start_fields(None, subject, text)

        now = datetime.now(UTC)
        conversation = await create_team_conversation(
            self.session, user=user, creator=user, subject=subject, state=TeamState.NEW, at=now
        )
        message = await create_message(
            self.session, conversation=conversation, author=user, text=normalized_text, at=now
        )
        # as in start
        message.text_html = render_markdown(
            normalized_text, message.markdown_id_prefix, await list_group_paths(self.session)
        )
        record_audit_event(
            self.session,
            action=AuditAction.CONVERSATION_STARTED,
            origin=origin,
            actor_id=user.id,
            details={"conversation_id": conversation.id, "team": True},
        )
        await self.session.commit()
        # as in start
        await count_attempt(self.redis, limit_key)
        return conversation

    async def reply(self, *, user: User, slug: str, text: str) -> Message:
        """
        Add a message by `user` to the conversation with `slug`.

        Raises `ConversationNotFound` for an unknown conversation or one `user` isn't on the
        user side of; `Banned` for a banned user in an ordinary conversation (a banned user
        writes to the team); `NotAllowed` when `user` may not send to the other participant;
        `MessageInvalid` for blank or invalid text. A reply to an archived team conversation
        moves it to In progress.
        """
        # locked so a holder's archive can't interleave with a reply to a team conversation
        found = await get_conversation(self.session, slug=slug, user_id=user.id, lock=True)
        if found is None:
            raise ConversationNotFound(slug)
        conversation, _, other = found
        if conversation.team_state is None:
            # every ordinary conversation has a user on each side
            assert other is not None
            if user.banned:
                raise Banned
            if not self.may_send(user, other):
                raise NotAllowed(f"reply refused in conversation {conversation.slug}")

        normalized_text = normalize_text(text)
        if normalized_text is None:
            raise MessageInvalid({"text": ""}, {"text": BLANK_TEXT})
        try:
            validate_text(normalized_text)
        except ValueError as error:
            raise MessageInvalid({"text": normalized_text}, {"text": str(error)}) from error

        message = await create_message(
            self.session,
            conversation=conversation,
            author=user,
            text=normalized_text,
            at=datetime.now(UTC),
        )
        # as in start
        message.text_html = render_markdown(
            normalized_text, message.markdown_id_prefix, await list_group_paths(self.session)
        )
        if conversation.team_state == TeamState.ARCHIVED:
            conversation.team_state = TeamState.IN_PROGRESS
        await self.session.commit()
        return message

    async def delete_message(self, *, user: User, slug: str, message_slug: str) -> None:
        """
        Delete the message with `message_slug` in the conversation with `slug`.

        Raises `ConversationNotFound` for an unknown conversation or one `user` isn't in;
        `MessageNotFound` for a message not in that conversation; `NotAllowed` when `user`
        didn't write it or it is in a team conversation. A message already deleted stays as it
        is. The conversation's last-activity time doesn't change.
        """
        found = await get_conversation(self.session, slug=slug, user_id=user.id)
        if found is None:
            raise ConversationNotFound(slug)
        conversation, _, _ = found
        if conversation.team_state is not None:
            raise NotAllowed(f"delete refused in team conversation {conversation.slug}")
        message = await lock_message(
            self.session, conversation_id=conversation.id, slug=message_slug
        )
        if message is None:
            raise MessageNotFound(message_slug)
        if message.author_id != user.id:
            raise NotAllowed(f"delete refused for message {message.slug}")
        if message.deleted_at is not None:
            return
        message.deleted_at = datetime.now(UTC)
        await self.session.commit()

    async def conversation(self, user: User, slug: str) -> ConversationView:
        """
        Return the conversation with `slug` as `user` sees it, and mark it read for `user`.

        In a team conversation, private notes are left out, and team messages carry the label
        the user sees in place of their author.

        Raises `ConversationNotFound` for an unknown conversation or one `user` isn't on the
        user side of.
        """
        found = await get_conversation(self.session, slug=slug, user_id=user.id)
        if found is None:
            raise ConversationNotFound(slug)
        conversation, participant, other = found
        messages = await list_messages(self.session, conversation.id)
        participant.last_read_at = datetime.now(UTC)
        await self.session.commit()
        views = []
        for message in messages:
            if message.team_kind == TeamKind.PRIVATE_NOTE:
                continue
            deleted = message.deleted_at is not None
            text_html = None if deleted else message.text_html
            if message.team_kind is None:
                views.append(
                    MessageView(
                        slug=message.slug,
                        created_at=message.created_at,
                        author=message.author,
                        own=message.author_id == user.id,
                        deleted=deleted,
                        text_html=text_html,
                    )
                )
                continue
            team_label = TEAM_NAME
            if message.team_kind == TeamKind.TEAM_NAMED:
                team_label = f"{TEAM_NAME} ({message.author.username or '[deleted]'})"
            # author left out: the label is all the user sees of the sender
            views.append(
                MessageView(
                    slug=message.slug,
                    created_at=message.created_at,
                    author=None,
                    own=False,
                    deleted=deleted,
                    text_html=text_html,
                    team_label=team_label,
                )
            )
        if conversation.team_state is not None:
            return ConversationView(conversation, None, views, can_reply=True, team=True)
        # as in reply
        assert other is not None
        return ConversationView(conversation, other, views, self.may_send(user, other))

    async def inbox(self, user: User, after: str | None) -> ConversationPage:
        """
        Return a page of `user`'s conversations, most recently active first.

        Raises `ConversationNotFound` for an unknown `after` or one `user` isn't in.
        """
        rows, next_after = await list_conversations(
            self.session, user_id=user.id, limit=CONVERSATIONS_PER_PAGE, after=after
        )
        return ConversationPage(rows, next_after)

    async def unread_count(self, user: User) -> int:
        """Return how many of `user`'s conversations are unread for them."""
        return await count_unread_conversations(self.session, user.id)
