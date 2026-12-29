from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from endless_moe.models.base import Base, IdMixin, SlugMixin
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post
from endless_moe.models.user import User


class PostLogAction(StrEnum):
    POST_TAGS_EDITED = "post_tags_edited"
    POST_TITLE_EDITED = "post_title_edited"
    POST_REMOVED = "post_removed"
    POST_UNREMOVED = "post_unremoved"
    POST_LOCKED = "post_locked"
    POST_UNLOCKED = "post_unlocked"
    POST_DISTINGUISHED = "post_distinguished"
    POST_UNDISTINGUISHED = "post_undistinguished"
    COMMENT_DISTINGUISHED = "comment_distinguished"
    COMMENT_UNDISTINGUISHED = "comment_undistinguished"
    POST_MOVED = "post_moved"


# admins can erase the details of these
REDACTABLE_POST_LOG_ACTIONS: frozenset[PostLogAction] = frozenset(
    {PostLogAction.POST_TAGS_EDITED, PostLogAction.POST_TITLE_EDITED}
)

# everyone can see who did these. for other actions it's only admins and mods with the grant from
# `MOD_LOG_GRANT`, and the rest see "a moderator"
NAMED_POST_LOG_ACTIONS: frozenset[PostLogAction] = frozenset(
    {PostLogAction.POST_TAGS_EDITED, PostLogAction.POST_TITLE_EDITED}
)

# everyone can see who did these if it was the post's author
AUTHOR_NAMED_POST_LOG_ACTIONS: frozenset[PostLogAction] = frozenset(
    {
        PostLogAction.POST_DISTINGUISHED,
        PostLogAction.POST_UNDISTINGUISHED,
        PostLogAction.POST_MOVED,
    }
)
COMMENT_DISTINGUISH_LOG_ACTIONS: frozenset[PostLogAction] = frozenset(
    {PostLogAction.COMMENT_DISTINGUISHED, PostLogAction.COMMENT_UNDISTINGUISHED}
)


class PostLogEntry(IdMixin, SlugMixin, Base):
    """
    An entry in a post's public log. The author's own edits in the grace period aren't logged.

    Mod actions also have a `mod_actions` row that links here. The reason is only there because
    everyone can see these rows.
    """

    __tablename__ = "post_log_entries"

    slug_length = 6

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id", ondelete="RESTRICT"))
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    comment_id: Mapped[int | None] = mapped_column(ForeignKey("comments.id", ondelete="RESTRICT"))
    # a `PostLogAction` value. no CHECK so adding one doesn't need a migration
    action: Mapped[str] = mapped_column(String)
    # `old` and `new` values or `as` for distinguish actions. erased by a redaction or when the post
    # is purged
    details: Mapped[dict[str, object]] = mapped_column(JSONB, server_default=text("'{}'"))
    redacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    redacted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))

    actor: Mapped[User] = relationship(lazy="raise", foreign_keys=[actor_id])
    post: Mapped[Post] = relationship(lazy="raise", foreign_keys=[post_id])
    comment: Mapped[Comment | None] = relationship(lazy="raise", foreign_keys=[comment_id])

    __table_args__ = (Index("ix_post_log_entries_post_id_created_at", "post_id", "created_at"),)
