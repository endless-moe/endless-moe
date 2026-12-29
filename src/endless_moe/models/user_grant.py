from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.models.base import Base, IdMixin


class Grant(StrEnum):
    # includes grants added later so it's stored as its own row and not as one row per grant
    ALL = "all"
    EDIT_TAGS = "post.edit_tags"
    EDIT_TITLE = "post.edit_title"
    POST_REMOVE = "post.remove"
    COMMENT_REMOVE = "comment.remove"
    POST_LOCK = "post.lock"
    COMMENT_LOCK = "comment.lock"
    USER_MOD_NOTES = "user.mod_notes"
    MODMAIL = "modmail"
    REPORTS = "reports"
    REPORT_REASONS = "report.reasons"
    USER_BAN = "user.ban"
    DISTINGUISH = "distinguish"
    POST_RESTRICTED = "post.restricted"
    POST_MOVE = "post.move"
    TAGS_MANAGE = "tags.manage"


# in the admin form's checkbox order
GRANT_LABELS: dict[Grant, str] = {
    Grant.ALL: "Everything",
    Grant.EDIT_TAGS: "Edit tags",
    Grant.EDIT_TITLE: "Edit title",
    Grant.POST_REMOVE: "Remove posts",
    Grant.COMMENT_REMOVE: "Remove comments",
    Grant.POST_LOCK: "Lock posts",
    Grant.COMMENT_LOCK: "Lock comments",
    Grant.USER_MOD_NOTES: "Mod notes",
    Grant.MODMAIL: "Modmail",
    Grant.REPORTS: "Reports",
    Grant.REPORT_REASONS: "Edit report reasons",
    Grant.USER_BAN: "Ban users",
    Grant.DISTINGUISH: "Distinguish",
    Grant.POST_RESTRICTED: "Post in restricted groups",
    Grant.POST_MOVE: "Move posts",
    Grant.TAGS_MANAGE: "Edit the tag list",
}


def role_label(*, is_admin: bool, grants: frozenset[str]) -> str | None:
    """Get the role shown for a user. None if they're not an admin and have no grants."""
    if is_admin:
        return "Admin"
    if Grant.ALL in grants:
        return "Moderator"
    if grants:
        return "Trusted user"
    return None


class UserGrant(IdMixin, Base):
    """A permission an admin gave a user. Admins have every grant without needing rows."""

    __tablename__ = "user_grants"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    # a `Grant` value. no CHECK so adding one doesn't need a migration
    grant: Mapped[str] = mapped_column(String)
    # NULL for a site-wide grant, which is the only kind so far
    group_id: Mapped[int | None] = mapped_column(ForeignKey("groups.id", ondelete="RESTRICT"))
    granted_by_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index(
            "uq_user_grants_user_id_grant_sitewide",
            "user_id",
            "grant",
            unique=True,
            postgresql_where=text("group_id IS NULL"),
        ),
    )
