from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column

from endless_moe.models.base import Base


class PostBookmark(Base):
    """A post a user bookmarked; one row per user and post. Seen only by that user."""

    __tablename__ = "post_bookmarks"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="RESTRICT"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_post_bookmarks_user_id_created_at", "user_id", "created_at"),)


class CommentBookmark(Base):
    """A comment a user bookmarked; one row per user and comment. Seen only by that user."""

    __tablename__ = "comment_bookmarks"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    comment_id: Mapped[int] = mapped_column(
        ForeignKey("comments.id", ondelete="RESTRICT"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_comment_bookmarks_user_id_created_at", "user_id", "created_at"),)
