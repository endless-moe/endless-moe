import unicodedata
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from endless_moe.models.base import REASON_MAX_LENGTH, Base, IdMixin, SlugMixin
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post
from endless_moe.models.post_log import PostLogEntry
from endless_moe.models.user import User
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer


def validate_reason(value: str) -> str | None:
    """
    Return `value` stripped, or `None` if that leaves it empty.

    Raises `ValueError` if it's longer than `REASON_MAX_LENGTH` or holds a control character.
    """
    value = value.strip()
    if len(value) > REASON_MAX_LENGTH:
        raise ValueError(f"Reasons may be at most {REASON_MAX_LENGTH} characters.")
    if any(unicodedata.category(char) == "Cc" for char in value):
        raise ValueError("Reasons can't contain line breaks or control characters.")
    return value or None


class ModAction(StrEnum):
    POST_TAGS_EDITED = "post_tags_edited"
    POST_TITLE_EDITED = "post_title_edited"
    GRANT_ADDED = "grant_added"
    GRANT_REMOVED = "grant_removed"
    LOG_REDACTED = "log_redacted"
    POST_REMOVED = "post_removed"
    POST_UNREMOVED = "post_unremoved"
    POST_LOCKED = "post_locked"
    POST_UNLOCKED = "post_unlocked"
    COMMENT_REMOVED = "comment_removed"
    COMMENT_UNREMOVED = "comment_unremoved"
    COMMENT_LOCKED = "comment_locked"
    COMMENT_UNLOCKED = "comment_unlocked"
    POST_DELETED = "post_deleted"
    COMMENT_DELETED = "comment_deleted"
    MOD_NOTE_ADDED = "mod_note_added"
    MOD_NOTE_DELETED = "mod_note_deleted"
    REPORTS_APPROVED = "reports_approved"
    REPORT_REASON_ADDED = "report_reason_added"
    REPORT_REASON_EDITED = "report_reason_edited"
    REPORT_REASON_RETIRED = "report_reason_retired"
    REPORT_REASON_RESTORED = "report_reason_restored"
    USER_BANNED = "user_banned"
    USER_UNBANNED = "user_unbanned"
    POST_DISTINGUISHED = "post_distinguished"
    POST_UNDISTINGUISHED = "post_undistinguished"
    COMMENT_DISTINGUISHED = "comment_distinguished"
    COMMENT_UNDISTINGUISHED = "comment_undistinguished"
    POST_MOVED = "post_moved"


# the grant that shows an action in the moderation log; admins see every action
MOD_LOG_GRANT: dict[ModAction, Grant] = {
    ModAction.POST_TAGS_EDITED: Grant.EDIT_TAGS,
    ModAction.POST_TITLE_EDITED: Grant.EDIT_TITLE,
    ModAction.GRANT_ADDED: Grant.ALL,
    ModAction.GRANT_REMOVED: Grant.ALL,
    ModAction.LOG_REDACTED: Grant.ALL,
    ModAction.POST_REMOVED: Grant.POST_REMOVE,
    ModAction.POST_UNREMOVED: Grant.POST_REMOVE,
    ModAction.POST_LOCKED: Grant.POST_LOCK,
    ModAction.POST_UNLOCKED: Grant.POST_LOCK,
    ModAction.COMMENT_REMOVED: Grant.COMMENT_REMOVE,
    ModAction.COMMENT_UNREMOVED: Grant.COMMENT_REMOVE,
    ModAction.COMMENT_LOCKED: Grant.COMMENT_LOCK,
    ModAction.COMMENT_UNLOCKED: Grant.COMMENT_LOCK,
    ModAction.POST_DELETED: Grant.ALL,
    ModAction.COMMENT_DELETED: Grant.ALL,
    ModAction.MOD_NOTE_ADDED: Grant.USER_MOD_NOTES,
    ModAction.MOD_NOTE_DELETED: Grant.USER_MOD_NOTES,
    ModAction.REPORTS_APPROVED: Grant.REPORTS,
    ModAction.REPORT_REASON_ADDED: Grant.REPORT_REASONS,
    ModAction.REPORT_REASON_EDITED: Grant.REPORT_REASONS,
    ModAction.REPORT_REASON_RETIRED: Grant.REPORT_REASONS,
    ModAction.REPORT_REASON_RESTORED: Grant.REPORT_REASONS,
    ModAction.USER_BANNED: Grant.USER_BAN,
    ModAction.USER_UNBANNED: Grant.USER_BAN,
    ModAction.POST_DISTINGUISHED: Grant.DISTINGUISH,
    ModAction.POST_UNDISTINGUISHED: Grant.DISTINGUISH,
    ModAction.COMMENT_DISTINGUISHED: Grant.DISTINGUISH,
    ModAction.COMMENT_UNDISTINGUISHED: Grant.DISTINGUISH,
    ModAction.POST_MOVED: Grant.POST_MOVE,
}


def may_view_mod_log(viewer: Viewer) -> bool:
    """Return whether `viewer` may see at least one action in the moderation log."""
    return any(viewer.may(grant) for grant in MOD_LOG_GRANT.values())


class ModActionEntry(IdMixin, SlugMixin, Base):
    """
    One moderation action, shown in the moderation log to grant-holders and admins. Rows are
    appended and never changed.

    Some actions also have a public `post_log_entries` row, linked by `post_log_entry_id`,
    which holds that action's details; the reason stays here, out of the public log. Doesn't
    include IP or user agent: the table is shown to users. Each row also has an
    `audit_events` row naming this row's id.
    """

    __tablename__ = "mod_actions"

    slug_length = 6

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # a `ModAction` value; no check constraint, so adding an action only needs enum update
    action: Mapped[str] = mapped_column(String)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    post_id: Mapped[int | None] = mapped_column(ForeignKey("posts.id", ondelete="RESTRICT"))
    target_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    # the comment acted on, for comment actions
    comment_id: Mapped[int | None] = mapped_column(ForeignKey("comments.id", ondelete="RESTRICT"))
    # the public entry this action wrote, or the one a redaction blanked
    post_log_entry_id: Mapped[int | None] = mapped_column(
        ForeignKey("post_log_entries.id", ondelete="RESTRICT")
    )
    # the moderator's reason; shown only in the moderation log
    reason: Mapped[str | None] = mapped_column(String(REASON_MAX_LENGTH))
    # action-specific values, such as `grant`
    details: Mapped[dict[str, object]] = mapped_column(JSONB, server_default=text("'{}'"))

    actor: Mapped[User] = relationship(lazy="raise", foreign_keys=[actor_id])
    post: Mapped[Post | None] = relationship(lazy="raise", foreign_keys=[post_id])
    target_user: Mapped[User | None] = relationship(lazy="raise", foreign_keys=[target_user_id])
    comment: Mapped[Comment | None] = relationship(lazy="raise", foreign_keys=[comment_id])
    post_log_entry: Mapped[PostLogEntry | None] = relationship(
        lazy="raise", foreign_keys=[post_log_entry_id]
    )

    __table_args__ = (
        Index("ix_mod_actions_created_at", "created_at"),
        Index("ix_mod_actions_comment_id_created_at", "comment_id", "created_at"),
    )
