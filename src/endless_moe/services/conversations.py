"""Private messages and the user side of modmail."""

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

APPEAL_SUBJECTS = {
    "post": "Appeal: removed post",
    "comment": "Appeal: removed comment",
    "deleted_post": "Appeal: deleted post",
    "deleted_comment": "Appeal: deleted comment",
}


class AppealExists(Exception):
    """The item was already appealed."""

    def __init__(self, slug: str) -> None:
        super().__init__(f"appeal conversation {slug} exists")
        self.slug = slug


class ConversationInvalid(Exception):
    """
    `errors` maps form fields to messages. `values` refills the form.

    `recipient` is None when writing to the mod team.
    """

    def __init__(
        self, recipient: User | None, values: dict[str, str], errors: dict[str, str]
    ) -> None:
        super().__init__(f"conversation invalid: {', '.join(errors)}")
        self.recipient = recipient
        self.values = values
        self.errors = errors


class MessageInvalid(Exception):
    """`errors` maps form fields to messages. `values` refills the form."""

    def __init__(self, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(f"message invalid: {', '.join(errors)}")
        self.values = values
        self.errors = errors


@dataclass(frozen=True)
class MessageView:
    slug: str
    created_at: datetime
    # None for mod team messages
    author: User | None
    # written by the viewer but not for the mod team
    own: bool
    deleted: bool
    # None when deleted
    text_html: str | None
    # name shown on mod team messages
    team_label: str | None = None


@dataclass(frozen=True)
class ConversationView:
    """Messages are oldest first. `other` is None when talking to the mod team."""

    conversation: Conversation
    other: User | None
    messages: list[MessageView]
    can_reply: bool
    team: bool = False
    # link to the appealed item unless it was deleted
    item_url: str | None = None
    # the appealed item was deleted
    item_deleted: bool = False


@dataclass(frozen=True)
class AppealTarget:
    """A post or comment its author can appeal. `existing_slug` is set if they already did."""

    post: Post
    comment: Comment | None
    existing_slug: str | None

    @property
    def subject(self) -> str:
        item: Post | Comment = self.post if self.comment is None else self.comment
        kind = "post" if self.comment is None else "comment"
        return APPEAL_SUBJECTS[f"deleted_{kind}" if item.admin_deleted else kind]

    @property
    def item_url(self) -> str:
        if self.comment is None:
            return self.post.url_path
        return f"{self.post.url_path}#comment-{self.comment.slug}"


@dataclass(frozen=True)
class ConversationPage:
    rows: list[ConversationRow]
    next_after: str | None
    prev_before: str | None = None


def _start_fields(recipient: User | None, subject: str, text: str) -> tuple[str, str]:
    """Clean up and validate the fields of a new conversation."""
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
        return not sender.banned and sender.id != recipient.id and recipient.deleted_at is None

    async def compose_target(self, viewer: Viewer, username: str) -> User:
        """Look up the user `viewer` wants to write to and check that they can."""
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
        # rendering uses the message's slug, which create_message assigns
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
        # after the commit so failed attempts don't count
        await count_attempt(self.redis, limit_key)
        return conversation

    async def start_with_team(
        self, *, actor: Viewer, subject: str, text: str, origin: Origin
    ) -> Conversation:
        """Start a modmail conversation. Banned users can do this too."""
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
        # rendering uses the message's slug, which create_message assigns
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
        # after the commit so failed attempts don't count
        await count_attempt(self.redis, limit_key)
        return conversation

    async def appeal_target(
        self, viewer: Viewer, post_slug: str, comment_slug: str | None
    ) -> AppealTarget:
        """
        Look up a removed or admin-deleted item for its author to appeal.

        Banned users can appeal. The post a comment is on can be in any state.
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
        Open a modmail conversation about the item and return its slug.

        If there already is one, its slug is returned when `text` is blank. Otherwise `AppealExists`
        is raised so the form can keep the text.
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
            # savepoint because a full rollback would expire the user the page renders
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
            # the same item was appealed twice at once. asyncpg's exception is at .orig.__cause__
            cause = getattr(error.orig, "__cause__", None)
            if getattr(cause, "constraint_name", None) not in APPEAL_UNIQUE_INDEXES:
                raise
            existing = await appeal_conversation_slug(
                self.session, post_id=post_id, comment_id=comment_id
            )
            # the insert above conflicted with this conversation
            assert existing is not None
            raise AppealExists(existing) from error
        # rendering uses the message's slug, which create_message assigns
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
        # after the commit so failed attempts don't count
        await count_attempt(self.redis, limit_key)
        return conversation.slug

    async def reply(self, *, actor: Viewer, slug: str, text: str) -> Message:
        """Reply to a conversation. Replying to archived modmail reopens it."""
        # locked so modmail can't be archived mid-reply
        found = await get_conversation(self.session, slug=slug, user_id=actor.id, lock=True)
        if found is None:
            raise ConversationNotFound(slug)
        conversation, _, other = found
        if conversation.team_state is None:
            # only modmail conversations are missing the other user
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
        # rendering uses the message's slug, which create_message assigns
        message.text_html = render_markdown(
            normalized_text, message.markdown_id_prefix, await list_group_paths(self.session)
        )
        if conversation.team_state == TeamState.ARCHIVED:
            conversation.team_state = TeamState.IN_PROGRESS
        await self.session.commit()
        return message

    async def delete_message(self, *, actor: Viewer, slug: str, message_slug: str) -> None:
        """Delete your own message. Modmail messages can't be deleted."""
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
        Load a conversation and mark it read.

        In modmail, private notes are hidden and mods show up under a team label.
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
            # the user sees the label instead of the mod who wrote it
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
        # only modmail conversations are missing the other user
        assert other is not None
        return ConversationView(conversation, other, views, self.may_send(actor, other))

    async def inbox(
        self, viewer: Viewer, after: str | None, before: str | None
    ) -> ConversationPage:
        """List `viewer`'s conversations, most recently active first."""
        rows, next_after, prev_before = await list_conversations(
            self.session,
            user_id=viewer.id,
            limit=CONVERSATIONS_PER_PAGE,
            after=after,
            before=before,
        )
        return ConversationPage(rows, next_after, prev_before)

    async def unread_count(self, viewer: Viewer) -> int:
        return await count_unread_conversations(self.session, viewer.id)
