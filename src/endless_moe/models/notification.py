from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from endless_moe.models.base import Base, IdMixin, SlugMixin
from endless_moe.models.comment import Comment
from endless_moe.models.post import Post


class NotificationKind(StrEnum):
    COMMENT_REPLY = "comment_reply"
    POST_REPLY = "post_reply"
    MENTION = "mention"


class Notification(IdMixin, SlugMixin, Base):
    """
    An entry in a user's notifications: a reply to their comment or post, or a mention.

    Points at one item, a comment or a post, and each recipient has at most one row per item.
    Rows stay when the item is deleted or removed; reads filter on the item's state.
    """

    __tablename__ = "notifications"

    slug_length = 8

    recipient_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    # a `NotificationKind` value; adding a kind changes only the enum
    kind: Mapped[str] = mapped_column(String)
    comment_id: Mapped[int | None] = mapped_column(ForeignKey("comments.id", ondelete="RESTRICT"))
    post_id: Mapped[int | None] = mapped_column(ForeignKey("posts.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    comment: Mapped[Comment | None] = relationship(lazy="raise")
    post: Mapped[Post | None] = relationship(lazy="raise")

    __table_args__ = (
        CheckConstraint(sql_text("(comment_id IS NULL) <> (post_id IS NULL)"), name="one_item"),
        Index(
            "uq_notifications_comment_recipient",
            "comment_id",
            "recipient_id",
            unique=True,
            postgresql_where=sql_text("comment_id IS NOT NULL"),
        ),
        Index(
            "uq_notifications_post_recipient",
            "post_id",
            "recipient_id",
            unique=True,
            postgresql_where=sql_text("post_id IS NOT NULL"),
        ),
        Index("ix_notifications_recipient_id_read_at", "recipient_id", "read_at"),
    )
