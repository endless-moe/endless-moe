"""
The moderation team's side of team conversations, for holders of the modmail grant: the team
inbox, reading a thread with its private notes and the item, ban or report it refers to,
replying, archiving, starting a conversation with a user, and replying to a reporter.
"""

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
    """
    Team reply refused; `errors` maps `text` to its message, `values` holds `text` as
    normalized and `kind`.
    """

    def __init__(self, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(f"team message invalid: {', '.join(errors)}")
        self.values = values
        self.errors = errors


class TeamConversationInvalid(Exception):
    """
    Team start refused; `errors` maps form field names to messages, `values` holds `subject`
    and `text` as normalized and `kind`, for re-rendering the form to `recipient`.
    """

    def __init__(self, recipient: User, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(f"team conversation invalid: {', '.join(errors)}")
        self.recipient = recipient
        self.values = values
        self.errors = errors


@dataclass(frozen=True)
class TeamMessageView:
    """One message as holders see it."""

    slug: str
    created_at: datetime
    # a `TeamKind` value; None for a message the user sent
    kind: str | None
    author: User
    deleted: bool
    # None when deleted
    text_html: str | None


@dataclass(frozen=True)
class Reference:
    """
    The post, comment, ban or report a team conversation refers to, as one holder may see it.

    `kind` is "post", "comment", "ban" or "report". For a comment, `post` is the comment's
    post; for a report, `post` and `comment` are its item as for a post or comment reference.
    """

    kind: str
    post: Post | None = None
    comment: Comment | None = None
    # whether the holder may see the item's content (the comment for a comment)
    item_visible: bool = False
    # whether the holder may see `post`; for a comment, gates its post's title
    post_visible: bool = False
    # the item's rendered text; None unless `item_visible`, and for a post without text
    content_html: str | None = None
    ban: Ban | None = None
    ban_active: bool = False
    report: Report | None = None


@dataclass(frozen=True)
class TeamConversationView:
    """
    A team conversation as holders see it, oldest message first, private notes included.
    `can_send` is False when the user is deleted; `reference` is None for a conversation that
    refers to nothing.
    """

    conversation: Conversation
    user: User
    messages: list[TeamMessageView]
    can_send: bool
    reference: Reference | None = None


@dataclass(frozen=True)
class TeamInboxPage:
    """
    A page of the team inbox in one state; `next_after` is `None` on the last page,
    `prev_before` on the first.
    """

    rows: list[TeamInboxRow]
    next_after: str | None
    prev_before: str | None = None


class ModmailService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def inbox(
        self, actor: Viewer, state: TeamState, after: str | None, before: str | None
    ) -> TeamInboxPage:
        """
        Return a page of team conversations in `state`, most recently active first, with
        `actor`'s unread marks.

        Raises `NotAllowed` unless `actor` holds `Grant.MODMAIL`; `ConversationNotFound` for an
        unknown `after` or `before`.
        """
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
        """
        Return how many New and In progress team conversations are unread for `actor`.

        Raises `NotAllowed` unless `actor` holds `Grant.MODMAIL`.
        """
        if not actor.may(Grant.MODMAIL):
            raise NotAllowed("team unread count refused")
        return await count_unread_team_conversations(self.session, actor.id)

    async def conversation(self, actor: Viewer, slug: str) -> TeamConversationView:
        """
        Return the team conversation with `slug` with every message, private notes included,
        and what it refers to as `actor` may see it, and mark it read for `actor`.

        Raises `NotAllowed` unless `actor` holds `Grant.MODMAIL`; `ConversationNotFound` for an
        unknown slug or a conversation between two users.
        """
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
            # NULL text_html renders live on view; a post may have no text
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
        Add a message by `actor` of `kind` to the team conversation with `slug`.

        Raises `NotAllowed` unless `actor` holds `Grant.MODMAIL`, or when the user is deleted;
        `ConversationNotFound` for an unknown slug or a conversation between two users;
        `TeamMessageInvalid` for blank or invalid text. A message the user sees moves a New
        conversation to In progress; a private note leaves the state as it is. Writes an audit
        event naming the conversation and the kind.
        """
        if not actor.may(Grant.MODMAIL):
            raise NotAllowed(f"team reply refused in conversation {slug}")
        # locked so a reply and a state change can't interleave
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
        # needs the slug create_message assigns; flushed as an UPDATE by the commit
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
        """
        Archive the team conversation with `slug`, or with `archived` False move an archived
        one to In progress. A conversation already in the requested state stays as it is.

        Raises `NotAllowed` unless `actor` holds `Grant.MODMAIL`; `ConversationNotFound` for an
        unknown slug or a conversation between two users.
        """
        if not actor.may(Grant.MODMAIL):
            raise NotAllowed(f"state change refused in conversation {slug}")
        # as in reply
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
        """
        Return the user named `username`, case-insensitively, for the team to write to.

        Raises `NotAllowed` unless `actor` holds `Grant.MODMAIL`, or when `username` names
        `actor`; `UserNotFound` for an unknown or deleted account.
        """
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
        """
        Start a team conversation from `actor` for the team with the user named `username`,
        In progress, with its first message of `kind`.

        Raises what `compose_target` raises; `ValueError` for a `kind` the user doesn't see;
        `TeamConversationInvalid` with every field error. Writes an audit event naming the
        conversation and the kind.
        """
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
        # as in reply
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
        """
        Return the report with `report_slug`, for the team to write to its reporter; with
        `lock`, its row is locked until the transaction ends.

        Raises `NotAllowed` unless `actor` holds both `Grant.MODMAIL` and `Grant.REPORTS`, or
        when the reporter is deleted or is `actor`; `ReportNotFound` for an unknown slug or a
        report on an item `actor` can't see.
        """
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
        Start a team conversation from `actor` with the reporter of the report with
        `report_slug`, In progress, with subject `REPORT_REPLY_SUBJECT` and a first message of
        `kind`: a line linking the reported item, then `text`. Reveals the reporter's name to
        holders from then on; the report stays open.

        Raises what `report_reply_target` raises; `ValueError` for a `kind` the user doesn't
        see; `TeamMessageInvalid` for blank or invalid text. Writes an audit event naming the
        conversation and the kind.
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
        # as in reply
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
