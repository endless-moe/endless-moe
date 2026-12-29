"""Mod notes about users."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.comments import CommentNotFound, get_comment
from endless_moe.data.mod_actions import record_mod_action
from endless_moe.data.mod_notes import (
    ModNoteNotFound,
    create_mod_note,
    delete_mod_note,
    list_mod_notes,
    lock_mod_note,
    summarize_mod_notes,
)
from endless_moe.data.posts import PostNotFound, get_post
from endless_moe.data.users import UserNotFound, get_user_by_username
from endless_moe.errors import NotAllowed
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.comment import Comment
from endless_moe.models.mod_action import ModAction
from endless_moe.models.mod_note import (
    MOD_NOTE_LABELS,
    ModNote,
    ModNoteType,
    validate_mod_note_text,
)
from endless_moe.models.post import Post
from endless_moe.models.user import User
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer

GENERAL_NEEDS_TEXT = "General notes need text."


class ModNoteInvalid(Exception):
    """
    `errors` maps form fields to messages. `values` refills the form.

    `subject` is the user the note is about.
    """

    def __init__(self, subject: User, values: dict[str, str], errors: dict[str, str]) -> None:
        super().__init__(errors)
        self.subject = subject
        self.values = values
        self.errors = errors


@dataclass(frozen=True)
class ModNoteView:
    note: ModNote
    # link to the post or comment the note was written from. None if the viewer can't see it
    item_url: str | None
    # "[deleted]" or "[removed]" if the viewer can't see the item
    item_hidden: str | None
    deletable: bool


@dataclass(frozen=True)
class ModNoteSummary:
    """A user's note count and newest note, for the badge beside their name."""

    total: int
    latest_type: str
    # same as `latest_type` if that's no longer a `ModNoteType`
    latest_label: str
    latest_text: str | None
    latest_at: datetime


class ModNoteService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(
        self,
        *,
        actor: Viewer,
        username: str,
        note_type: ModNoteType,
        text: str,
        post_slug: str | None,
        comment_slug: str | None,
        origin: Origin,
    ) -> ModNote:
        """
        Add a note about a user. Only general notes need text.

        `post_slug` and `comment_slug` are the item the note was written from, which has to be the
        user's own. A comment needs its post's slug too.
        """
        if not actor.may(Grant.USER_MOD_NOTES):
            raise NotAllowed(f"note refused on user {username}")
        subject = await get_user_by_username(self.session, username)
        if subject is None:
            raise UserNotFound(username)
        if comment_slug is not None and post_slug is None:
            raise PostNotFound(comment_slug)
        post = comment = None
        if post_slug is not None:
            post = await get_post(self.session, post_slug)
            if post is None:
                raise PostNotFound(post_slug)
            if comment_slug is not None:
                comment = await get_comment(self.session, post, comment_slug, with_users=True)
                if (
                    comment is None
                    or comment.user_id != subject.id
                    or not comment.visible_to(actor)
                ):
                    raise CommentNotFound(comment_slug)
            elif post.user_id != subject.id or not post.visible_to(actor):
                raise PostNotFound(post_slug)

        values = {
            "type": note_type.value,
            "text": text,
            "post": post_slug or "",
            "comment": comment_slug or "",
        }
        try:
            normalized_text = validate_mod_note_text(text)
        except ValueError as error:
            raise ModNoteInvalid(subject, values, {"text": str(error)}) from error
        if normalized_text is None and note_type == ModNoteType.GENERAL:
            raise ModNoteInvalid(subject, values, {"text": GENERAL_NEEDS_TEXT})

        note = await create_mod_note(
            self.session,
            user_id=subject.id,
            author_id=actor.id,
            note_type=note_type,
            text=normalized_text,
            post_id=post.id if post is not None else None,
            comment_id=comment.id if comment is not None else None,
        )
        set_committed_value(note, "subject", subject)
        set_committed_value(note, "post", post)
        set_committed_value(note, "comment", comment)
        action = await record_mod_action(
            self.session,
            action=ModAction.MOD_NOTE_ADDED,
            actor_id=actor.id,
            target_user_id=subject.id,
            post_id=note.post_id,
            comment_id=note.comment_id,
            details={"type": note_type.value, "note_id": note.id},
        )
        record_audit_event(
            self.session,
            action=AuditAction.MOD_NOTE_ADDED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=subject.id,
            details={"mod_action_id": action.id},
        )
        await self.session.commit()
        return note

    async def history(self, viewer: Viewer, username: str) -> tuple[User, list[ModNoteView]]:
        """Get a user and the notes about them, newest first."""
        if not viewer.may(Grant.USER_MOD_NOTES):
            raise NotAllowed(f"notes refused on user {username}")
        subject = await get_user_by_username(self.session, username)
        if subject is None:
            raise UserNotFound(username)
        views = []
        for note in await list_mod_notes(self.session, subject.id):
            item_url = item_hidden = None
            post, comment = note.post, note.comment
            if post is not None:
                # a comment's link needs its post to be visible too
                hidden: Post | Comment | None = None
                if not post.visible_to(viewer):
                    hidden = post
                elif comment is not None and not comment.visible_to(viewer):
                    hidden = comment
                if hidden is not None:
                    # purged items are always deleted too
                    item_hidden = "[deleted]" if hidden.deleted_at is not None else "[removed]"
                elif comment is not None:
                    item_url = f"{post.url_path}#comment-{comment.slug}"
                else:
                    item_url = post.url_path
            views.append(
                ModNoteView(
                    note=note,
                    item_url=item_url,
                    item_hidden=item_hidden,
                    deletable=viewer.is_admin or note.author_id == viewer.id,
                )
            )
        return subject, views

    async def delete(self, *, actor: Viewer, username: str, slug: str, origin: Origin) -> User:
        """Delete a note and return the user it was about. Only admins can delete another mod's."""
        if not actor.may(Grant.USER_MOD_NOTES):
            raise NotAllowed(f"note delete refused on user {username}")
        subject = await get_user_by_username(self.session, username)
        if subject is None:
            raise UserNotFound(username)
        note = await lock_mod_note(self.session, user_id=subject.id, slug=slug)
        if note is None:
            raise ModNoteNotFound(slug)
        if not actor.is_admin and note.author_id != actor.id:
            raise NotAllowed(f"note delete refused on note {slug}")
        await delete_mod_note(self.session, note)
        action = await record_mod_action(
            self.session,
            action=ModAction.MOD_NOTE_DELETED,
            actor_id=actor.id,
            target_user_id=subject.id,
            details={"type": note.type},
        )
        record_audit_event(
            self.session,
            action=AuditAction.MOD_NOTE_DELETED,
            origin=origin,
            actor_id=actor.id,
            target_user_id=subject.id,
            details={"mod_action_id": action.id},
        )
        await self.session.commit()
        return subject

    async def summaries(
        self, viewer: Viewer | None, user_ids: set[int]
    ) -> dict[int, ModNoteSummary]:
        """
        Get note summaries keyed by user id. Users without notes are left out.

        Empty if the viewer can't see mod notes.
        """
        if viewer is None or not viewer.may(Grant.USER_MOD_NOTES):
            return {}
        return {
            user_id: ModNoteSummary(
                total=row.total,
                latest_type=row.latest_type,
                latest_label=MOD_NOTE_LABELS[ModNoteType(row.latest_type)]
                if row.latest_type in ModNoteType
                else row.latest_type,
                latest_text=row.latest_text,
                latest_at=row.latest_at,
            )
            for user_id, row in (await summarize_mod_notes(self.session, user_ids)).items()
        }

    async def summary(self, viewer: Viewer, user_id: int) -> ModNoteSummary | None:
        return (await self.summaries(viewer, {user_id})).get(user_id)
