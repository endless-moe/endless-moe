from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from endless_moe.models.base import Base, IdMixin, SlugMixin
from endless_moe.models.post import Post
from endless_moe.models.user import User


class PostLogAction(StrEnum):
    POST_TAGS_EDITED = "post_tags_edited"
    POST_TITLE_EDITED = "post_title_edited"
    POST_REMOVED = "post_removed"
    POST_UNREMOVED = "post_unremoved"
    POST_LOCKED = "post_locked"
    POST_UNLOCKED = "post_unlocked"


# an admin may blank the details of these
REDACTABLE_POST_LOG_ACTIONS: frozenset[PostLogAction] = frozenset(
    {PostLogAction.POST_TAGS_EDITED, PostLogAction.POST_TITLE_EDITED}
)

# the actor of these is named to every viewer; an author's own edits are among them. Every
# other action's actor shows as "a moderator" to viewers who are neither admins nor holders of
# the action's grant (`MOD_LOG_GRANT`).
NAMED_POST_LOG_ACTIONS: frozenset[PostLogAction] = frozenset(
    {PostLogAction.POST_TAGS_EDITED, PostLogAction.POST_TITLE_EDITED}
)


class PostLogEntry(IdMixin, SlugMixin, Base):
    """
    One change to a post, shown publicly in the post's log: by its author after the edit
    grace period, or by a grant-holder. Rows are appended; only redaction and the purge
    change one afterwards.

    Doesn't include IP or user agent or a reason: the table is shown to users. A change by
    someone other than the author also has a `mod_actions` row linking to this one, which
    holds the reason.
    """

    __tablename__ = "post_log_entries"

    slug_length = 6

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id", ondelete="RESTRICT"))
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    # a `PostLogAction` value; no check constraint, so adding an action only needs enum update
    action: Mapped[str] = mapped_column(String)
    # `old` and `new` values; emptied by redaction and the purge
    details: Mapped[dict[str, object]] = mapped_column(JSONB, server_default=text("'{}'"))
    redacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    redacted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))

    actor: Mapped[User] = relationship(lazy="raise", foreign_keys=[actor_id])
    post: Mapped[Post] = relationship(lazy="raise", foreign_keys=[post_id])

    __table_args__ = (Index("ix_post_log_entries_post_id_created_at", "post_id", "created_at"),)
