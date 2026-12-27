from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from ipaddress import IPv4Address, IPv6Address

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.models.base import Base, IdMixin


class AuditAction(StrEnum):
    REGISTER = "register"
    LOGIN = "login"
    LOGIN_FAILED = "login_failed"
    LOGOUT = "logout"
    ACCOUNT_DELETED = "account_deleted"
    INVITE_GENERATED = "invite_generated"
    INVITE_REVOKED = "invite_revoked"
    INVITES_SET = "invites_set"
    ADMIN_CREATED = "admin_created"
    ADMIN_SET = "admin_set"
    USERNAME_RESERVED = "username_reserved"
    EMAIL_SET = "email_set"
    PASSWORD_RESET_REQUESTED = "password_reset_requested"
    PASSWORD_RESET = "password_reset"
    PASSWORD_CHANGED = "password_changed"
    CONVERSATION_STARTED = "conversation_started"
    MODMAIL_SENT = "modmail_sent"
    REPORT_SUBMITTED = "report_submitted"
    # the same strings as the `ModAction` each accompanies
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


# deleted by the purge once past `Settings.audit_delete_after`; other actions are kept
ROUTINE_ACTIONS: frozenset[AuditAction] = frozenset(
    {
        AuditAction.LOGIN,
        AuditAction.LOGIN_FAILED,
        AuditAction.LOGOUT,
        AuditAction.PASSWORD_RESET_REQUESTED,
        AuditAction.CONVERSATION_STARTED,
    }
)

USER_AGENT_MAX_LENGTH = 512
ATTEMPTED_USERNAME_MAX_LENGTH = 64


@dataclass(frozen=True)
class Origin:
    """Where a web request came from, as the request gave it; `record_audit_event` cleans it."""

    ip: str | None
    user_agent: str | None


class AuditEvent(IdMixin, Base):
    """
    One account or admin event. Rows are appended, never edited, except by the purge.

    The purge blanks `ip`, `user_agent` and `attempted_username` after
    `Settings.audit_scrub_after`, removes `old_hash` from `email_set` details at the same
    age, and deletes `ROUTINE_ACTIONS` rows after `Settings.audit_delete_after`.
    """

    __tablename__ = "audit_events"

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # an `AuditAction` value; no check constraint, so adding an action only needs enum update
    action: Mapped[str] = mapped_column(String)
    # the user who acted; NULL for CLI actions, and for failed logins and reset requests with
    # an unknown username
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    target_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    # action-specific facts, such as an invite code or a new value
    details: Mapped[dict[str, object]] = mapped_column(JSONB, server_default=text("'{}'"))
    # "web" or "cli", set by `record_audit_event`; no check constraint, as for `action`
    via: Mapped[str] = mapped_column(String)
    # asyncpg returns INET values as ipaddress objects
    ip: Mapped[IPv4Address | IPv6Address | None] = mapped_column(INET)
    user_agent: Mapped[str | None] = mapped_column(String)
    # the username typed on a failed login or a reset request
    attempted_username: Mapped[str | None] = mapped_column(String)

    __table_args__ = (
        Index("ix_audit_events_actor_id_created_at", "actor_id", "created_at"),
        Index("ix_audit_events_target_user_id_created_at", "target_user_id", "created_at"),
        Index("ix_audit_events_created_at", "created_at"),
    )
