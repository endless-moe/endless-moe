"""The mod side of modmail."""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.conversations import (
    ConversationNotFound,
    TeamInboxRow,
    count_unread_team_conversations,
    create_message,
    create_team_conversation,
    get_team_conversation,
    list_messages,
    list_team_conversations,
    mark_team_read,
)
from endless_moe.data.groups import list_group_paths
from endless_moe.data.posts import normalize_text
from endless_moe.data.reports import ReportNotFound, get_report
from endless_moe.data.users import UserNotFound, get_user_by_username
from endless_moe.errors import NotAllowed
from endless_moe.lib.markdown import render_markdown
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.ban import Ban
from endless_moe.models.comment import Comment
from endless_moe.models.conversation import (
    PUBLIC_TEAM_KINDS,
    Conversation,
    Message,
    TeamKind,
    TeamState,
)
from endless_moe.models.post import Post, validate_text
from endless_moe.models.report import Report
from endless_moe.models.user import User
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.conversations import BLANK_TEXT, ConversationInvalid, _start_fields

TEAM_CONVERSATIONS_PER_PAGE = 25

REPORT_REPLY_SUBJECT = "About your report"


class TeamMessageInvalid(Exception):
    """`errors` maps form fields to messages. `values` refills the form."""

    def __init__(self, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(f"team message invalid: {', '.join(errors)}")
        self.values = values
        self.errors = errors


class TeamConversationInvalid(Exception):
    """`errors` maps form fields to messages. `values` refills the form."""

    def __init__(self, recipient: User, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(f"team conversation invalid: {', '.join(errors)}")
        self.recipient = recipient
        self.values = values
        self.errors = errors


@dataclass(frozen=True)
class TeamMessageView:
    slug: str
    created_at: datetime
    # a `TeamKind` or None if the user sent it
    kind: str | None
    author: User
    deleted: bool
    # None when deleted
    text_html: str | None


@dataclass(frozen=True)
class Reference:
    """
    What a conversation is about, limited to what this mod can see.

    `kind` is "post", "comment", "ban" or "report". `post` is also set for comments. For reports,
    `post` and `comment` are the reported item.
    """

    kind: str
    post: Post | None = None
    comment: Comment | None = None
    # whether the mod viewing the conversation can see the item
    item_visible: bool = False
    # whether they can see `post`. a comment can be visible when its post isn't
    post_visible: bool = False
    # None if the item is hidden or has no text
    content_html: str | None = None
    ban: Ban | None = None
    ban_active: bool = False
    report: Report | None = None


@dataclass(frozen=True)
class TeamConversationView:
    """Messages are oldest first. `can_send` is False when the user is deleted."""

    conversation: Conversation
    user: User
    messages: list[TeamMessageView]
    can_send: bool
    reference: Reference | None = None


@dataclass(frozen=True)
class TeamInboxPage:
    rows: list[TeamInboxRow]
    next_after: str | None
    prev_before: str | None = None


class ModmailService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def inbox(
        self, actor: Viewer, state: TeamState, after: str | None, before: str | None
    ) -> TeamInboxPage:
        """List the conversations in `state`, most recently active first."""
        if not actor.may(Grant.MODMAIL):
            raise NotAllowed("team inbox refused")
        rows, next_after, prev_before = await list_team_conversations(
            self.session,
            holder_id=actor.id,
            state=state,
            limit=TEAM_CONVERSATIONS_PER_PAGE,
            after=after,
            before=before,
        )
        return TeamInboxPage(rows, next_after, prev_before)

    async def unread_count(self, actor: Viewer) -> int:
        """Count unread conversations, leaving out archived ones."""
        if not actor.may(Grant.MODMAIL):
            raise NotAllowed("team unread count refused")
        return await count_unread_team_conversations(self.session, actor.id)

    async def conversation(self, actor: Viewer, slug: str) -> TeamConversationView:
        """Load a conversation with its private notes and mark it read."""
        if not actor.may(Grant.MODMAIL):
            raise NotAllowed(f"team conversation {slug} refused")
        found = await get_team_conversation(self.session, slug, with_reference=True)
        if found is None:
            raise ConversationNotFound(slug)
        conversation, user = found
        messages = await list_messages(self.session, conversation.id)
        now = datetime.now(UTC)
        reference = await self._reference(actor, conversation, now)
        await mark_team_read(
            self.session, conversation_id=conversation.id, user_id=actor.id, at=now
        )
        await self.session.commit()
        views = []
        for message in messages:
            deleted = message.deleted_at is not None
            views.append(
                TeamMessageView(
                    slug=message.slug,
                    created_at=message.created_at,
                    kind=message.team_kind,
                    author=message.author,
                    deleted=deleted,
                    text_html=None if deleted else message.text_html,
                )
            )
        return TeamConversationView(
            conversation, user, views, can_send=user.deleted_at is None, reference=reference
        )

    async def _reference(
        self, actor: Viewer, conversation: Conversation, now: datetime
    ) -> Reference | None:
        if conversation.ban is not None:
            ban = conversation.ban
            return Reference("ban", ban=ban, ban_active=ban.active_at(now))
        report = conversation.report
        if report is not None:
            kind, post, comment = "report", report.post, report.comment
        elif conversation.post is not None:
            kind, post, comment = "post", conversation.post, None
        elif conversation.comment is not None:
            kind, post, comment = "comment", None, conversation.comment
        else:
            return None
        if comment is not None:
            post = comment.post
        assert post is not None  # a report has a post or a comment
        item: Post | Comment = comment if comment is not None else post
        item_visible = item.visible_to(actor)
        content_html = None
        if item_visible:
            content_html = item.text_html
            # render now if the HTML isn't stored
            if content_html is None and item.text is not None:
                content_html = render_markdown(
                    item.text, item.markdown_id_prefix, await list_group_paths(self.session)
                )
        return Reference(
            kind,
            post=post,
            comment=comment,
            item_visible=item_visible,
            post_visible=post.visible_to(actor),
            content_html=content_html,
            report=report,
        )

    async def reply(
        self, *, actor: Viewer, slug: str, text: str, kind: TeamKind, origin: Origin
    ) -> Message:
        """
        Reply as the mod team or leave a private note.

        Replying to a new conversation moves it to In progress. Private notes don't.
        """
        if not actor.may(Grant.MODMAIL):
            raise NotAllowed(f"team reply refused in conversation {slug}")
        # locked so the state can't change mid-reply
        found = await get_team_conversation(self.session, slug, lock=True)
        if found is None:
            raise ConversationNotFound(slug)
        conversation, user = found
        if user.deleted_at is not None:
            raise NotAllowed(f"team reply refused in conversation {conversation.slug}")

        normalized_text = normalize_text(text)
        if normalized_text is None:
            raise TeamMessageInvalid({"text": "", "kind": kind}, {"text": BLANK_TEXT})
        try:
            validate_text(normalized_text)
        except ValueError as error:
            raise TeamMessageInvalid(
                {"text": normalized_text, "kind": kind}, {"text": str(error)}
            ) from error

        now = datetime.now(UTC)
        message = await create_message(
            self.session,
            conversation=conversation,
            author_id=actor.id,
            text=normalized_text,
            at=now,
            team_kind=kind,
        )
        # rendering uses the message's slug, which create_message assigns
        message.text_html = render_markdown(
            normalized_text, message.markdown_id_prefix, await list_group_paths(self.session)
        )
        if kind in PUBLIC_TEAM_KINDS and conversation.team_state == TeamState.NEW:
            conversation.team_state = TeamState.IN_PROGRESS
        await mark_team_read(
            self.session, conversation_id=conversation.id, user_id=actor.id, at=now
        )
        record_audit_event(
            self.session,
            action=AuditAction.MODMAIL_SENT,
            origin=origin,
            actor_id=actor.id,
            target_user_id=user.id,
            details={"conversation_id": conversation.id, "kind": kind},
        )
        await self.session.commit()
        return message

    async def set_archived(self, *, actor: Viewer, slug: str, archived: bool) -> Conversation:
        """Archive a conversation or move it back to In progress."""
        if not actor.may(Grant.MODMAIL):
            raise NotAllowed(f"state change refused in conversation {slug}")
        # locked so a reply can't change the state at the same time
        found = await get_team_conversation(self.session, slug, lock=True)
        if found is None:
            raise ConversationNotFound(slug)
        conversation, _ = found
        if archived and conversation.team_state != TeamState.ARCHIVED:
            conversation.team_state = TeamState.ARCHIVED
            await self.session.commit()
        elif not archived and conversation.team_state == TeamState.ARCHIVED:
            conversation.team_state = TeamState.IN_PROGRESS
            await self.session.commit()
        return conversation

    async def compose_target(self, actor: Viewer, username: str) -> User:
        """Look up the user the mod team wants to write to."""
        if not actor.may(Grant.MODMAIL):
            raise NotAllowed(f"team conversation with {username} refused")
        recipient = await get_user_by_username(self.session, username)
        if recipient is None or recipient.deleted_at is not None:
            raise UserNotFound(username)
        if recipient.id == actor.id:
            raise NotAllowed("team conversation with oneself refused")
        return recipient

    async def start(
        self,
        *,
        actor: Viewer,
        username: str,
        subject: str,
        text: str,
        kind: TeamKind,
        origin: Origin,
    ) -> Conversation:
        """Start a conversation with a user. It opens as In progress instead of New."""
        recipient = await self.compose_target(actor, username)
        if kind not in PUBLIC_TEAM_KINDS:
            raise ValueError(f"team conversation can't start with a {kind}")
        try:
            subject, normalized_text = _start_fields(recipient, subject, text)
        except ConversationInvalid as error:
            raise TeamConversationInvalid(
                recipient, {**error.values, "kind": kind}, error.errors
            ) from error

        now = datetime.now(UTC)
        conversation = await create_team_conversation(
            self.session,
            user_id=recipient.id,
            creator_id=actor.id,
            subject=subject,
            state=TeamState.IN_PROGRESS,
            at=now,
        )
        message = await create_message(
            self.session,
            conversation=conversation,
            author_id=actor.id,
            text=normalized_text,
            at=now,
            team_kind=kind,
        )
        # rendering uses the message's slug, which create_message assigns
        message.text_html = render_markdown(
            normalized_text, message.markdown_id_prefix, await list_group_paths(self.session)
        )
        await mark_team_read(
            self.session, conversation_id=conversation.id, user_id=actor.id, at=now
        )
        record_audit_event(
            self.session,
            action=AuditAction.MODMAIL_SENT,
            origin=origin,
            actor_id=actor.id,
            target_user_id=recipient.id,
            details={"conversation_id": conversation.id, "kind": kind},
        )
        await self.session.commit()
        return conversation

    async def report_reply_target(
        self, actor: Viewer, report_slug: str, *, lock: bool = False
    ) -> Report:
        """Look up a report to write to its reporter. Needs both the modmail and reports grants."""
        if not (actor.may(Grant.MODMAIL) and actor.may(Grant.REPORTS)):
            raise NotAllowed(f"reply refused to report {report_slug}")
        report = await get_report(self.session, report_slug, lock=lock)
        if report is None:
            raise ReportNotFound(report_slug)
        item = report.comment if report.comment is not None else report.post
        assert item is not None  # a report has a post or a comment
        if not item.visible_to(actor):
            raise ReportNotFound(report_slug)
        if report.reporter.deleted_at is not None or report.reporter_id == actor.id:
            raise NotAllowed(f"reply refused to report {report.slug}")
        return report

    async def reply_to_report(
        self, *, actor: Viewer, report_slug: str, text: str, kind: TeamKind, origin: Origin
    ) -> Conversation:
        """
        Write to whoever made a report. The message opens with a link to the reported item.

        Mods can see the reporter's name from then on. The report stays open.
        """
        report = await self.report_reply_target(actor, report_slug, lock=True)
        if kind not in PUBLIC_TEAM_KINDS:
            raise ValueError(f"report reply can't be a {kind}")
        normalized_text = normalize_text(text)
        if normalized_text is None:
            raise TeamMessageInvalid({"text": "", "kind": kind}, {"text": BLANK_TEXT})
        if report.comment is not None:
            noun = "comment"
            path = f"{report.comment.post.url_path}#comment-{report.comment.slug}"
        else:
            assert report.post is not None  # a report has a post or a comment
            noun = "post"
            path = report.post.url_path
        message_text = f"About your report of [this {noun}]({path}):\n\n{normalized_text}"
        try:
            validate_text(message_text)
        except ValueError as error:
            raise TeamMessageInvalid(
                {"text": normalized_text, "kind": kind}, {"text": str(error)}
            ) from error

        now = datetime.now(UTC)
        conversation = await create_team_conversation(
            self.session,
            user_id=report.reporter.id,
            creator_id=actor.id,
            subject=REPORT_REPLY_SUBJECT,
            state=TeamState.IN_PROGRESS,
            at=now,
            report_id=report.id,
        )
        message = await create_message(
            self.session,
            conversation=conversation,
            author_id=actor.id,
            text=message_text,
            at=now,
            team_kind=kind,
        )
        # rendering uses the message's slug, which create_message assigns
        message.text_html = render_markdown(
            message_text, message.markdown_id_prefix, await list_group_paths(self.session)
        )
        if report.reporter_revealed_at is None:
            report.reporter_revealed_at = now
        await mark_team_read(
            self.session, conversation_id=conversation.id, user_id=actor.id, at=now
        )
        record_audit_event(
            self.session,
            action=AuditAction.MODMAIL_SENT,
            origin=origin,
            actor_id=actor.id,
            target_user_id=report.reporter_id,
            details={"conversation_id": conversation.id, "kind": kind},
        )
        await self.session.commit()
        return conversation
