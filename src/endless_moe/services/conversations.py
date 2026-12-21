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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.config import Settings
from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.comments import CommentNotFound, get_comment
from endless_moe.data.conversations import (
    APPEAL_UNIQUE_INDEXES,
    ConversationNotFound,
    ConversationRow,
    MessageNotFound,
    appeal_conversation_slug,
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
from endless_moe.data.posts import PostNotFound, get_post, normalize_text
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
from endless_moe.models.comment import Comment
from endless_moe.models.conversation import (
    TEAM_NAME,
    Conversation,
    Message,
    TeamKind,
    TeamState,
    validate_subject,
)
from endless_moe.models.post import Post, validate_text
from endless_moe.models.user import User
from endless_moe.models.viewer import Viewer

CONVERSATIONS_PER_PAGE = 25

BLANK_TEXT = "Messages can't be blank."

# the fixed subject of an appeal conversation, by the appealed item's kind and state
APPEAL_SUBJECTS = {
    "post": "Appeal: removed post",
    "comment": "Appeal: removed comment",
    "deleted_post": "Appeal: deleted post",
    "deleted_comment": "Appeal: deleted comment",
}


class AppealExists(Exception):
    """Appeal text refused: the item's appeal conversation `slug` exists, and takes replies."""

    def __init__(self, slug: str) -> None:
        super().__init__(f"appeal conversation {slug} exists")
        self.slug = slug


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
    # the appealed post or comment's page, for a conversation about one that isn't deleted
    item_url: str | None = None
    # the conversation is about a post or comment that has been deleted
    item_deleted: bool = False


@dataclass(frozen=True)
class AppealTarget:
    """
    A removed or admin-deleted post or comment its author may appeal; `existing_slug` names
    the team conversation already about it, if any.
    """

    post: Post
    comment: Comment | None
    existing_slug: str | None

    @property
    def subject(self) -> str:
        """The appeal conversation's fixed subject; an admin deletion outranks a removal."""
        item: Post | Comment = self.post if self.comment is None else self.comment
        kind = "post" if self.comment is None else "comment"
        return APPEAL_SUBJECTS[f"deleted_{kind}" if item.admin_deleted else kind]

    @property
    def item_url(self) -> str:
        """The item's place on the post page."""
        if self.comment is None:
            return self.post.url_path
        return f"{self.post.url_path}#comment-{self.comment.slug}"


@dataclass(frozen=True)
class ConversationPage:
    """
    A page of a user's conversations; `next_after` is `None` on the last page, `prev_before` on
    the first.
    """

    rows: list[ConversationRow]
    next_after: str | None
    prev_before: str | None = None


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

    def may_send(self, sender: Viewer, recipient: User) -> bool:
        """Return whether `sender` may start a conversation with or reply to `recipient`."""
        return not sender.banned and sender.id != recipient.id and recipient.deleted_at is None

    async def compose_target(self, viewer: Viewer, username: str) -> User:
        """
        Return the user named `username`, case-insensitively, for `viewer` to write to.

        Raises `Banned` for a banned user; `UserNotFound` for an unknown or deleted account;
        `NotAllowed` when `viewer` may not send to them.
        """
        if viewer.banned:
            raise Banned
        recipient = await get_user_by_username(self.session, username)
        if recipient is None:
            raise UserNotFound(username)
        if not self.may_send(viewer, recipient):
            raise NotAllowed(f"messages to {username} refused")
        return recipient

    async def start(
        self, *, actor: Viewer, username: str, subject: str, text: str, origin: Origin
    ) -> Conversation:
        """
        Start a conversation from `actor` to the user named `username` with its first message.

        Raises what `compose_target` raises; `RateLimited` without checking the fields once
        `actor` has started `conversation_user_limit` conversations in the window; and
        `ConversationInvalid` with every field error. Writes an audit event naming the
        conversation.
        """
        recipient = await self.compose_target(actor, username)
        limit_key = rate_limit_key("conversation", str(actor.id))
        if await attempt_count(self.redis, limit_key) >= self.settings.conversation_user_limit:
            raise RateLimited(await retry_after(self.redis, limit_key))
        subject, normalized_text = _start_fields(recipient, subject, text)

        now = datetime.now(UTC)
        conversation = await create_conversation(
            self.session, creator_id=actor.id, recipient=recipient, subject=subject, at=now
        )
        message = await create_message(
            self.session,
            conversation=conversation,
            author_id=actor.id,
            text=normalized_text,
            at=now,
        )
        # needs the slug create_message assigns; flushed as an UPDATE by the commit
        message.text_html = render_markdown(
            normalized_text, message.markdown_id_prefix, await list_group_paths(self.session)
        )
        record_audit_event(
            self.session,
            action=AuditAction.CONVERSATION_STARTED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=recipient.id,
            details={"conversation_id": conversation.id},
        )
        await self.session.commit()
        # after the commit so only created conversations count toward the limit
        await count_attempt(self.redis, limit_key)
        return conversation

    async def start_with_team(
        self, *, actor: Viewer, subject: str, text: str, origin: Origin
    ) -> Conversation:
        """
        Start a conversation from `actor` to the moderation team with its first message, in the
        New state.

        Raises `RateLimited` as `start` does, counted with `start`; and `ConversationInvalid`
        with every field error. Writes an audit event naming the conversation.
        """
        limit_key = rate_limit_key("conversation", str(actor.id))
        if await attempt_count(self.redis, limit_key) >= self.settings.conversation_user_limit:
            raise RateLimited(await retry_after(self.redis, limit_key))
        subject, normalized_text = _start_fields(None, subject, text)

        now = datetime.now(UTC)
        conversation = await create_team_conversation(
            self.session,
            user_id=actor.id,
            creator_id=actor.id,
            subject=subject,
            state=TeamState.NEW,
            at=now,
        )
        message = await create_message(
            self.session,
            conversation=conversation,
            author_id=actor.id,
            text=normalized_text,
            at=now,
        )
        # as in start
        message.text_html = render_markdown(
            normalized_text, message.markdown_id_prefix, await list_group_paths(self.session)
        )
        record_audit_event(
            self.session,
            action=AuditAction.CONVERSATION_STARTED,
            origin=origin,
            actor_id=actor.id,
            details={"conversation_id": conversation.id, "team": True},
        )
        await self.session.commit()
        # as in start
        await count_attempt(self.redis, limit_key)
        return conversation

    async def appeal_target(
        self, viewer: Viewer, post_slug: str, comment_slug: str | None
    ) -> AppealTarget:
        """
        Return the post with `post_slug`, or its comment with `comment_slug`, for `viewer` to
        appeal its removal or admin deletion.

        An admin-deleted item is a target, purged or not. Otherwise raises `PostNotFound` for
        an unknown post, or (without `comment_slug`) one that is deleted or not removed;
        `CommentNotFound` for an unknown comment, or one that is deleted or not removed; then
        `NotAllowed` when `viewer` didn't write the item. A comment's post may be in any state.
        Never raises `Banned`.
        """
        post = await get_post(self.session, post_slug)
        if post is None:
            raise PostNotFound(post_slug)
        if comment_slug is None:
            if not post.admin_deleted and (post.deleted_at is not None or post.removed_at is None):
                raise PostNotFound(post_slug)
            if post.user_id != viewer.id:
                raise NotAllowed(f"appeal refused for post {post.slug}")
            existing = await appeal_conversation_slug(
                self.session, post_id=post.id, comment_id=None
            )
            return AppealTarget(post, None, existing)
        comment = await get_comment(self.session, post, comment_slug)
        if comment is None or (
            not comment.admin_deleted
            and (comment.deleted_at is not None or comment.removed_at is None)
        ):
            raise CommentNotFound(comment_slug)
        if comment.user_id != viewer.id:
            raise NotAllowed(f"appeal refused for comment {comment.slug}")
        existing = await appeal_conversation_slug(self.session, post_id=None, comment_id=comment.id)
        return AppealTarget(post, comment, existing)

    async def appeal(
        self,
        *,
        actor: Viewer,
        post_slug: str,
        comment_slug: str | None,
        text: str,
        origin: Origin,
    ) -> str:
        """
        Start `actor`'s appeal of the item `appeal_target` names, as a team conversation about
        it with a fixed subject, in the New state; return the conversation's slug.

        Raises what `appeal_target` raises. When a conversation about the item exists, sends
        nothing: raises `AppealExists` for non-blank text, else returns its slug. Otherwise
        raises `RateLimited` as `start_with_team` does, counted with it, and
        `ConversationInvalid` for blank or invalid text; writes an audit event naming the
        conversation.
        """
        target = await self.appeal_target(actor, post_slug, comment_slug)
        if target.existing_slug is not None:
            if normalize_text(text) is not None:
                raise AppealExists(target.existing_slug)
            return target.existing_slug
        limit_key = rate_limit_key("conversation", str(actor.id))
        if await attempt_count(self.redis, limit_key) >= self.settings.conversation_user_limit:
            raise RateLimited(await retry_after(self.redis, limit_key))
        normalized_text = normalize_text(text)
        if normalized_text is None:
            raise ConversationInvalid(None, {"text": ""}, {"text": BLANK_TEXT})
        try:
            validate_text(normalized_text)
        except ValueError as error:
            raise ConversationInvalid(
                None, {"text": normalized_text}, {"text": str(error)}
            ) from error

        post_id = target.post.id if target.comment is None else None
        comment_id = None if target.comment is None else target.comment.id
        now = datetime.now(UTC)
        try:
            # a savepoint: a full rollback would expire the user the page renders
            async with self.session.begin_nested():
                conversation = await create_team_conversation(
                    self.session,
                    user_id=actor.id,
                    creator_id=actor.id,
                    subject=target.subject,
                    state=TeamState.NEW,
                    at=now,
                    post_id=post_id,
                    comment_id=comment_id,
                )
                message = await create_message(
                    self.session,
                    conversation=conversation,
                    author_id=actor.id,
                    text=normalized_text,
                    at=now,
                )
        except IntegrityError as error:
            # a concurrent appeal of the same item passed appeal_target too. asyncpg's
            # exception is at .orig.__cause__, as in data.users
            cause = getattr(error.orig, "__cause__", None)
            if getattr(cause, "constraint_name", None) not in APPEAL_UNIQUE_INDEXES:
                raise
            existing = await appeal_conversation_slug(
                self.session, post_id=post_id, comment_id=comment_id
            )
            # the index that refused the insert holds the winner's row
            assert existing is not None
            # the text is non-blank here, as when appeal_target finds the conversation
            raise AppealExists(existing) from error
        # as in start
        message.text_html = render_markdown(
            normalized_text, message.markdown_id_prefix, await list_group_paths(self.session)
        )
        record_audit_event(
            self.session,
            action=AuditAction.CONVERSATION_STARTED,
            origin=origin,
            actor_id=actor.id,
            details={"conversation_id": conversation.id, "team": True},
        )
        await self.session.commit()
        # as in start
        await count_attempt(self.redis, limit_key)
        return conversation.slug

    async def reply(self, *, actor: Viewer, slug: str, text: str) -> Message:
        """
        Add a message by `actor` to the conversation with `slug`.

        Raises `ConversationNotFound` for an unknown conversation or one `actor` isn't on the
        user side of; `Banned` for a banned user in an ordinary conversation (a banned user
        writes to the team); `NotAllowed` when `actor` may not send to the other participant;
        `MessageInvalid` for blank or invalid text. A reply to an archived team conversation
        moves it to In progress.
        """
        # locked so a holder's archive can't interleave with a reply to a team conversation
        found = await get_conversation(self.session, slug=slug, user_id=actor.id, lock=True)
        if found is None:
            raise ConversationNotFound(slug)
        conversation, _, other = found
        if conversation.team_state is None:
            # every ordinary conversation has a user on each side
            assert other is not None
            if actor.banned:
                raise Banned
            if not self.may_send(actor, other):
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
            author_id=actor.id,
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

    async def delete_message(self, *, actor: Viewer, slug: str, message_slug: str) -> None:
        """
        Delete the message with `message_slug` in the conversation with `slug`.

        Raises `ConversationNotFound` for an unknown conversation or one `actor` isn't in;
        `MessageNotFound` for a message not in that conversation; `NotAllowed` when `actor`
        didn't write it or it is in a team conversation. A message already deleted stays as it
        is. The conversation's last-activity time doesn't change.
        """
        found = await get_conversation(self.session, slug=slug, user_id=actor.id)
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
        if message.author_id != actor.id:
            raise NotAllowed(f"delete refused for message {message.slug}")
        if message.deleted_at is not None:
            return
        message.deleted_at = datetime.now(UTC)
        await self.session.commit()

    async def conversation(self, actor: Viewer, slug: str) -> ConversationView:
        """
        Return the conversation with `slug` as `actor` sees it, and mark it read for `actor`.

        In a team conversation, private notes are left out, and team messages carry the label
        the user sees in place of their author.

        Raises `ConversationNotFound` for an unknown conversation or one `actor` isn't on the
        user side of.
        """
        found = await get_conversation(self.session, slug=slug, user_id=actor.id, with_item=True)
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
                        own=message.author_id == actor.id,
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
            item_url = None
            item_deleted = False
            comment = conversation.comment
            if comment is not None:
                item_deleted = comment.deleted_at is not None
                item_url = f"{comment.post.url_path}#comment-{comment.slug}"
            elif conversation.post is not None:
                item_deleted = conversation.post.deleted_at is not None
                item_url = conversation.post.url_path
            return ConversationView(
                conversation,
                None,
                views,
                can_reply=True,
                team=True,
                item_url=None if item_deleted else item_url,
                item_deleted=item_deleted,
            )
        # as in reply
        assert other is not None
        return ConversationView(conversation, other, views, self.may_send(actor, other))

    async def inbox(
        self, viewer: Viewer, after: str | None, before: str | None
    ) -> ConversationPage:
        """
        Return a page of `viewer`'s conversations, most recently active first.

        Raises `ConversationNotFound` for an unknown `after` or `before`, or one `viewer` isn't
        in.
        """
        rows, next_after, prev_before = await list_conversations(
            self.session,
            user_id=viewer.id,
            limit=CONVERSATIONS_PER_PAGE,
            after=after,
            before=before,
        )
        return ConversationPage(rows, next_after, prev_before)

    async def unread_count(self, viewer: Viewer) -> int:
        """Return how many of `viewer`'s conversations are unread for them."""
        return await count_unread_conversations(self.session, viewer.id)
